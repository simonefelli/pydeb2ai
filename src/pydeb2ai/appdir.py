"""AppDir assembly, desktop/icon processing, shims, and library pruning."""

import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import List, Optional, Sequence

from .apt import download_file
from .debver import version_sort_key

log = logging.getLogger("pydeb2ai.appdir")

LIBC_LIB_PATTERNS = re.compile(
    r"^(ld-linux.*|libc\.so\..*|libm\.so\..*|libdl\.so\..*|libpthread\.so\..*"
    r"|librt\.so\..*|libresolv\.so\..*|libnss_.*\.so\..*|libutil\.so\..*)$"
)

DESKTOP_LIST_KEYS = (
    "Actions",
    "Categories",
    "Implements",
    "Keywords",
    "MimeType",
    "NotShowIn",
    "OnlyShowIn",
)

_ICON_SIZES = (22, 24, 32, 48, 64, 128, 256, 512)
_VALID_DESKTOP_VERSION_RE = re.compile(r"^Version=1\.[0-5]$")
_NUM_RE = re.compile(r"(\d+)")


def _natural_sort_key(path_str: str):
    """Sort icon paths by descending pixel size extracted from parent directory names."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in _NUM_RE.split(path_str)]


def extract_deb(deb_path: Path, target_dir: Path) -> None:
    """Extract a .deb archive using dpkg-deb -x, falling back to ar + tar."""
    log.debug("Extracting %s...", deb_path.name)
    if shutil.which("dpkg-deb"):
        res = subprocess.run(
            ["dpkg-deb", "-x", str(deb_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            return
        log.debug("dpkg-deb failed for %s (%s); trying ar+tar fallback", deb_path.name, res.stderr.strip())

    ar_list = subprocess.run(["ar", "t", str(deb_path)], capture_output=True, text=True, check=True)
    member = None
    for line in ar_list.stdout.splitlines():
        if re.match(r"^data\.tar\.(zst|xz|gz|bz2)$", line.strip()):
            member = line.strip()
            break
    if not member:
        raise RuntimeError(f"Unsupported or missing data archive in {deb_path}")

    tar_flags = {
        "data.tar.zst": ["--zstd", "-xf", "-"],
        "data.tar.xz": ["-xJf", "-"],
        "data.tar.gz": ["-xzf", "-"],
        "data.tar.bz2": ["-xjf", "-"],
    }[member]

    p_ar = subprocess.Popen(["ar", "p", str(deb_path), member], stdout=subprocess.PIPE)
    try:
        subprocess.run(
            ["tar", *tar_flags, "-C", str(target_dir)],
            stdin=p_ar.stdout,
            capture_output=True,
            check=True,
        )
    finally:
        if p_ar.stdout:
            p_ar.stdout.close()
        p_ar.wait()


def copy_hicolor_icons(appdir: Path, lowerapp: str) -> None:
    """Copy app icons into standard hicolor/<size>x<size>/apps directories cleanly."""
    for sz in _ICON_SIZES:
        dest_dir = appdir / f"usr/share/icons/hicolor/{sz}x{sz}/apps"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_resolved = dest_dir.resolve()
        sz_token = str(sz)
        for p in appdir.rglob(f"*{lowerapp}*"):
            if not p.is_file():
                continue
            p_str = str(p.relative_to(appdir))
            if "icons" not in p_str or sz_token not in p_str:
                continue
            if p.parent.resolve() == dest_resolved:
                continue
            target = dest_dir / p.name
            if not target.exists():
                shutil.copy2(p, target)


def get_initial_icon(appdir: Path, lowerapp: str) -> None:
    """Copy a top-level <lowerapp>.png (with SVG-to-PNG fallback)."""
    dest = appdir / f"{lowerapp}.png"
    pix = appdir / f"usr/share/pixmaps/{lowerapp}.png"
    if pix.is_file():
        shutil.copy2(pix, dest)

    icons_root = appdir / "usr/share/icons"
    if icons_root.is_dir():
        for sz in ("64", "128", "512", "256"):
            for p in icons_root.rglob(f"{lowerapp}.png"):
                if sz in str(p.relative_to(icons_root)) and p.is_file():
                    shutil.copy2(p, dest)
                    break

    if not dest.is_file() and shutil.which("convert"):
        for search_dir in (icons_root, appdir / "usr/share/pixmaps"):
            if not search_dir.is_dir():
                continue
            for p in search_dir.rglob("*"):
                if p.is_file() and p.name.lower() == f"{lowerapp}.svg":
                    subprocess.run(
                        ["convert", "-background", "none", str(p), "-resize", "256x256", str(dest)],
                        capture_output=True,
                        check=False,
                    )
                    if dest.is_file():
                        break
            if dest.is_file():
                break


def copy_desktop_files(appdir: Path, lowerapp: str) -> None:
    """Copy matching *<lowerapp>.desktop (or <lowerapp>-*.desktop) files to AppDir root."""
    apps_dir = appdir / "usr/share/applications"
    if not apps_dir.is_dir():
        return
    suffix = f"{lowerapp}.desktop".lower()
    copied = 0
    for p in sorted(apps_dir.rglob("*.desktop")):
        if p.is_file() and p.name.lower().endswith(suffix):
            shutil.copy2(p, appdir / p.name)
            copied += 1
    if copied == 0:
        prefix = f"{lowerapp}-".lower()
        for p in sorted(apps_dir.rglob("*.desktop")):
            if p.is_file() and p.name.lower().startswith(prefix):
                shutil.copy2(p, appdir / p.name)
                copied += 1


def configure_qt_conf(appdir: Path) -> None:
    """Write usr/bin/qt.conf when Qt4 or Qt5 directory is bundled."""
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return
    matches = sorted(
        p for p in usr_lib.rglob("*") if p.is_dir() and p.name in ("qt4", "qt5")
    )
    if not matches:
        return
    rel = str(matches[0].relative_to(appdir))
    qtpath = re.sub(r"^usr/", "../", rel)
    qt_conf = appdir / "usr/bin/qt.conf"
    qt_conf.parent.mkdir(parents=True, exist_ok=True)
    qt_conf.write_text(f"[Paths]\nPrefix = {qtpath}\n", encoding="utf-8")


def flatten_aux_lib_dirs(appdir: Path) -> None:
    """Flatten pulseaudio private lib dir while keeping gstreamer-1.0 plugins isolated."""
    lib_multi = appdir / "usr/lib/x86_64-linux-gnu"
    for sub in ("pulseaudio",):
        sub_dir = lib_multi / sub
        if sub_dir.is_dir():
            for item in sub_dir.iterdir():
                target = lib_multi / item.name
                if target.exists():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                shutil.move(str(item), str(target))
            shutil.rmtree(sub_dir)


def run_recipe_script(script_lines: Sequence[str], cwd: Path, label: str = "script") -> None:
    """Execute recipe script lines together via bash -ex, logging output."""
    if not script_lines:
        return
    content = "\n".join(script_lines) + "\n"
    log.info("Running recipe %s (%d block(s))...", label, len(script_lines))
    with tempfile.NamedTemporaryFile("w", suffix=".sh", prefix="pydeb2ai_", delete=False, encoding="utf-8") as tf:
        tf.write(content)
        tmp_path = Path(tf.name)
    try:
        res = subprocess.run(
            ["bash", "-ex", str(tmp_path)],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            check=False,
        )
        output_lines = res.stdout.splitlines() if res.stdout else []
        for line in output_lines:
            log.debug("[%s] %s", label, line)
        if res.returncode != 0:
            tail = output_lines[-20:]
            if tail:
                log.error("Recipe %s output (last %d line(s)):", label, len(tail))
                for line in tail:
                    log.error("  %s", line)
            raise RuntimeError(f"Recipe {label} failed with exit code {res.returncode}")
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


_DESKTOP_GROUP_RE = re.compile(r"^\[([^\]]+)\]$")


def fix_desktop_file(desktop_path: Path) -> None:
    """Normalize a .desktop file so it passes FreeDesktop `desktop-file-validate`.

    Handles five common packaging issues found in Debian/Ubuntu .deb files:
      1. CRLF line endings (converted to Unix LF).
      2. Non-standard custom group headers (e.g. legacy Unity `[Mini Shortcut Group]`)
         that do not start with `X-` — automatically prefixed with `X-`.
      3. Non-spec `Version=` values (the spec only allows 1.0–1.5, not app versions).
      4. Relative `Icon=` values with file extensions (`.png`, `.svg`, `.svgz`, `.xpm`),
         which `appimagetool` / `desktop-file-validate` reject unless absolute paths.
      5. Semicolon-delimited list keys (`Categories=`, `MimeType=`, etc.) missing
         their required trailing `;`.
    """
    raw = desktop_path.read_text(encoding="utf-8", errors="replace")
    lines = [line.rstrip("\r") for line in raw.splitlines()]
    out: List[str] = []
    for line in lines:
        # Auto-prefix non-standard custom group headers with "X-" per FreeDesktop spec.
        # Standard groups are [Desktop Entry] and [Desktop Action <name>].
        gm = _DESKTOP_GROUP_RE.match(line.strip())
        if gm:
            group_name = gm.group(1)
            if (
                group_name != "Desktop Entry"
                and not group_name.startswith("Desktop Action ")
                and not group_name.startswith("X-")
            ):
                new_group = f"[X-{group_name}]"
                log.debug("Prefixing non-standard desktop group header: [%s] -> %s", group_name, new_group)
                line = new_group
        # Strip invalid Version= lines (e.g. "Version=2.4.2" instead of spec "1.0"-"1.5")
        if line.startswith("Version=") and not _VALID_DESKTOP_VERSION_RE.match(line):
            log.debug("Stripping non-spec desktop entry line: %s", line)
            continue
        # Strip file extension from relative Icon= names (keep absolute paths untouched)
        if line.startswith("Icon=") and not line[5:].startswith("/"):
            for ext in (".png", ".svgz", ".svg", ".xpm"):
                if line.endswith(ext):
                    log.debug("Stripping icon extension from desktop entry: %s", line)
                    line = line[: -len(ext)]
                    break
        # Ensure list-type keys end with a trailing semicolon
        for key in DESKTOP_LIST_KEYS:
            if line.startswith(f"{key}=") and line != f"{key}=" and not line.endswith(";"):
                line += ";"
                break
        out.append(line)
    desktop_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def normalize_and_validate_desktop(appdir: Path) -> Path:
    """Locate, normalize, validate, and rewrite Exec= on the primary .desktop file."""
    top_desktops = sorted(p for p in appdir.glob("*.desktop") if p.is_file())
    if top_desktops:
        desktop = top_desktops[0]
    else:
        all_desktops = sorted(p for p in appdir.rglob("*.desktop") if p.is_file())
        if not all_desktops:
            raise RuntimeError("No .desktop file found in AppDir")
        src_desktop = all_desktops[0]
        desktop = appdir / src_desktop.name
        if src_desktop.resolve() != desktop.resolve():
            shutil.copy2(src_desktop, desktop)
            log.info("Copied fallback .desktop file to AppDir root: %s", desktop.name)

    fix_desktop_file(desktop)

    if shutil.which("desktop-file-validate"):
        res = subprocess.run(
            ["desktop-file-validate", str(desktop)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.stdout.strip():
            log.info("%s", res.stdout.strip())
        if res.stderr.strip():
            log.warning("%s", res.stderr.strip())
        if res.returncode != 0:
            raise RuntimeError(f"desktop-file-validate failed for {desktop.name}")

    text = desktop.read_text(encoding="utf-8", errors="replace")
    new_lines: List[str] = []
    for line in text.splitlines():
        if line.startswith("Exec="):
            rhs = line[5:]
            parts = rhs.split(" ", 1)
            cmd = os.path.basename(parts[0])
            rest = (" " + parts[1]) if len(parts) > 1 else ""
            new_lines.append(f"Exec={cmd}{rest}")
        else:
            new_lines.append(line)
    desktop.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return desktop


def strip_desktop_icon_extensions(appdir: Path) -> None:
    """Remove .png/.svg/.svgz/.xpm suffixes from Icon= lines in root .desktop files."""
    for desktop in appdir.glob("*.desktop"):
        if not desktop.is_file():
            continue
        lines = desktop.read_text(encoding="utf-8", errors="replace").splitlines()
        updated = []
        for line in lines:
            if line.startswith("Icon="):
                for ext in (".png", ".svgz", ".svg", ".xpm"):
                    if line.endswith(ext):
                        line = line[: -len(ext)]
                        break
            updated.append(line)
        desktop.write_text("\n".join(updated) + "\n", encoding="utf-8")


_ICON_DIM_RE = re.compile(r"(?:^|[\\/])(\d+)x(\d+)(?:[\\/]|$)")


def _icon_png_size(path: Path) -> int:
    """Return icon pixel dimension from path (<N>x<N>) or PNG IHDR header (0 if unknown)."""
    m = _ICON_DIM_RE.search(str(path))
    if m:
        return max(int(m.group(1)), int(m.group(2)))
    try:
        with open(path, "rb") as f:
            hdr = f.read(24)
        if len(hdr) == 24 and hdr[:8] == b"\x89PNG\r\n\x1a\n" and hdr[12:16] == b"IHDR":
            w = int.from_bytes(hdr[16:20], "big")
            h = int.from_bytes(hdr[20:24], "big")
            return max(w, h)
    except OSError:
        pass
    return 0


def ensure_diricon(appdir: Path, desktop: Path) -> None:
    """Ensure a top-level PNG/XPM matching Icon= in desktop exists for appimagetool (.DirIcon)."""
    icon_name = ""
    for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("Icon="):
            icon_name = line.split("=", 1)[1].strip()
            break
    if not icon_name:
        return
    if (
        (appdir / f"{icon_name}.png").is_file()
        or (appdir / f"{icon_name}.xpm").is_file()
        or (appdir / f"{icon_name}.svg").is_file()
    ):
        return

    search_roots = [appdir / "usr/share/icons", appdir / "usr/share/pixmaps"]
    pngs: List[Path] = []
    for sr in search_roots:
        if sr.is_dir():
            for p in sr.rglob("*"):
                if p.is_file() and p.name.lower() == f"{icon_name}.png".lower():
                    pngs.append(p)

    best_png: Optional[Path] = None
    best_size = 0
    if pngs:
        best_png = sorted(pngs, key=lambda p: (_icon_png_size(p), _natural_sort_key(str(p))), reverse=True)[0]
        best_size = _icon_png_size(best_png)
        if best_size == 0 or best_size >= 64:
            shutil.copy2(best_png, appdir / f"{icon_name}.png")
            log.info("Selected .DirIcon PNG: %s -> %s.png", best_png.relative_to(appdir), icon_name)
            return

    svgs: List[Path] = []
    for sr in [appdir, *search_roots]:
        if sr.is_dir():
            for p in sr.rglob("*"):
                if p.is_file() and p.name.lower() == f"{icon_name}.svg".lower():
                    svgs.append(p)
                    break
        if svgs:
            break

    if svgs:
        svg_src = svgs[0]
        out_png = appdir / f"{icon_name}.png"
        if shutil.which("convert"):
            log.info("Converting SVG icon to 256x256 PNG (convert): %s -> %s", svg_src.relative_to(appdir), out_png.name)
            subprocess.run(
                ["convert", "-background", "none", str(svg_src), "-resize", "256x256", str(out_png)],
                capture_output=True,
                check=False,
            )
            if out_png.is_file():
                return
        if shutil.which("rsvg-convert"):
            log.info("Converting SVG icon to 256x256 PNG (rsvg-convert): %s -> %s", svg_src.relative_to(appdir), out_png.name)
            subprocess.run(
                ["rsvg-convert", "-w", "256", "-h", "256", str(svg_src), "-o", str(out_png)],
                capture_output=True,
                check=False,
            )
            if out_png.is_file():
                return
        if best_png is None:
            out_svg = appdir / f"{icon_name}.svg"
            if svg_src.resolve() != out_svg.resolve():
                shutil.copy2(svg_src, out_svg)
            log.info("Selected .DirIcon SVG (no PNG converter available): %s -> %s", svg_src.relative_to(appdir), out_svg.name)
            return

    if best_png is not None:
        shutil.copy2(best_png, appdir / f"{icon_name}.png")
        log.info("Selected .DirIcon PNG: %s -> %s.png", best_png.relative_to(appdir), icon_name)


def compile_schemas_and_mime(appdir: Path) -> None:
    """Compile bundled GLib schemas and MIME database when present."""
    schemas_dir = appdir / "usr/share/glib-2.0/schemas"
    if schemas_dir.is_dir() and shutil.which("glib-compile-schemas"):
        log.debug("Compiling GLib schemas in %s", schemas_dir)
        subprocess.run(["glib-compile-schemas", "."], cwd=str(schemas_dir), check=False)

    mime_pkg = appdir / "usr/share/mime/packages"
    if mime_pkg.is_dir() and shutil.which("update-mime-database"):
        log.debug("Compiling MIME database in usr/share/mime")
        subprocess.run(
            ["update-mime-database", str(appdir / "usr/share/mime")],
            capture_output=True,
            check=False,
        )


def _find_bundled_loader(appdir: Path) -> Optional[Path]:
    """Locate the bundled dynamic linker (ld-linux*.so.*) inside AppDir."""
    for p in appdir.rglob("ld-linux*.so.*"):
        if len(p.relative_to(appdir).parts) <= 4:
            return p
    return None


def generate_pixbuf_cache(appdir: Path, bundle_libc: bool) -> None:
    """Auto-generate relocatable gdk-pixbuf loaders.cache when loaders exist."""
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return
    loaders_dirs = [
        p
        for p in usr_lib.rglob("loaders")
        if p.is_dir() and "gdk-pixbuf-2.0" in p.parts
    ]
    if not loaders_dirs:
        return
    loaders_dir = loaders_dirs[0]
    cache_file = loaders_dir.parent / "loaders.cache"
    if cache_file.is_file() and cache_file.stat().st_size > 0:
        return

    rel_loaders = str(loaders_dir.relative_to(appdir))
    env = os.environ.copy()
    env["GDK_PIXBUF_MODULEDIR"] = rel_loaders

    if bundle_libc:
        loader = _find_bundled_loader(appdir)
        query_bins = [p for p in usr_lib.rglob("gdk-pixbuf-query-loaders") if p.is_file()]
        if loader and query_bins:
            lib_path = (
                "lib:lib64:usr/lib:usr/lib/x86_64-linux-gnu:usr/lib/aarch64-linux-gnu:"
                "usr/lib/i386-linux-gnu:lib/x86_64-linux-gnu:lib/aarch64-linux-gnu:lib/i386-linux-gnu"
            )
            res = subprocess.run(
                [str(loader), "--library-path", lib_path, str(query_bins[0])],
                cwd=str(appdir),
                env=env,
                capture_output=True,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                cache_file.write_bytes(res.stdout)
                log.info("Generated gdk-pixbuf loaders.cache via bundled ld-linux")
    elif shutil.which("gdk-pixbuf-query-loaders"):
        res = subprocess.run(
            ["gdk-pixbuf-query-loaders"],
            cwd=str(appdir),
            env=env,
            capture_output=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            cache_file.write_bytes(res.stdout)
            log.info("Generated gdk-pixbuf loaders.cache")


def install_glycin_bwrap_shim(appdir: Path, bundle_libc: bool) -> None:
    """Install /bin/sh bwrap shim under bundle_libc when glycin-loaders are bundled."""
    if not bundle_libc or not (appdir / "usr/libexec/glycin-loaders").is_dir():
        return
    bwrap = appdir / "usr/bin/bwrap"
    if bwrap.is_file():
        try:
            if bwrap.read_bytes().startswith(b"#!/bin/sh"):
                return
        except OSError:
            pass
    bwrap.parent.mkdir(parents=True, exist_ok=True)
    bwrap.write_text(
        '#!/bin/sh\n'
        'HERE="$(dirname "$(readlink -f "$0")")/../.."\n'
        'while [ $# -gt 0 ]; do\n'
        '  case "$1" in\n'
        '    /usr/libexec/glycin-loaders/*)\n'
        '      BIN="$HERE$1"\n'
        '      shift\n'
        '      LOADER="$(find "$HERE" -maxdepth 4 -name \'ld-linux*.so.*\' 2>/dev/null | head -n 1)"\n'
        '      LIB_PATH="$HERE/lib:$HERE/lib64:$HERE/usr/lib:$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu:$HERE/lib/x86_64-linux-gnu:$HERE/lib/aarch64-linux-gnu:$HERE/lib/i386-linux-gnu"\n'
        '      exec "$LOADER" --library-path "$LIB_PATH" "$BIN" "$@"\n'
        '      ;;\n'
        '  esac\n'
        '  shift\n'
        'done\n'
        'exit 1\n',
        encoding="utf-8",
    )
    os.chmod(bwrap, 0o755)
    log.info("Installed glycin bwrap shim at usr/bin/bwrap")


def install_python3_libc_shim(appdir: Path, bundle_libc: bool) -> None:
    """Wrap bundled python3.<minor> under bundle_libc for multiprocessing.spawn compatibility."""
    if not bundle_libc:
        return
    usr_bin = appdir / "usr/bin"
    if not usr_bin.is_dir():
        return
    py3_link = usr_bin / "python3"
    if py3_link.is_file() and not py3_link.is_symlink():
        try:
            if py3_link.read_bytes().startswith(b"#!/bin/sh"):
                return
        except OSError:
            pass

    candidates = [
        p
        for p in usr_bin.iterdir()
        if p.is_file()
        and not p.is_symlink()
        and re.match(r"^python3\.\d+$", p.name)
    ]
    if not candidates:
        return
    bundled_py = sorted(candidates, key=lambda p: version_sort_key(p.name.replace("python", "")))[-1]
    py_bin = usr_bin / "python3.bin"
    shutil.move(str(bundled_py), str(py_bin))
    if py3_link.exists() or py3_link.is_symlink():
        py3_link.unlink()

    py3_link.write_text(
        '#!/bin/sh\n'
        'HERE="$(dirname "$(dirname "$(dirname "$(readlink -f "$0")")")")"\n'
        'LOADER="$(find "$HERE" -maxdepth 4 -name \'ld-linux*.so.*\' 2>/dev/null | head -n 1)"\n'
        'LIB_PATH="$HERE/lib:$HERE/lib64:$HERE/usr/lib:$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu:$HERE/lib/x86_64-linux-gnu:$HERE/lib/aarch64-linux-gnu:$HERE/lib/i386-linux-gnu"\n'
        'exec "$LOADER" --library-path "$LIB_PATH" --argv0 "$HERE/usr/bin/python3" "$HERE/usr/bin/python3.bin" "$@"\n',
        encoding="utf-8",
    )
    os.chmod(py3_link, 0o755)
    log.info("Wrapped %s -> usr/bin/python3.bin with ld-linux --argv0 shim", bundled_py.name)



def install_qtwebengine_libc_shim(appdir: Path, bundle_libc: bool) -> None:
    """Wrap bundled QtWebEngineProcess under bundle_libc so it uses bundled ld-linux."""
    if not bundle_libc:
        return
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return
    for qwe in sorted(usr_lib.rglob("QtWebEngineProcess")):
        if not qwe.is_file() or qwe.is_symlink():
            continue
        try:
            if qwe.read_bytes().startswith(b"#!/bin/sh"):
                continue
        except OSError:
            continue
        qwe_bin = qwe.with_name("QtWebEngineProcess.bin")
        shutil.move(str(qwe), str(qwe_bin))
        depth = len(qwe.parent.relative_to(appdir).parts)
        rel_up = "/".join([".."] * depth)
        qwe.write_text(
            "#!/bin/sh\n"
            'SELF_DIR="$(dirname "$(readlink -f "$0")")"\n'
            f'HERE="$SELF_DIR/{rel_up}"\n'
            'LOADER="$(find "$HERE" -maxdepth 4 -name \'ld-linux*.so.*\' 2>/dev/null | head -n 1)"\n'
            'LIB_PATH="$HERE/lib:$HERE/lib64:$HERE/usr/lib:$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu:$HERE/lib/x86_64-linux-gnu:$HERE/lib/aarch64-linux-gnu:$HERE/lib/i386-linux-gnu"\n'
            'exec "$LOADER" --library-path "$LIB_PATH" "$SELF_DIR/QtWebEngineProcess.bin" "$@"\n',
            encoding="utf-8",
        )
        os.chmod(qwe, 0o755)
        log.info("Wrapped %s with ld-linux shim", qwe.relative_to(appdir))



_WRAP_BIN_SEARCH_DIRS = ("usr/bin", "usr/sbin", "usr/games", "bin", "sbin")


def _locate_wrap_target(appdir: Path, entry: str) -> Optional[Path]:
    """Resolve a `wrap_bins:` entry (bare name or AppDir-relative path) inside `appdir`."""
    cleaned = entry.strip().lstrip("/")
    if not cleaned:
        return None
    if "/" in cleaned:
        candidate = appdir / cleaned
        return candidate if candidate.exists() or candidate.is_symlink() else None
    for rel_dir in _WRAP_BIN_SEARCH_DIRS:
        candidate = appdir / rel_dir / cleaned
        if candidate.exists() or candidate.is_symlink():
            return candidate
    return None


def install_wrap_bins_shims(
    appdir: Path,
    wrap_bins: Sequence[str],
    bundle_libc: bool,
    extra_lib_dirs: Optional[Sequence[str]] = None,
) -> int:
    """Wrap declared helper ELF binaries with bundled `ld-linux --library-path` shims.

    Under `bundle_libc: true`, child processes spawned by the main app (for example
    `mpv`, `ffmpeg`, `gs`, or CLI helpers) are executed by the host kernel loader
    by default, which crashes against an older host glibc. Listing them in `wrap_bins:`
    moves each ELF binary to `<name>.bin` and replaces `<name>` with a pure POSIX
    `/bin/sh` wrapper pointing at the AppDir's bundled `ld-linux` and library paths
    (including detected private library directories such as `pulseaudio`).

    Skips gracefully when `bundle_libc` is False, when the target is missing (logs a
    warning), when it is a symlink, when `<name>.bin` already exists, or when it is
    already a script (e.g. a custom arg-filtering wrapper created in `script:`).
    Returns the number of binaries wrapped.
    """
    if not bundle_libc or not wrap_bins:
        return 0

    from .apprun import _format_extra_lib_suffix, detect_private_lib_dirs

    if extra_lib_dirs is None:
        extra_lib_dirs = detect_private_lib_dirs(appdir)
    extra_suffix = _format_extra_lib_suffix(extra_lib_dirs, "$HERE")

    wrapped = 0
    seen = set()
    for raw_entry in wrap_bins:
        target = _locate_wrap_target(appdir, raw_entry)
        if target is None:
            log.warning("wrap_bins entry not found in AppDir (skipping): %s", raw_entry)
            continue
        if target in seen:
            continue
        seen.add(target)

        if target.is_symlink() or not target.is_file():
            log.debug("Skipping non-regular wrap_bins target: %s", target.relative_to(appdir))
            continue

        backup = target.with_name(f"{target.name}.bin")
        if backup.exists():
            log.debug("wrap_bins target already wrapped (%s exists): %s", backup.name, target.relative_to(appdir))
            continue

        # Read only the first 4 bytes to confirm the file is an ELF executable.
        try:
            with open(target, "rb") as fh:
                magic = fh.read(4)
        except OSError:
            continue
        if magic != b"\x7fELF":
            log.debug("Skipping non-ELF wrap_bins target (already a script?): %s", target.relative_to(appdir))
            continue

        shutil.move(str(target), str(backup))
        depth = len(target.parent.relative_to(appdir).parts)
        rel_up = "/".join([".."] * depth) if depth > 0 else "."
        lib_path = (
            "$HERE/lib:$HERE/lib64:$HERE/usr/lib"
            ":$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu"
            ":$HERE/lib/x86_64-linux-gnu:$HERE/lib/aarch64-linux-gnu:$HERE/lib/i386-linux-gnu"
            f"{extra_suffix}"
        )
        wrapper = (
            "#!/bin/sh\n"
            'SELF_DIR="$(dirname "$(readlink -f "$0")")"\n'
            f'HERE="$(cd "$SELF_DIR/{rel_up}" && pwd)"\n'
            'LOADER="$(find "$HERE" -maxdepth 4 -name \'ld-linux*.so.*\' 2>/dev/null | head -n 1)"\n'
            f'LIB_PATH="{lib_path}"\n'
            f'exec "$LOADER" --library-path "$LIB_PATH" --argv0 "$0" "$SELF_DIR/{backup.name}" "$@"\n'
        )
        target.write_text(wrapper, encoding="utf-8")
        os.chmod(target, 0o755)
        log.info("Wrapped %s -> %s with ld-linux shim", target.relative_to(appdir), backup.name)
        wrapped += 1
    return wrapped


def apply_binpatch(appdir: Path) -> int:
    """Replace /usr with ././ inside usr/ files (preserving /usr/bin/env).

    Returns the number of files modified.
    """
    usr_dir = appdir / "usr"
    if not usr_dir.is_dir():
        return 0
    log.info("Applying binpatch (/usr -> ././) across usr/...")
    count = 0
    for p in usr_dir.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        data = p.read_bytes()
        if b"/usr" in data:
            patched = data.replace(b"/usr", b"././").replace(b"././/bin/env", b"/usr/bin/env")
            if patched != data:
                p.write_bytes(patched)
                count += 1
    log.info("Applied binpatch (/usr -> ././) to %d file(s)", count)
    return count


_UNION_PRELOAD_URLS = (
    "https://raw.githubusercontent.com/project-portable/libunionpreload/master/libunionpreload.c",
    "https://raw.githubusercontent.com/mikix/deb2snap/master/src/preload.c",
)


def build_union_preload(appdir: Path) -> None:
    """Download and compile libunionpreload.so for union: true recipes."""
    log.warning(
        "union: true builds legacy libunionpreload.so, which may not intercept "
        "newer glibc 2.41 / GLib 2.84 openat calls on Debian Trixie."
    )
    src_dir = appdir / "usr/src"
    src_dir.mkdir(parents=True, exist_ok=True)
    src_file = src_dir / "libunionpreload.c"
    tmp = src_dir / "preload.c"

    last_err: Optional[Exception] = None
    for url in _UNION_PRELOAD_URLS:
        try:
            log.info("Downloading libunionpreload source: %s", url)
            download_file(url, tmp)
            last_err = None
            break
        except Exception as exc:
            log.warning("Failed to fetch %s (%s); trying next mirror...", url, exc)
            last_err = exc
    if last_err is not None:
        raise RuntimeError(f"Could not download libunionpreload source from any mirror: {last_err}") from last_err

    code = tmp.read_text(encoding="utf-8", errors="replace")
    tmp.unlink()
    for old, new in (("SNAPPY", "UNION"), ("SNAPP", "UNION"), ("SNAP", "UNION"), ("snappy", "union")):
        code = code.replace(old, new)
    src_file.write_text(code, encoding="utf-8")

    out_so = appdir / "libunionpreload.so"
    subprocess.run(
        [
            "gcc",
            "-shared",
            "-fPIC",
            str(src_file),
            "-o",
            str(out_so),
            "-ldl",
            '-DUNION_LIBNAME="libunionpreload.so"',
        ],
        check=True,
    )
    if shutil.which("strip"):
        subprocess.run(["strip", str(out_so)], check=False)


def delete_blacklisted(
    appdir: Path,
    excludelist_path: Path,
    bundle_libc: bool,
    include_libs: Sequence[str],
) -> int:
    """Remove system libraries listed in excludelist (honoring bundle_libc & include_libs)."""
    keep = set(include_libs)
    matched_keep = set()
    blacklist: List[str] = []
    for raw in excludelist_path.read_text(encoding="utf-8", errors="replace").splitlines():
        lib = raw.split("#", 1)[0].strip()
        if not lib:
            continue
        if bundle_libc and LIBC_LIB_PATTERNS.match(lib):
            continue
        if lib in keep:
            matched_keep.add(lib)
            log.info("Keeping excluded library (recipe override): %s", lib)
            continue
        blacklist.append(lib)
    for lib in sorted(keep - matched_keep):
        log.debug("include_libs entry not in excludelist (no-op): %s", lib)

    blacklist_set = set(blacklist)
    appdir_resolved = appdir.resolve()
    removed = 0

    for p in list(appdir.rglob("*")):
        if "usr/optional" in str(p.relative_to(appdir)):
            continue
        if p.name not in blacklist_set:
            continue
        if p.is_symlink():
            try:
                target = p.resolve(strict=True)
                if appdir_resolved in target.parents and target.exists():
                    target.unlink()
                    log.debug("removed %s", target)
                    removed += 1
            except OSError:
                pass
            if p.exists() or p.is_symlink():
                p.unlink()
                log.debug("removed %s", p)
                removed += 1
        elif p.is_file():
            p.unlink()
            log.debug("removed %s", p)
            removed += 1

    for dev_dir in ("usr/include", "usr/lib/cmake", "usr/lib/pkgconfig"):
        dp = appdir / dev_dir
        if dp.exists():
            shutil.rmtree(dp, ignore_errors=True)
    for la in appdir.rglob("*.la"):
        if la.is_file() or la.is_symlink():
            la.unlink(missing_ok=True)

    log.info("Removed %d blacklisted library file(s)/symlink(s)", removed)
    return removed


def normalize_permissions(appdir: Path) -> None:
    """Ensure AppDir files/directories are world-readable/traversable (chmod -R a+rX)."""
    for dirpath, _dirnames, filenames in os.walk(appdir):
        dp = Path(dirpath)
        try:
            mode = dp.stat().st_mode
            os.chmod(dp, mode | 0o555)
        except OSError:
            pass
        for fname in filenames:
            fp = dp / fname
            if fp.is_symlink():
                continue
            try:
                mode = fp.stat().st_mode
                extra = 0o444 | (0o111 if (mode & 0o111) else 0)
                os.chmod(fp, mode | extra)
            except OSError:
                pass
