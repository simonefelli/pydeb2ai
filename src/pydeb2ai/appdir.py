"""AppDir assembly, desktop/icon processing, shims, and library pruning.

Each helper is one step of `cli.run_build()` Phase 3 and is safe to re-run on an
AppDir that already went through it (shims detect themselves, copies skip
existing targets), which keeps `script:` workarounds composable.
"""

import glob
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import struct
import subprocess
import tempfile
import zipfile
import zlib
from typing import AbstractSet, Dict, List, Optional, Sequence, Set, Tuple

from .apprun import BUNDLED_LIB_DIRS, LOADER_BIN_DIR, bundled_lib_path, detect_private_lib_dirs, render_ld_shim, sh_find_loader
from .apt import download_file, read_list_file
from .debver import version_sort_key
from .lists import glibc_libs

log = logging.getLogger("pydeb2ai.appdir")

# glibc runtime libraries kept (not pruned by `excludelist`) under `bundle_libc: true`:
# the `[glibc]` section of data/excludelist (v1.0.57, lists.py), every library libc6
# ships, because parts of two glibc releases must not be mixed.
LIBC_LIBS = glibc_libs()

# Desktop Entry keys whose value is a ';'-separated list; the spec requires the trailing ';'
# that some packages omit. Not `Implements=`: desktop-file-validate (0.28) reads its
# trailing ';' as an empty interface name and fails (v1.1.13, Nextcloud's
# `Implements=org.freedesktop.CloudProviders`).
DESKTOP_LIST_KEYS = (
    "Actions",
    "Categories",
    "Keywords",
    "MimeType",
    "NotShowIn",
    "OnlyShowIn",
)

# hicolor theme sizes populated by `copy_hicolor_icons()` (pkg2appimage defaults).
_ICON_SIZES = (22, 24, 32, 48, 64, 128, 256, 512)
# Version= is the version of the Desktop Entry spec the file follows (1.0 to 1.5), not the app's
# version.
_VALID_DESKTOP_VERSION_RE = re.compile(r"^Version=1\.[0-5]$")
_NUM_RE = re.compile(r"(\d+)")
# Icon file extensions stripped from relative `Icon=` values (longest-first per stem).
_ICON_EXTENSIONS = (".png", ".svgz", ".svg", ".xpm")
# A pixel size inside a path counts only as a whole number: `24` must not match
# `1024x1024`, and `64` must not match the `64` inside `x86_64`.
_SIZE_TOKEN_TMPL = r"(?<![0-9A-Za-z_]){size}(?![0-9])"


def _natural_sort_key(path_str: str):
    """Natural sort key ("icon10" after "icon9") used as an icon tie-breaker."""
    return [int(tok) if tok.isdigit() else tok.lower() for tok in _NUM_RE.split(path_str)]


def _path_has_size(rel_path: str, size: int) -> bool:
    """Return True when `rel_path` contains `size` as a standalone number."""
    return re.search(_SIZE_TOKEN_TMPL.format(size=size), rel_path) is not None


def _strip_icon_extension(value: str) -> str:
    """Drop a trailing image extension from an `Icon=` value (`app.png` -> `app`)."""
    for ext in _ICON_EXTENSIONS:
        if value.endswith(ext):
            return value[: -len(ext)]
    return value


def extract_deb(deb_path: Path, target_dir: Path) -> None:
    """Extract a .deb archive using dpkg-deb -x, falling back to ar + tar.

    The fallback keeps `--draft` inspection and tests working on hosts without
    `dpkg-deb`, and covers every data member compression dpkg supports.
    """
    log.debug("Extracting %s...", deb_path.name)
    # dpkg-deb knows every format dpkg itself accepts, so it is tried first.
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

    # A .deb is an ar archive: debian-binary, control.tar.*, data.tar.*. Find the data member
    # and its compression.
    ar_list = subprocess.run(["ar", "t", str(deb_path)], capture_output=True, text=True, check=True)
    member = None
    for line in ar_list.stdout.splitlines():
        if re.match(r"^data\.tar(?:\.(?:zst|xz|gz|bz2|lzma))?$", line.strip()):
            member = line.strip()
            break
    if not member:
        raise RuntimeError(f"Unsupported or missing data archive in {deb_path}")

    tar_flags = {
        "data.tar.zst": ["--zstd", "-xf", "-"],
        "data.tar.xz": ["-xJf", "-"],
        "data.tar.gz": ["-xzf", "-"],
        "data.tar.bz2": ["-xjf", "-"],
        "data.tar.lzma": ["--lzma", "-xf", "-"],
        "data.tar": ["-xf", "-"],
    }[member]

    # Stream `ar p` (member to stdout) straight into tar without a temporary file.
    p_ar = subprocess.Popen(
        ["ar", "p", str(deb_path), member], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )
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


# --- Debian alternatives (v1.1.2) ---------------------------------------------------------
# Some packages never ship the command users type: gnuplot-qt has usr/bin/gnuplot-qt, and
# its postinst runs `update-alternatives --install /usr/bin/gnuplot gnuplot
# /usr/bin/gnuplot-qt 100 --slave /usr/share/gnuplot/gnuplot.gih gnuplot.gih ...`.
# Maintainer scripts never run in an AppDir, so the links are made from their text.


def read_deb_control_member(deb_path: Path, name: str) -> str:
    """Return the text of control member `name` (`postinst`) of a .deb, or "" if absent.

    `dpkg-deb --info DEB NAME` first; without dpkg-deb, `ar` + `tar` as in `extract_deb`.
    """
    if shutil.which("dpkg-deb"):
        res = subprocess.run(["dpkg-deb", "--info", str(deb_path), name], capture_output=True, check=False)
        return res.stdout.decode("utf-8", "replace") if res.returncode == 0 else ""
    try:
        ar_list = subprocess.run(["ar", "t", str(deb_path)], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return ""
    member = next((m.strip() for m in ar_list.stdout.splitlines()
                   if re.match(r"^control\.tar(?:\.(?:zst|xz|gz))?$", m.strip())), "")
    if not member:
        return ""
    flag = {"control.tar.zst": ["--zstd"], "control.tar.xz": ["-J"], "control.tar.gz": ["-z"]}.get(member, [])
    p_ar = subprocess.Popen(["ar", "p", str(deb_path), member], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        res = subprocess.run(["tar", *flag, "-xOf", "-", f"./{name}"], stdin=p_ar.stdout,
                             capture_output=True, check=False)
    finally:
        if p_ar.stdout:
            p_ar.stdout.close()
        p_ar.wait()
    return res.stdout.decode("utf-8", "replace") if res.returncode == 0 else ""


def _literal_path(value: str) -> bool:
    """True for an absolute path with no shell expansion left in it."""
    return value.startswith("/") and not any(c in value for c in "$`*?")


def parse_alternatives(script: str) -> List[Tuple[str, str, int, List[Tuple[str, str]]]]:
    """Find `update-alternatives --install LINK NAME PATH PRIO [--slave LINK NAME PATH]...`.

    Returns (link, path, priority, [(slave link, slave path), ...]) for each call whose
    paths are literal; calls that build a path from a shell variable are skipped.
    """
    text = script.replace("\\\n", " ")
    found: List[Tuple[str, str, int, List[Tuple[str, str]]]] = []
    for line in text.splitlines():
        if "update-alternatives" not in line or "--install" not in line:
            continue
        try:
            lex = shlex.shlex(line, posix=True, punctuation_chars=";&|")
            lex.whitespace_split = True
            lex.commenters = "#"
            tokens = list(lex)
        except ValueError:
            continue
        for i, tok in enumerate(tokens):
            if tok != "--install" or not any(t.endswith("update-alternatives") for t in tokens[:i]):
                continue
            args = tokens[i + 1:i + 5]
            if len(args) < 4:
                continue
            link, _name, path, prio = args
            slaves: List[Tuple[str, str]] = []
            k = i + 5
            while k < len(tokens) and tokens[k] == "--slave" and k + 3 < len(tokens):
                slaves.append((tokens[k + 1], tokens[k + 3]))
                k += 4
            if not (prio.lstrip("-").isdigit() and _literal_path(link) and _literal_path(path)):
                continue
            slaves = [(sl, sp) for sl, sp in slaves if _literal_path(sl) and _literal_path(sp)]
            found.append((link, path, int(prio), slaves))
    return found


def _exists_in_appdir(appdir: Path, abs_path: str) -> bool:
    """True when `abs_path` (a host-style /usr/... path) is a file or link in the AppDir."""
    p = appdir / abs_path.lstrip("/")
    return p.exists() or p.is_symlink()


def _make_relative_link(appdir: Path, link: str, target: str) -> bool:
    """Link AppDir `link` to AppDir `target` (relative); False when `link` already exists."""
    link_p = appdir / link.lstrip("/")
    if link_p.exists() or link_p.is_symlink():
        return False
    link_p.parent.mkdir(parents=True, exist_ok=True)
    rel = os.path.relpath(appdir / target.lstrip("/"), link_p.parent)
    os.symlink(rel, link_p)
    return True


def apply_debian_alternatives(appdir: Path, debs: Sequence[Path]) -> List[str]:
    """Create the links that the bundled packages' `update-alternatives` calls would make.

    For each link, the highest-priority choice whose program is in the AppDir wins (as
    in dpkg's automatic mode), with its `--slave` links. A link that already exists in
    the AppDir is never replaced. Returns "link -> target" strings (AppDir-relative).
    """
    choices: Dict[str, Tuple[int, str, List[Tuple[str, str]]]] = {}
    for deb in debs:
        script = read_deb_control_member(deb, "postinst")
        if "update-alternatives" not in script:
            continue
        for link, path, prio, slaves in parse_alternatives(script):
            if not _exists_in_appdir(appdir, path):
                continue
            best = choices.get(link)
            if best is None or prio > best[0]:
                choices[link] = (prio, path, slaves)
    made: List[str] = []
    for link in sorted(choices):
        _prio, path, slaves = choices[link]
        pairs = [(link, path)] + [(sl, sp) for sl, sp in slaves if _exists_in_appdir(appdir, sp)]
        for lk, tg in pairs:
            if _make_relative_link(appdir, lk, tg):
                made.append(f"{lk.lstrip('/')} -> {tg.lstrip('/')}")
    if made:
        log.info("Debian alternatives (from the packages' postinst): %s", ", ".join(made))
    return made


# --- Packages without a .desktop file (v1.1.2) --------------------------------------------
# Command-line programs (gnuplot) ship no .desktop file and no icon, but appimagetool needs
# both. The build writes a terminal launcher and a placeholder icon instead of stopping
# with "No .desktop file found in AppDir".


def _placeholder_icon_png(size: int = 256) -> bytes:
    """A generic program icon: a dark rounded square with a green `>_` prompt (RGBA PNG)."""
    radius = size // 8
    bg = (46, 52, 54, 255)
    fg = (138, 226, 52, 255)
    unit = size // 16
    rows: List[bytes] = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            # Rounded corners: outside the corner circles is transparent.
            cx = radius if x < radius else (size - 1 - radius if x > size - 1 - radius else x)
            cy = radius if y < radius else (size - 1 - radius if y > size - 1 - radius else y)
            if (x - cx) ** 2 + (y - cy) ** 2 > radius * radius:
                row += b"\0\0\0\0"
                continue
            px = bg
            # `>`: two thick diagonal strokes meeting at the middle-left of the square.
            u, v = x / unit, y / unit
            if 3 <= u <= 8 and 4 <= v <= 12 and abs((u - 3) - (4 - abs(v - 8))) <= 0.9:
                px = fg
            # `_`: a bar to the right of it.
            if 9 <= u <= 13 and 11 <= v <= 12:
                px = fg
            row += bytes(px)
        rows.append(b"\0" + bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One PNG chunk: length, type, data, CRC32 of type + data."""
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def write_placeholder_icon(path: Path) -> None:
    """Write the generic program icon (256 px PNG) to `path`."""
    path.write_bytes(_placeholder_icon_png())


def _icon_in_appdir(appdir: Path, name: str) -> bool:
    """True when an icon file `<name>.png/.svg/.xpm` is at the root or in usr/share/{icons,pixmaps}."""
    names = {f"{name}{ext}".lower() for ext in (".png", ".svg", ".xpm")}
    if any((appdir / n).is_file() for n in names):
        return True
    for root in (appdir / "usr/share/icons", appdir / "usr/share/pixmaps"):
        if root.is_dir() and any(p.name.lower() in names for p in root.rglob("*") if p.is_file()):
            return True
    return False


def _fallback_program(appdir: Path, app: str, lowerapp: str) -> Optional[str]:
    """The usr/bin program a generated launcher starts: `<app>`, or the shortest `<app>*`."""
    bin_dir = appdir / "usr/bin"
    if not bin_dir.is_dir():
        return None
    progs = sorted(p.name for p in bin_dir.iterdir()
                   if (p.is_file() or p.is_symlink()) and os.access(p, os.X_OK))
    for want in (app, lowerapp):
        if want in progs:
            return want
    prefixed = sorted((n for n in progs if n.lower().startswith(lowerapp)), key=lambda n: (len(n), n))
    return prefixed[0] if prefixed else None


def write_fallback_desktop(appdir: Path, app: str, lowerapp: str) -> Optional[Path]:
    """Write `<lowerapp>.desktop` (Terminal=true) when the AppDir has no .desktop file at all.

    Returns the new file, or None when a .desktop file exists. Raises RuntimeError when
    there is no usr/bin program named after the app either. Also writes a placeholder
    `<lowerapp>.png` when the AppDir has no icon of that name.
    """
    if any(p.is_file() for p in appdir.rglob("*.desktop")):
        return None
    prog = _fallback_program(appdir, app, lowerapp)
    if not prog:
        raise RuntimeError(
            f"No .desktop file found in AppDir, and no usr/bin/{lowerapp}* program to write one for; "
            "put a .desktop file at the AppDir root in script:")
    desktop = appdir / f"{lowerapp}.desktop"
    desktop.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={app}\n"
        f"Comment={app} (command-line program; launcher written by pydeb2ai)\n"
        f"Exec={prog}\n"
        f"Icon={lowerapp}\n"
        "Terminal=true\n"
        "Categories=Utility;\n",
        encoding="utf-8",
    )
    log.info("No .desktop file in the bundled packages (a command-line program): wrote %s for "
             "usr/bin/%s with Terminal=true; put your own at the AppDir root in script: for a GUI app",
             desktop.name, prog)
    if not _icon_in_appdir(appdir, lowerapp):
        write_placeholder_icon(appdir / f"{lowerapp}.png")
        log.info("No icon named %s in the bundled packages: wrote a generic placeholder %s.png",
                 lowerapp, lowerapp)
    return desktop


def copy_hicolor_icons(appdir: Path, lowerapp: str) -> None:
    """Copy app icons into standard hicolor/<size>x<size>/apps directories cleanly.

    Mirrors pkg2appimage's `find -path "*icons*" -path "*${SIZE}*" -name "*${LOWERAPP}*"`
    but walks the AppDir only once (instead of once per size) and matches sizes as
    whole numbers, so a 1024px icon is never copied into `24x24/`. Target directories
    are created only when an icon is actually copied into them.
    """
    candidates: List[Tuple[Path, str]] = []
    # Every file under an icons/ path whose name contains the app name, collected in one walk.
    for p in appdir.rglob(f"*{lowerapp}*"):
        if not p.is_file():
            continue
        rel = p.relative_to(appdir).as_posix()
        if "icons" in rel:
            candidates.append((p, rel))
    if not candidates:
        return

    for sz in _ICON_SIZES:
        dest_dir = appdir / f"usr/share/icons/hicolor/{sz}x{sz}/apps"
        for p, rel in candidates:
            if not _path_has_size(rel, sz):
                continue
            # Already in place.
            if p.parent == dest_dir:
                continue
            target = dest_dir / p.name
            if not target.exists():
                dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, target)


def get_initial_icon(appdir: Path, lowerapp: str) -> None:
    """Copy a top-level <lowerapp>.png (with SVG-to-PNG fallback).

    Later matches deliberately overwrite earlier ones (as in pkg2appimage), so the
    effective preference is 256px > 512px > 128px > 64px > `usr/share/pixmaps`.
    """
    dest = appdir / f"{lowerapp}.png"
    pix = appdir / f"usr/share/pixmaps/{lowerapp}.png"
    if pix.is_file():
        shutil.copy2(pix, dest)

    icons_root = appdir / "usr/share/icons"
    if icons_root.is_dir():
        pngs = sorted(p for p in icons_root.rglob(f"{lowerapp}.png") if p.is_file())
        # Later sizes overwrite earlier copies, so 256 wins when present (see the docstring).
        for sz in (64, 128, 512, 256):
            for p in pngs:
                if _path_has_size(p.relative_to(icons_root).as_posix(), sz):
                    shutil.copy2(p, dest)
                    break

    # No PNG at all: render the first <lowerapp>.svg with ImageMagick, when installed.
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


def main_package_desktop_names(debs: Sequence[Path], package: str) -> AbstractSet[str]:
    """Names of the `.desktop` files the recipe's main package ships (v1.1.10).

    `package` is the first entry of `ingredients: packages:`; its `.deb` is the one
    whose file name starts with `<package>_`. Empty when the package is not among
    `debs` or ships no `.desktop` file (a metapackage such as `emacs`).
    """
    from .hostcheck import deb_member_names  # hostcheck imports appdir helpers lazily too
    package = re.split(r"[\s=(<>]", package.strip(), maxsplit=1)[0]
    if not package:
        return frozenset()
    for deb in debs:
        if deb.name.startswith(f"{package}_"):
            return frozenset(n for n in deb_member_names(deb) if n.endswith(".desktop"))
    return frozenset()


def copy_desktop_files(appdir: Path, lowerapp: str,
                       preferred: AbstractSet[str] = frozenset()) -> None:
    """Copy matching *<lowerapp>.desktop (or <lowerapp>-*.desktop) files to AppDir root.

    The suffix match catches reverse-DNS names (`org.gnome.Brasero.desktop` for
    `brasero`); the prefix fallback catches variants such as `vlc-qt.desktop`.
    Since v1.1.8 a suffix match that is not `<app>.desktop` or `<prefix>.<app>.desktop`
    and whose Exec= program the AppDir lacks is not copied: KDE Connect's
    `kcm_kdeconnect.desktop` (`Exec=systemsettings kcm_kdeconnect`) matched and the
    AppImage quit with "systemsettings: not found"; `_desktop_rank` then picks the app's
    own file from `usr/share/applications`.

    `preferred` (v1.1.10) holds the names of the files the recipe's main package ships
    (`main_package_desktop_names`). When some matches are among them, only those are
    copied, so a dependency's file never wins over the app's own.
    """
    apps_dir = appdir / "usr/share/applications"
    if not apps_dir.is_dir():
        return
    suffix = f"{lowerapp}.desktop".lower()
    prefix = f"{lowerapp}-".lower()
    matches = [p for p in sorted(apps_dir.rglob("*.desktop"))
               if p.is_file() and p.name.lower().endswith(suffix)
               and not _accidental_suffix_match(p, suffix, appdir)]
    if not matches:
        matches = [p for p in sorted(apps_dir.rglob("*.desktop"))
                   if p.is_file() and p.name.lower().startswith(prefix)]
    own = [p for p in matches if p.name in preferred]
    # v1.1.15: only the best one. Calibre ships no calibre.desktop, so its four
    # calibre-*.desktop files all landed in the AppDir root; pydeb2ai fixed the first by
    # name (calibre-ebook-edit) while appimagetool took another (the e-book viewer, whose
    # icon is missing) and failed. An AppDir has one root .desktop file.
    candidates = own or matches
    if candidates:
        best = min(candidates, key=lambda p: _desktop_rank(p, lowerapp, appdir, preferred))
        shutil.copy2(best, appdir / best.name)


def _accidental_suffix_match(path: Path, suffix: str, appdir: Path) -> bool:
    """True for a `<something>_<app>.desktop`-style match that starts no bundled program (v1.1.8)."""
    name = path.name.lower()
    if name == suffix or name.endswith("." + suffix):
        return False
    return _desktop_exec_elsewhere(path, appdir)


def _qt6_triplet(appdir: Path) -> Optional[str]:
    """The multiarch triplet whose `libQt6Core.so.6` is bundled, or None without one."""
    for core in sorted(appdir.glob("usr/lib/*/libQt6Core.so.6*")):
        if core.is_file():
            return core.parent.name
    return None


def qt6_conf_text(appdir: Path, conf_dir: Path, triplet: str) -> str:
    """The `qt.conf` for a bundled Qt6 (Debian/Ubuntu layout), written in `conf_dir`.

    Qt6 reads `qt.conf` from its executable's directory (`applicationDirPath()`); without
    one it uses the install paths compiled into libQt6Core, which all point into the
    host's /usr. `Prefix` is AppDir/usr, relative to `conf_dir`; every other key is
    relative to it. A key points into the AppDir only when the bundle has that
    directory, and otherwise keeps Qt's compiled-in host path, so nothing the app found
    on the host before is lost:

    * `Plugins` and `QmlImports` always keep the host's directories: the bundled ones
      come first through `QT_PLUGIN_PATH` and `QML_IMPORT_PATH` (`qt6_env_defaults`),
      and the host's stay a fallback for plugins the bundle lacks (input methods such
      as fcitx5). Qt 6 prefers a plugin built for its exact version whatever the
      order, and ignores platform plugins built for another minor version.
    * `Translations` points into the bundle only when it has Qt's own catalogues
      (`qtbase_*.qm`): QtWebEngine ships only its locale files in that directory, and
      the host's translations would otherwise be lost.
    * `LibraryExecutables` and `Data` find a bundled `QtWebEngineProcess` and its
      resources, which recipes had to point at with environment variables.
    """
    usr = appdir / "usr"
    prefix = os.path.relpath(usr, conf_dir)
    host_lib = f"/usr/lib/{triplet}"
    lib = f"lib/{triplet}"
    entries: List[Tuple[str, str]] = [("Prefix", prefix)]

    def _pick(key: str, rel: str, host: str, bundled: bool) -> None:
        """Add `key` pointing into the bundle when `bundled`, else at the host path."""
        entries.append((key, rel if bundled else host))

    _pick("Libraries", lib, host_lib, (usr / lib).is_dir())
    _pick("ArchData", f"{lib}/qt6", f"{host_lib}/qt6", (usr / lib / "qt6").is_dir())
    _pick("LibraryExecutables", "lib/qt6/libexec", "/usr/lib/qt6/libexec", (usr / "lib/qt6/libexec").is_dir())
    _pick("Binaries", "lib/qt6/bin", "/usr/lib/qt6/bin", (usr / "lib/qt6/bin").is_dir())
    entries.append(("Plugins", f"{host_lib}/qt6/plugins"))
    entries.append(("QmlImports", f"{host_lib}/qt6/qml"))
    _pick("Data", "share/qt6", "/usr/share/qt6", (usr / "share/qt6/resources").is_dir())
    translations = usr / "share/qt6/translations"
    _pick("Translations", "share/qt6/translations", "/usr/share/qt6/translations",
          translations.is_dir() and any(translations.glob("qtbase_*.qm")))
    # v1.1.10 (KTouch): a Qt5 app whose libraries pull in Qt6 bundles both trees, and its
    # Qt5 reads this same qt.conf. Qt5 takes its QML dir from `Qml2Imports`, else from
    # ArchData/qml, which is the qt6 tree here, so KTouch found no Qt5 QML module
    # ("QtObject is not a type"). Qt6 reads `Qml2Imports` only when `QmlImports` is
    # missing, so the key changes nothing for Qt6 programs.
    if any((usr / lib / "qt5/qml").glob("*/qmldir")) or any((usr / lib / "qt5/qml").glob("*/*/qmldir")):
        entries.append(("Qml2Imports", f"{lib}/qt5/qml"))
    lines = ["# Written by pydeb2ai: Qt6 install paths inside the AppImage (see manual.md, qt.conf)", "[Paths]"]
    lines += [f"{k} = {v}" for k, v in entries]
    return "\n".join(lines) + "\n"


def _qt6_programs(appdir: Path) -> List[Path]:
    """Dynamically linked programs (ELF with PT_INTERP) in the AppDir that link a Qt6 library."""
    from .report import iter_elf_files  # report imports nothing from appdir; local keeps load order light
    out: List[Path] = []
    for path, info in iter_elf_files(appdir):
        if info.has_interp and any(n.startswith("libQt6") and n.endswith(".so.6") for n in info.needed):
            out.append(path)
    return out


def qt6_conf_dirs(appdir: Path) -> List[Path]:
    """Directories that get a Qt6 `qt.conf`: usr/bin, every directory holding a Qt6
    program, and the directory of every bundled loader.

    Under bundle_libc the running executable is the bundled ld-linux, so Qt reads
    `qt.conf` from the directory the kernel resolved it to (/proc/self/exe follows
    symlinks: lib64/ld-linux-x86-64.so.2 -> usr/lib/<triplet>/). With `loader_in_bin`
    or in a native AppDir that directory is usr/bin.
    """
    dirs: List[Path] = [appdir / "usr/bin"]
    # v1.0.61: and every directory holding a Qt6 program. A native AppDir starts each
    # program directly, so Qt reads qt.conf from that program's own directory: Sigil
    # runs usr/lib/<triplet>/sigil/sigil, and QtWebEngineProcess in usr/lib/qt6/libexec
    # otherwise looked for its resources in the host's /usr/share/qt6.
    for exe in _qt6_programs(appdir):
        if exe.parent not in dirs:
            dirs.append(exe.parent)
    for p in sorted(appdir.rglob("ld-linux*.so.[0-9]")):
        if len(p.relative_to(appdir).parts) > 4 or not (p.is_file() or p.is_symlink()):
            continue
        try:
            real = p.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        # A symlink that leaves the AppDir (to the host's loader) is not ours.
        try:
            real.relative_to(appdir.resolve())
        except ValueError:
            continue
        if real.parent not in dirs:
            dirs.append(real.parent)
    return dirs


def configure_qt_conf(appdir: Path) -> None:
    """Write `qt.conf` so the bundled Qt finds its own install tree.

    Qt bakes its install paths into the library; `qt.conf` in the executable's
    directory redirects them. Qt4/Qt5: one `Prefix` line in usr/bin/qt.conf, pointing
    at the bundled `usr/lib/<triplet>/qt5` tree (unchanged since v1.0.0). Qt6 (v1.0.59,
    idea from sharun's lib4bin): the full set of paths (see `qt6_conf_text`) in usr/bin
    and next to every bundled loader, because under bundle_libc Qt sees the loader as
    its executable, and (v1.0.61) next to every Qt6 program, which a native AppDir
    starts directly. A bundled Qt6 wins over a Qt5 tree for usr/bin/qt.conf.
    """
    triplet = _qt6_triplet(appdir)
    if triplet is not None:
        dirs = qt6_conf_dirs(appdir)
        for conf_dir in dirs:
            conf_dir.mkdir(parents=True, exist_ok=True)
            (conf_dir / "qt.conf").write_text(qt6_conf_text(appdir, conf_dir, triplet), encoding="utf-8")
        log.info("Bundled Qt6: wrote qt.conf in %s",
                 ", ".join(d.relative_to(appdir).as_posix() for d in dirs))
        return
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return
    matches = sorted(
        p for p in usr_lib.rglob("*") if p.is_dir() and p.name in ("qt4", "qt5")
    )
    if not matches:
        return
    # The install tree is the one with plugins or QML (v1.1.22, lomiri-tfamanager-app):
    # Debian's qtchooser layout also has usr/lib/qt5/bin (qmlscene), which sorts first,
    # and as Prefix it hid every bundled QML module ("module Lomiri.Components is not
    # installed").
    trees = [m for m in matches if (m / "plugins").is_dir() or (m / "qml").is_dir()]
    qt_tree = (trees or matches)[0]
    # qt.conf lives in usr/bin, so the prefix is relative to it: usr/lib/x86_64-linux-gnu/qt5 ->
    # ../lib/x86_64-linux-gnu/qt5. v1.1.14 (Lomiri Audio Recorder): and next to every
    # bundled loader, because under bundle_libc Qt5, too, sees the loader as its
    # executable. With only usr/bin/qt.conf it used the host's QML dir and found no
    # bundled QML module ("module \"QtSystemInfo\" is not installed").
    # v1.1.15 (OpenShot): Debian's Qt5 keeps its data dir in usr/share/qt5, outside the
    # prefix, and QtWebEngine 5 reads its resources (qtwebengine_resources.pak) from
    # <Data>/resources. Without a `Data` key it looked under the loader's directory and the
    # web view crashed with "Failed to load .../qtwebengine_resources.pak". Translations
    # point into the bundle only when it has Qt's own catalogues, as for Qt6.
    share_qt = appdir / "usr/share" / qt_tree.name
    extra = ""
    if (share_qt / "resources").is_dir():
        extra += f"Data = {os.path.relpath(share_qt.resolve(), qt_tree.resolve())}\n"
    if any((share_qt / "translations").glob("qtbase_*.qm")):
        extra += f"Translations = {os.path.relpath((share_qt / 'translations').resolve(), qt_tree.resolve())}\n"
    for conf_dir in qt6_conf_dirs(appdir):
        qtpath = os.path.relpath(qt_tree.resolve(), conf_dir.resolve())
        conf_dir.mkdir(parents=True, exist_ok=True)
        (conf_dir / "qt.conf").write_text(f"[Paths]\nPrefix = {qtpath}\n{extra}", encoding="utf-8")


def qt6_env_defaults(appdir: Path) -> Dict[str, str]:
    """AppRun environment for a bundled Qt6; {} when none is bundled (v1.0.59).

    The bundled plugin and QML directories come first through `QT_PLUGIN_PATH` and
    `QML_IMPORT_PATH`; the host's stay a fallback through qt.conf (see
    `qt6_conf_text`). QtWebEngine's locales live in the translations directory, which
    qt.conf may leave on the host, so `QTWEBENGINE_LOCALES_PATH` points at them. A
    recipe's `env:` value wins (cli.py merges it on top), so recipes that set these
    by hand build exactly as before.
    """
    triplet = _qt6_triplet(appdir)
    if triplet is None:
        return {}
    env: Dict[str, str] = {}
    base = f"usr/lib/{triplet}/qt6"
    if (appdir / base / "plugins").is_dir():
        env["QT_PLUGIN_PATH"] = f"$HERE/{base}/plugins"
        # v1.1.7 (k4dirstat): a Qt5 app whose libraries pull in Qt6 bundles both trees;
        # with only the qt6 dir its Qt5 found no xcb platform plugin. Each Qt skips the
        # other major version's plugins, so both dirs can be listed.
        qt5_plugins = f"usr/lib/{triplet}/qt5/plugins"
        if (appdir / qt5_plugins / "platforms").is_dir():
            env["QT_PLUGIN_PATH"] += f":$HERE/{qt5_plugins}"
    if (appdir / base / "qml").is_dir():
        env["QML_IMPORT_PATH"] = f"$HERE/{base}/qml"
    if (appdir / "usr/share/qt6/translations/qtwebengine_locales").is_dir():
        env["QTWEBENGINE_LOCALES_PATH"] = "$HERE/usr/share/qt6/translations/qtwebengine_locales"
    return env


# Libraries that read their plugin or data directory from an environment variable and
# otherwise from a path compiled in as /usr/..., which is the host's under an AppImage
# (v1.0.59, from sharun's table of variables). (variable, AppDir globs; the first
# existing match wins, `kind` "dir" or "file"). The variable is set only when the
# bundle has the directory; a recipe's `env:` value wins.
PATH_ENV_DEFAULTS: Tuple[Tuple[str, Tuple[str, ...], str], ...] = (
    # GEGL operations and babl conversions (GIMP: "GEGL operation missing: gegl:alien-map").
    ("GEGL_PATH", ("usr/lib/*/gegl-0.*",), "dir"),
    ("BABL_PATH", ("usr/lib/*/babl-0.*",), "dir"),
    # Tcl/Tk script libraries (init.tcl, tk.tcl): Debian keeps them in usr/share/tcltk.
    ("TCL_LIBRARY", ("usr/share/tcltk/tcl[0-9]*", "usr/lib/tcl[0-9]*"), "dir"),
    ("TK_LIBRARY", ("usr/share/tcltk/tk[0-9]*", "usr/lib/tk[0-9]*"), "dir"),
    # libdecor's window-decoration plugins (SDL, GLFW and GTK4-less Wayland apps).
    ("LIBDECOR_PLUGIN_DIR", ("usr/lib/*/libdecor/plugins-1",), "dir"),
    # Imlib2 image loaders and filters (feh, sxiv, ...).
    ("IMLIB2_LOADER_PATH", ("usr/lib/*/imlib2/loaders",), "dir"),
    ("IMLIB2_FILTER_PATH", ("usr/lib/*/imlib2/filters",), "dir"),
    # libfolks contact backends (GNOME Contacts, Empathy-era apps).
    ("FOLKS_BACKEND_PATH", ("usr/lib/*/folks/*/backends",), "dir"),
    # libmagic's compiled database: it must match the bundled libmagic's format version.
    ("MAGIC", ("usr/lib/file/magic.mgc", "usr/share/file/magic.mgc", "usr/share/misc/magic.mgc"), "file"),
    # Debian's pandoc reads its templates and data files (pandoc-data) from the compiled-in
    # /usr/share/pandoc; Cabal's Paths module lets `pandoc_datadir` move it (v1.0.61:
    # GhostWriter's pandoc preview failed "Could not find data file .../abbreviations").
    ("pandoc_datadir", ("usr/share/pandoc",), "dir"),
    # libgweather's location database (gweather-locations): compiled in as
    # /usr/lib/<triplet>/gweather-locations/Locations.bin. v1.1.13: GNOME Maps aborted
    # ("Failed to open database ... Locations.bin", "assertion failed: (db)") on a host
    # without the package once it looked up a place.
    ("LIBGWEATHER_LOCATIONS_PATH", ("usr/lib/*/gweather-locations/Locations.bin",
                                    "usr/lib/*/libgweather-4/Locations.bin",
                                    "usr/share/libgweather*/Locations.bin"), "file"),
    # Tesseract's language data (v1.1.16): compiled in as /usr/share/tesseract-ocr/5/tessdata;
    # Paperwork stopped with "TesseractError: unable to get languages".
    ("TESSDATA_PREFIX", ("usr/share/tesseract-ocr/*/tessdata", "usr/share/tessdata"), "dir"),
    # Tcl 8.6 modules (`.tm`, msgcat): Debian's tm.tcl names /usr/share/tcltk/tcl8.6/tcl8,
    # which TCL_LIBRARY does not move (v1.1.16: SAOImage DS9, "can't find package msgcat").
    ("TCL8_6_TM_PATH", ("usr/share/tcltk/tcl8.6/tcl8",), "dir"),
)


def path_env_defaults(appdir: Path) -> Dict[str, str]:
    """AppRun environment for the bundled directories in `PATH_ENV_DEFAULTS`; {} when none."""
    env: Dict[str, str] = {}
    for var, globs, kind in PATH_ENV_DEFAULTS:
        # MAGIC only for a bundled libmagic: the host's own library reads its own database.
        if var == "MAGIC" and not any(appdir.glob("usr/lib/*/libmagic.so.1*")):
            continue
        for pattern in globs:
            if kind == "dir":
                hits = [p for p in sorted(appdir.glob(pattern)) if p.is_dir() and any(p.iterdir())]
            else:
                hits = [p for p in sorted(appdir.glob(pattern)) if p.is_file()]
            if hits:
                env[var] = f"$HERE/{hits[0].relative_to(appdir).as_posix()}"
                break
    return env


def flatten_aux_lib_dirs(appdir: Path) -> None:
    """Flatten the pulseaudio private lib dir while keeping gstreamer-1.0 plugins isolated.

    `libpulse.so.0` links against `libpulsecommon-*.so` from a private RUNPATH dir;
    moving it beside libpulse makes it resolvable without relying on RUNPATH.
    gstreamer plugin dirs must stay separate or the plugin scanner loads them as libs.
    """
    lib_multi = appdir / "usr/lib/x86_64-linux-gnu"
    for sub in ("pulseaudio",):
        sub_dir = lib_multi / sub
        if sub_dir.is_dir():
            for item in sub_dir.iterdir():
                target = lib_multi / item.name
                # A file of the same name already in the parent is replaced by the private one.
                if target.exists():
                    if target.is_dir() and not target.is_symlink():
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                shutil.move(str(item), str(target))
            shutil.rmtree(sub_dir)


def run_recipe_script(script_lines: Sequence[str], cwd: Path, label: str = "script") -> None:
    """Execute recipe script lines together via bash -ex, logging output.

    All lines run in ONE bash process so `cd`, variables and functions persist
    between lines (pkg2appimage semantics). `-e` aborts on the first failure and
    `-x` traces each command into the debug log; the last 20 lines are repeated
    at ERROR level on failure so the cause is visible without opening the log.
    """
    if not script_lines:
        return
    content = "\n".join(script_lines) + "\n"
    log.info("Running recipe %s (%d block(s))...", label, len(script_lines))
    # Write all blocks to one temporary script so they share one shell; it is removed in the
    # finally block.
    with tempfile.NamedTemporaryFile("w", suffix=".sh", prefix="pydeb2ai_", delete=False, encoding="utf-8") as tf:
        tf.write(content)
        tmp_path = Path(tf.name)
    try:
        res = subprocess.run(
            ["bash", "-ex", str(tmp_path)],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            # Merge stderr into stdout so the log keeps commands and their errors in order.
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
# Boolean keys of the Desktop Entry spec with a value in the wrong case ("True").
_DESKTOP_BOOL_RE = re.compile(
    r"^(NoDisplay|Hidden|DBusActivatable|Terminal|StartupNotify|PrefersNonDefaultGPU|SingleMainWindow)"
    r"=[ \t]*(true|false)[ \t]*$", re.IGNORECASE)


# Desktop names registered in the freedesktop menu spec (OnlyShowIn=/NotShowIn=).
_REGISTERED_DESKTOPS = frozenset({
    "GNOME", "GNOME-Classic", "GNOME-Flashback", "KDE", "LXDE", "LXQt", "MATE", "Razor", "ROX",
    "TDE", "Unity", "XFCE", "EDE", "Cinnamon", "Pantheon", "Budgie", "Enlightenment", "DDE",
    "Endless", "Old",
})


# A reverse-DNS app ID as desktop-file-validate wants it for DBusActivatable (v1.1.22).
_APP_ID_NAME_RE = re.compile(r"^[A-Za-z_][\w-]*(\.[A-Za-z_][\w-]*)+$")


def _is_wrap_backup(path: Path) -> bool:
    """True for `<name>.bin` that is the moved ELF of a wrapped `<name>` (a shim beside it).

    A program whose real name ends in `.bin` (v1.1.22, kodi's `usr/lib/*/kodi/kodi.bin`)
    is not a backup: skipping it left it on the host's loader ("libbluray.so.3: cannot
    open shared object file").
    """
    if not path.name.endswith(".bin"):
        return False
    shim = path.with_name(path.name[:-len(".bin")])
    return shim.is_file() and not _is_elf(shim)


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
         their required trailing `;`, and a trailing `;` in `Implements=`, which
         desktop-file-validate rejects.
      6. Boolean values in the wrong case (`StartupNotify=True`, v1.1.14).
      7. `OnlyShowIn=`/`NotShowIn=` values that are not registered desktop names and
         lack the `X-` prefix (v1.1.15, lomiri-gallery-app: `OnlyShowIn=Lomiri;`), and an
         empty `Icon=` (v1.1.15, vimb), which `fix_desktop_icon_entry` then fills in.
      8. `Type=` in the wrong case and `DBusActivatable=` on a file whose name is not a
         reverse-DNS app ID (v1.1.22: gearhead2-sdl, mystiq).
    """
    raw = desktop_path.read_text(encoding="utf-8", errors="replace")
    lines = [line.rstrip("\r") for line in raw.splitlines()]
    out: List[str] = []
    group = ""
    for line in lines:
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            group = st[1:-1]
        # v1.1.23 (aladin: `Terminal=` in [Desktop Action Console]): an action group takes
        # only Name, Icon, Exec and X- keys; desktop-file-validate rejects the rest.
        if group.startswith("Desktop Action ") and "=" in line and not st.startswith("#"):
            key = line.split("=", 1)[0].strip().split("[", 1)[0]
            if key not in ("Name", "Icon", "Exec") and not key.startswith("X-"):
                log.info("Desktop file %s: dropped %s from [%s] (not allowed in an action group)",
                         desktop_path.name, key, group)
                continue
        if line.startswith("Exec="):
            line = "Exec=" + _repair_exec_value(line[5:], desktop_path.name)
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
        # v1.1.23 (Lomiri Radio): a relative path (`Icon=assets/logo.png`) fails validation;
        # the bundled file it names becomes an absolute path, which fix_desktop_icon_entry copies.
        if line.startswith("Icon=") and "/" in line[5:] and not line[5:].startswith("/"):
            line = "Icon=" + _resolve_relative_icon(desktop_path, line[5:].strip())
        # Strip file extension from relative Icon= names (keep absolute paths untouched)
        if line.startswith("Icon=") and not line[5:].startswith("/"):
            stripped_icon = _strip_icon_extension(line)
            if stripped_icon != line:
                log.debug("Stripping icon extension from desktop entry: %s", line)
                line = stripped_icon
        # Boolean keys take only "true"/"false" (v1.1.14, spim: "StartupNotify=True").
        bm = _DESKTOP_BOOL_RE.match(line)
        if bm and bm.group(2) != bm.group(2).lower():
            line = f"{bm.group(1)}={bm.group(2).lower()}"
        # Unregistered desktop names (v1.1.15): dropped; the key goes when none is left.
        sm = re.match(r"^(OnlyShowIn|NotShowIn)=(.*)$", line)
        if sm:
            names = [n for n in sm.group(2).split(";") if n.strip()]
            kept = [n for n in names if n in _REGISTERED_DESKTOPS or n.startswith("X-")]
            if kept != names:
                log.info("Desktop file %s: dropped unregistered %s value(s) %s",
                         desktop_path.name, sm.group(1), ", ".join(n for n in names if n not in kept))
                if not kept:
                    continue
                line = f"{sm.group(1)}={';'.join(kept)};"
        if line.strip() == "Icon=":
            continue
        if line.startswith("Categories=") and group == "Desktop Entry":
            line = _fix_categories_line(line, desktop_path.name)
        # Type= is case-sensitive (v1.1.22, gearhead2-sdl: "Type=application").
        tm = re.match(r"^Type=(application|link|directory)\s*$", line, re.IGNORECASE)
        if tm and tm.group(1) != tm.group(1).capitalize():
            line = f"Type={tm.group(1).capitalize()}"
        # DBusActivatable needs a reverse-DNS file name (v1.1.22, mystiq.desktop); without
        # one the key is invalid, and an AppImage is never D-Bus activated anyway.
        if (re.match(r"^DBusActivatable\s*=", line)
                and not _APP_ID_NAME_RE.match(desktop_path.name[:-len(".desktop")]
                                              if desktop_path.name.endswith(".desktop")
                                              else desktop_path.name)):
            log.info("Desktop file %s: dropped DBusActivatable (the file name is not a "
                     "reverse-DNS app ID)", desktop_path.name)
            continue
        # desktop-file-validate rejects a trailing ';' in Implements= (an empty interface name)
        if line.startswith("Implements=") and line.endswith(";"):
            line = line.rstrip(";")
        # Ensure list-type keys end with a trailing semicolon
        for key in DESKTOP_LIST_KEYS:
            if line.startswith(f"{key}=") and line != f"{key}=" and not line.endswith(";"):
                line += ";"
                break
        out.append(line)
    out = _add_missing_desktop_keys(out, desktop_path.name)
    desktop_path.write_text("\n".join(out) + "\n", encoding="utf-8")


# Words before the app in a `pkexec env VAR=$VAR ... app` Exec (v1.1.23, ksystemlog):
# `$` outside quotes fails validation, and an AppImage cannot run itself through pkexec.
_EXEC_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_EXEC_SINGLE_QUOTED_RE = re.compile(r"'([^'\"\\$`]*)'")


def _repair_exec_value(value: str, name: str) -> str:
    """Fix two Exec= forms desktop-file-validate rejects (v1.1.23).

    * single-quoted words (cycle: `Exec='/usr/bin/cycle'`): the spec quotes with `"`;
    * a leading `pkexec` and `env VAR=...` words (ksystemlog): the app runs as the user,
      as it does when started from its own folder, with a log line saying so.
    """
    fixed = _EXEC_SINGLE_QUOTED_RE.sub(lambda m: f'"{m.group(1)}"' if " " in m.group(1) else m.group(1), value)
    words = fixed.split()
    if words and words[0] in ("pkexec", "/usr/bin/pkexec"):
        rest = words[1:]
        if rest and rest[0] in ("env", "/usr/bin/env"):
            rest = rest[1:]
            while rest and _EXEC_ENV_ASSIGN_RE.match(rest[0]):
                rest = rest[1:]
        if rest:
            log.warning("Desktop file %s: Exec ran the app through pkexec; the AppImage runs it "
                        "as the user (%s)", name, " ".join(rest))
            fixed = " ".join(rest)
    if fixed != value:
        log.info("Desktop file %s: Exec=%s rewritten to Exec=%s", name, value, fixed)
    return fixed


_LOCALIZABLE_DESKTOP_KEYS = ("Name", "GenericName", "Comment", "Keywords")


def _add_missing_desktop_keys(lines: List[str], name: str) -> List[str]:
    """Add keys a [Desktop Entry] needs (v1.1.23): `Type=Application` when Type= is
    missing (tetraproc), and a base key for a key that is only localized (glob2:
    `GenericName[en_US]=` with no `GenericName=`), copied from the first localized one."""
    start = next((i for i, ln in enumerate(lines) if ln.strip() == "[Desktop Entry]"), -1)
    if start < 0:
        return lines
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].strip().startswith("[") and lines[i].strip().endswith("]")), len(lines))
    keys = {}
    for ln in lines[start + 1:end]:
        if "=" in ln and not ln.lstrip().startswith("#"):
            k, v = ln.split("=", 1)
            keys.setdefault(k.strip(), v)
    add: List[str] = []
    if "Type" not in keys:
        add.append("Type=Application")
        log.info("Desktop file %s has no Type=: added Type=Application", name)
    for base in _LOCALIZABLE_DESKTOP_KEYS:
        if base in keys:
            continue
        loc = next((k for k in keys if k.startswith(base + "[")), None)
        if loc:
            add.append(f"{base}={keys[loc]}")
            log.info("Desktop file %s: %s has no base key: added %s from it", name, loc, base)
    if not add:
        return lines
    return lines[:start + 1] + add + lines[start + 1:]


def add_missing_categories(desktop_path: Path) -> bool:
    """Give a `Type=Application` entry without `Categories=` the key `Categories=Utility;`.

    appimagetool refuses such a file (".desktop file is missing a Categories= key"); Wine's
    only .desktop file, its "Windows Program Loader", has none (v1.1.4). Returns True when
    the key was added.
    """
    lines = desktop_path.read_text(encoding="utf-8", errors="replace").splitlines()
    group = ""
    insert_at = -1
    for i, line in enumerate(lines):
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            group = st
            continue
        if group == "[Desktop Entry]":
            insert_at = i + 1
            if st.startswith("Categories=") and st != "Categories=":
                return False
    if insert_at < 0:
        return False
    lines = [ln for ln in lines if ln.strip() != "Categories="]
    insert_at = min(insert_at, len(lines))
    lines.insert(insert_at, "Categories=Utility;")
    desktop_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log.warning("%s has no Categories= key (appimagetool requires one): added Categories=Utility;",
                desktop_path.name)
    return True


# `Exec=sh -c "prog args >/dev/null 2>&1"` (Wesnoth 1.18): the redirections that may
# end the quoted command, and the characters that make it more than one plain command.
_EXEC_SH_NAMES = frozenset({"sh", "bash", "dash"})
_EXEC_REDIRECT_RE = re.compile(r"\s*(?:&>\s*/dev/null|[12]?>\s*/dev/null|[12]>&[12])\s*$")
_EXEC_SHELL_CHARS = set(";|&$`<>()*?[]{}\\'\"~")


def _exec_first_word(value: str) -> Tuple[str, str]:
    """Split an Exec= value into its program and the rest, honouring a quoted program
    (`"/usr/bin/gsmartcontrol-root"`, with the spec's `\\"` escapes)."""
    value = value.strip()
    if value.startswith('"'):
        i, word = 1, []
        while i < len(value):
            ch = value[i]
            if ch == "\\" and i + 1 < len(value):
                word.append(value[i + 1])
                i += 2
                continue
            if ch == '"':
                return "".join(word), value[i + 1:].lstrip()
            word.append(ch)
            i += 1
        return value, ""  # unbalanced quote: leave it to desktop-file-validate
    parts = value.split(" ", 1)
    return parts[0], (parts[1].lstrip() if len(parts) > 1 else "")


def _unwrap_sh_c(prog: str, rest: str) -> Optional[str]:
    """`sh -c "cmd args >/dev/null 2>&1"` -> `cmd args` when the quoted command is one
    plain command; None otherwise. AppRun splits Exec= at spaces without the quoting, so
    sh got `"wesnoth-1.18` as its command and Wesnoth 1.18 never started (v1.1.3)."""
    if os.path.basename(prog) not in _EXEC_SH_NAMES or not rest.startswith("-c "):
        return None
    quoted = rest[3:].lstrip()
    if quoted.startswith("'") and quoted.endswith("'") and quoted.count("'") == 2:
        # `sh -c 'NAME=/usr/... prog'` (Netgen, v1.1.17): single quotes, no escapes inside.
        inner, tail = quoted[1:-1], ""
    else:
        inner, tail = _exec_first_word(rest[3:])
        if tail or not quoted.startswith('"'):
            return None
    cmd = inner
    while True:
        stripped = _EXEC_REDIRECT_RE.sub("", cmd)
        if stripped == cmd:
            break
        cmd = stripped
    cmd = cmd.strip()
    # Leading `NAME=value` assignments (Netgen's `LD_LIBRARY_PATH=/usr/lib/<triplet>/netgen
    # NETGENDIR=/usr/share/netgen /usr/bin/netgen`, v1.1.17). Values naming /usr would point
    # AppRun's app at the host, so those are dropped (the AppImage's own library path and
    # relocation cover them); the rest become an `env` prefix, which AppRun applies itself.
    words = cmd.split()
    assigns = []
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        word = words.pop(0)
        if not word.split("=", 1)[1].startswith("/usr"):
            assigns.append(word)
    cmd = " ".join(words)
    if not cmd or any(ch in _EXEC_SHELL_CHARS for ch in cmd):
        return None
    if assigns:
        words[0] = os.path.basename(words[0])
        return "env " + " ".join(assigns) + " " + " ".join(words)
    return cmd


def clean_exec_value(value: str) -> str:
    """The Exec= value AppRun can start: the program as a bare name (`/usr/bin/foo` ->
    `foo`, also when quoted: GSmartControl's `"/usr/bin/gsmartcontrol-root"` became
    `gsmartcontrol-root"` before v1.1.3), and a `sh -c "..."` wrapper replaced by the one
    command it runs."""
    prog, rest = _exec_first_word(value)
    unwrapped = _unwrap_sh_c(prog, rest)
    if unwrapped is not None:
        prog, rest = _exec_first_word(unwrapped)
    if " " in prog or '"' in prog:
        # A quoted program with a space in its name, or an unbalanced quote: keep as is.
        return value.strip()
    cmd = os.path.basename(prog)
    return f"{cmd} {rest}".rstrip() if rest else cmd


def _link_exec_program(appdir: Path, value: str) -> None:
    """Link an Exec= program outside the bin dirs into usr/bin (v1.1.18).

    Fracatux's `Exec=/usr/share/fracatux/run_fracatux` became `Exec=run_fracatux`, which
    AppRun looks up in usr/bin and the other bin dirs only ("Could not locate
    executable"). A usr/bin link to the bundled program (when the name is free) fixes it.
    """
    prog, _rest = _exec_first_word(value)
    prog = prog.strip('"')
    if not prog.startswith("/usr/") or os.path.dirname(prog) in ("/usr/bin", "/usr/sbin", "/usr/games"):
        return
    target = appdir / prog.lstrip("/")
    if not target.is_file() or not os.access(target, os.X_OK):
        return
    link = appdir / "usr/bin" / target.name
    if link.exists() or link.is_symlink():
        return
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(os.path.relpath(target, link.parent))
    log.info("Desktop Exec=%s is outside the bin dirs: linked usr/bin/%s to it", prog, target.name)


def _desktop_no_display(path: Path) -> bool:
    """True when the .desktop file hides itself from menus (`NoDisplay=true`/`Hidden=true`)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return any(line.strip().lower() in ("nodisplay=true", "hidden=true") for line in text.splitlines())


def _desktop_exec_elsewhere(path: Path, appdir: Optional[Path]) -> bool:
    """True when the file's Exec= program is not in the AppDir (v1.1.8).

    KDE Connect ships `kcm_kdeconnect.desktop`, a System Settings page whose
    `Exec=systemsettings kcm_kdeconnect` starts a program the AppDir does not have; it won
    over `org.kde.kdeconnect.app.desktop` by being shorter, and the AppImage quit with
    "systemsettings: not found". `env VAR=value` prefixes are skipped. A file without
    Exec= (KIO's web shortcuts such as `kf6/searchproviders/amg.desktop`) counts as
    elsewhere too: it starts nothing.
    """
    if appdir is None:
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    exec_line = next((line[5:].strip() for line in text.splitlines() if line.startswith("Exec=")), "")
    words = exec_line.split()
    if words and os.path.basename(words[0]) == "env":
        words = words[1:]
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
            words = words[1:]
    if not words:
        return True
    prog = words[0].strip('"')
    if "/" in prog:
        return not (appdir / prog.lstrip("/")).exists()
    return not any((appdir / d / prog).exists()
                   for d in ("usr/bin", "usr/sbin", "usr/games", "bin", "sbin", "usr/libexec", ""))


def _desktop_rank(path: Path, lowerapp: str, appdir: Optional[Path] = None,
                  preferred: AbstractSet[str] = frozenset()) -> Tuple[int, int, int, int, int, int, str]:
    """Sort key choosing the app's main .desktop file among several (v1.1.4).

    Up to v1.1.3 the first file in alphabetical order won: Emacs' `emacs-gtk` package
    set got `emacs-mail.desktop` (the mail composer, `Exec=emacs -f message-mailto`)
    instead of `emacs.desktop`. Preferred, in order: a file named after the app
    (`<app>.desktop`, `org.example.<app>.desktop`), then after the app name without
    its last `-part` (`emacs` for `emacs-gtk`, `display` stays below), files shown in
    menus over `NoDisplay=true` ones, shorter names, then alphabetical order. With
    `appdir` (v1.1.8), a file outside `usr/share/applications` comes after the others of
    the same name rank (KDE Connect's bundle has hundreds of KIO web shortcuts such as
    `amg.desktop`), and so does a file whose Exec= program the AppDir lacks.

    Since v1.1.10 a file the recipe's main package ships (`preferred`) comes before
    every other: Extension Manager (`gnome-shell-extension-manager`) ships
    `com.mattjakeman.ExtensionManager.desktop`, which matches no name rule, and its
    dependency gnome-control-center's shorter `org.gnome.Settings.desktop` won, so the
    AppImage started GNOME Settings.
    """
    stem = path.name[:-len(".desktop")].lower()
    app = (lowerapp or "").lower()
    bases = []
    if app:
        bases.append(app)
        while "-" in app:
            app = app.rsplit("-", 1)[0]
            if app:
                bases.append(app)
    name_rank = len(bases) + 1
    # The last dotted part may carry a version number (v1.1.19): KMail's launcher is
    # `org.kde.kmail2.desktop`, and the shorter `org.kde.ktnef.desktop` from the same
    # package won, so the AppImage started KTNEF.
    last = stem.rsplit(".", 1)[-1]
    for i, base in enumerate(bases):
        if stem == base or stem.endswith("." + base) or re.fullmatch(re.escape(base) + r"\d+", last):
            name_rank = i
            break
    outside = 0
    if appdir is not None:
        try:
            rel = path.relative_to(appdir).as_posix()
        except ValueError:
            rel = ""
        outside = 0 if rel.startswith("usr/share/applications/") else 1
    return (0 if path.name in preferred else 1, name_rank, outside,
            1 if _desktop_exec_elsewhere(path, appdir) else 0,
            1 if _desktop_no_display(path) else 0, len(path.name), path.name)


def gapplication_exec(appdir: Path, value: str) -> Optional[str]:
    """The direct Exec= value for `gapplication launch <app-id> [args]`, or None (v1.1.13).

    `gapplication launch` asks the session bus to start the app, which works only when
    the app's D-Bus service file is installed on the host (GNOME Maps). The bundled
    service file `usr/share/dbus-1/services/<app-id>.service` names the program, so the
    Exec= starts it directly: by its usr/bin name when one links to it, else by its path
    inside the AppDir. The service's own options (`--gapplication-service`) are dropped
    and the desktop file's arguments (`%U`) kept.
    """
    words = value.split()
    if len(words) < 3 or Path(words[0]).name != "gapplication" or words[1] != "launch":
        return None
    service = appdir / "usr/share/dbus-1/services" / f"{words[2]}.service"
    if not service.is_file():
        return None
    text = service.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^Exec=(\S+)", text, re.MULTILINE)
    if not m or not m.group(1).startswith("/usr/"):
        return None
    target = appdir / m.group(1).lstrip("/")
    if not target.is_file():
        return None
    prog = m.group(1).lstrip("/")
    bindir = appdir / "usr/bin"
    if bindir.is_dir():
        for cand in sorted(bindir.iterdir()):
            try:
                if cand.resolve() == target.resolve():
                    prog = cand.name
                    break
            except OSError:
                continue
    return " ".join([prog] + words[3:])


def _drop_undefined_actions(lines: List[str], name: str) -> List[str]:
    """Drop names from `Actions=` that have no `[Desktop Action <name>]` group (v1.1.19).

    Kylin Burner lists `Video` without its group; desktop-file-validate rejects that
    ("action "Video" is defined, but there is no matching "Desktop Action Video" group")
    and the build stopped. The key goes away when no name is left.
    """
    groups = {ln.strip()[len("[Desktop Action "):-1] for ln in lines
              if ln.strip().startswith("[Desktop Action ") and ln.strip().endswith("]")}
    out: List[str] = []
    in_entry = False
    for ln in lines:
        s = ln.strip()
        if s.startswith("["):
            in_entry = s == "[Desktop Entry]"
        if in_entry and ln.startswith("Actions="):
            names = [a for a in ln[len("Actions="):].split(";") if a.strip()]
            keep = [a for a in names if a.strip() in groups]
            if keep != names:
                log.info("Desktop file %s: dropped action(s) with no [Desktop Action] group: %s",
                         name, ", ".join(a for a in names if a not in keep))
                if not keep:
                    continue
                ln = "Actions=" + ";".join(keep) + ";"
        out.append(ln)
    # v1.1.25 (mcstas-mcgui's second .desktop file): a [Desktop Action X] group that
    # Actions= does not list fails validation too; the group goes.
    listed: Set[str] = set()
    in_entry = False
    for ln in out:
        s = ln.strip()
        if s.startswith("["):
            in_entry = s == "[Desktop Entry]"
        if in_entry and ln.startswith("Actions="):
            listed.update(a.strip() for a in ln[len("Actions="):].split(";") if a.strip())
    kept: List[str] = []
    skipping = False
    for ln in out:
        s = ln.strip()
        if s.startswith("[") and s.endswith("]"):
            action = s[len("[Desktop Action "):-1] if s.startswith("[Desktop Action ") else None
            skipping = action is not None and action not in listed
            if skipping:
                log.info("Desktop file %s: dropped [%s], which Actions= does not list", name, s[1:-1])
        if not skipping:
            kept.append(ln)
    return kept


# Registered main and additional categories of the Desktop Menu Specification (1.1-draft):
# any other Categories= value must start with X- (v1.1.25).
_REGISTERED_CATEGORIES = frozenset("""
AudioVideo Audio Video Development Education Game Graphics Network Office Science Settings
System Utility Building Debugger IDE GUIDesigner Profiling RevisionControl Translation
Calendar ContactManagement Database Dictionary Chart Email Finance FlowChart PDA
ProjectManagement Presentation Spreadsheet WordProcessor 2DGraphics VectorGraphics
RasterGraphics 3DGraphics Scanning OCR Photography Publishing Viewer TextTools
DesktopSettings HardwareSettings Printing PackageManager Dialup InstantMessaging Chat IRCClient
Feed FileTransfer HamRadio News P2P RemoteAccess Telephony TelephonyTools VideoConference
WebBrowser WebDevelopment Midi Mixer Sequencer Tuner TV AudioVideoEditing Player Recorder
DiscBurning ActionGame AdventureGame ArcadeGame BoardGame BlocksGame CardGame KidsGame
LogicGame RolePlaying Shooter Simulation SportsGame StrategyGame Art Construction Music
Languages ArtificialIntelligence Astronomy Biology Chemistry ComputerScience
DataVisualization Economy Electricity Geography Geology Geoscience History Humanities
ImageProcessing Literature Maps Math NumericalAnalysis MedicalSoftware Physics Robotics
Spirituality Sports ParallelComputing Amusement Archiving Compression Electronics Emulator
Engineering FileTools FileManager TerminalEmulator Filesystem Monitor Security Accessibility
Calculator Clock TextEditor Documentation Adult Core KDE GNOME XFCE DDE GTK Qt Motif Java
ConsoleOnly Screensaver TrayIcon Applet Shell
""".split())


def _fix_categories_line(line: str, name: str) -> str:
    """`Categories=` with unregistered values prefixed with X- (v1.1.25, kgames' `Kgames`)."""
    values = [v for v in line[len("Categories="):].split(";") if v.strip()]
    fixed = [v if v in _REGISTERED_CATEGORIES or v.startswith("X-") else "X-" + v for v in values]
    if fixed == values:
        return line
    log.info("Desktop file %s: unregistered Categories value(s) %s prefixed with X-", name,
             ", ".join(v for v in values if v not in _REGISTERED_CATEGORIES and not v.startswith("X-")))
    return "Categories=" + ";".join(fixed) + ";"


def normalize_and_validate_desktop(appdir: Path, lowerapp: str = "",
                                   preferred: AbstractSet[str] = frozenset()) -> Path:
    """Locate, normalize, validate, and rewrite Exec= on the primary .desktop file."""
    # Prefer a .desktop already at the AppDir root (copy_desktop_files or the recipe's script:
    # put it there); otherwise take the best one anywhere in the AppDir (_desktop_rank).
    # The root files keep their alphabetical order: AppRun reads the first one by name too.
    top_desktops = sorted(p for p in appdir.glob("*.desktop") if p.is_file())
    if top_desktops:
        desktop = top_desktops[0]
    else:
        all_desktops = sorted((p for p in appdir.rglob("*.desktop") if p.is_file()),
                              key=lambda p: _desktop_rank(p, lowerapp, appdir, preferred))
        if not all_desktops:
            raise RuntimeError("No .desktop file found in AppDir")
        src_desktop = all_desktops[0]
        desktop = appdir / src_desktop.name
        if src_desktop.resolve() != desktop.resolve():
            shutil.copy2(src_desktop, desktop)
            log.info("Copied fallback .desktop file to AppDir root: %s", desktop.name)

    fix_desktop_file(desktop)
    add_missing_categories(desktop)

    # Reduce `Exec=/usr/bin/foo --arg` to `Exec=foo --arg`: AppRun resolves the bare
    # name inside the AppDir, and appimagetool rejects absolute host paths.
    text = desktop.read_text(encoding="utf-8", errors="replace")
    new_lines: List[str] = []
    direct = None
    for line in text.splitlines():
        if line.startswith("Exec=") and direct is None:
            direct = gapplication_exec(appdir, line[5:])
            if direct is not None:
                log.info("Desktop file %s: Exec=%s -> Exec=%s (gapplication launch asks D-Bus "
                         "to start the app, which only the installed package registers)",
                         desktop.name, line[5:], direct)
                line = f"Exec={direct}"
        if direct and line.strip().lower() == "dbusactivatable=true":
            continue
        if line.startswith("Exec="):
            _link_exec_program(appdir, line[5:])
            cleaned = clean_exec_value(line[5:])
            if cleaned != line[5:]:
                log.debug("Desktop file %s: Exec=%s -> Exec=%s", desktop.name, line[5:], cleaned)
            new_lines.append(f"Exec={cleaned}")
        else:
            new_lines.append(line)
    new_lines = _drop_undefined_actions(new_lines, desktop.name)
    desktop.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    # Validated after the Exec= clean-up (v1.1.17): Netgen's `sh -c 'NAME=/usr/... prog'`
    # failed validation for its quoting, which the clean-up removes.
    if shutil.which("desktop-file-validate"):
        res = subprocess.run(
            ["desktop-file-validate", str(desktop)],
            capture_output=True,
            text=True,
            check=False,
        )
        # desktop-file-validate prints hints on stdout and errors on stderr; only a non-zero
        # exit stops the build.
        if res.stdout.strip():
            log.info("%s", res.stdout.strip())
        if res.stderr.strip():
            log.warning("%s", res.stderr.strip())
        if res.returncode != 0:
            raise RuntimeError(f"desktop-file-validate failed for {desktop.name}")
    return desktop


def set_startup_wm_class(desktop: Path, value: str) -> bool:
    """Write `StartupWMClass=<value>` into the `[Desktop Entry]` group of `desktop` (v1.0.63).

    Docks and task bars match a window to its launcher by the window's `WM_CLASS` and
    this key; without it they compare the class with the file name, which AppImage
    integrators change. An existing value is replaced. Returns True when the file changed.
    """
    value = value.strip()
    if not value:
        return False
    lines = desktop.read_text(encoding="utf-8", errors="replace").splitlines()
    out: List[str] = []
    in_entry = False
    done = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            # Leaving [Desktop Entry] without having seen the key: add it at its end.
            if in_entry and not done:
                while out and not out[-1].strip():
                    out.pop()
                out.append(f"StartupWMClass={value}")
                out.append("")
                done = True
            in_entry = stripped == "[Desktop Entry]"
        elif in_entry and stripped.startswith("StartupWMClass="):
            if not done:
                out.append(f"StartupWMClass={value}")
                done = True
            continue
        out.append(line)
    if in_entry and not done:
        out.append(f"StartupWMClass={value}")
        done = True
    if out == lines:
        return False
    desktop.write_text("\n".join(out) + "\n", encoding="utf-8")
    log.info("Desktop file %s: StartupWMClass=%s (recipe startup_wm_class:)", desktop.name, value)
    return True


_ICON_EXTS = (".png", ".svg", ".svgz", ".xpm")


def desktop_icon_report(appdir: Path, desktop: Path) -> List[Tuple[str, str]]:
    """Check the root .desktop file's icon the way desktop integration will see it (v1.0.63).

    Returns (level, message) pairs, level "warning" or "info":
      * `Icon=` missing, or an absolute path (it points into the build machine or the
        AppImage mount, neither exists after integration): warning;
      * no icon with that name in `usr/share/icons/hicolor` (integrators that install the
        theme icons, AppImageLauncher and appimaged, then fall back to `.DirIcon`): info;
      * only small bitmaps (largest below 128 px, no SVG): info, the launcher icon looks
        blurry on high-resolution screens.
    """
    icon = ""
    in_entry = False
    for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
        elif in_entry and line.startswith("Icon="):
            icon = line.split("=", 1)[1].strip()
            break
    if not icon:
        return [("warning", f"{desktop.name} has no Icon= line, so launchers and docks show a generic icon")]
    if icon.startswith("/"):
        return [("warning", f"{desktop.name} has Icon={icon}, an absolute path that does not exist "
                            "once the AppImage is integrated; use the icon's theme name")]
    theme = appdir / "usr/share/icons/hicolor"
    found = [p for p in theme.glob(f"*/apps/{icon}.*")
             if p.suffix.lower() in _ICON_EXTS] if theme.is_dir() else []
    if not found:
        return [("info", f"Icon={icon} has no copy in usr/share/icons/hicolor; integrators that "
                         "install theme icons fall back to .DirIcon")]
    if any(p.suffix.lower() in (".svg", ".svgz") or p.parent.parent.name == "scalable" for p in found):
        return []
    biggest = max(_icon_png_size(p) for p in found)
    if 0 < biggest < 128:
        return [("info", f"Icon={icon}: the largest hicolor icon is {biggest}x{biggest} and there is "
                         "no SVG, so the launcher icon looks blurry on large or HiDPI docks")]
    return []


def _resolve_relative_icon(desktop_path: Path, value: str) -> str:
    """An absolute /usr path for a relative `Icon=` path the AppDir has, else its base name."""
    root = desktop_path.parents[3] if desktop_path.parent.name == "applications" and len(
        desktop_path.parents) > 3 else desktop_path.parent
    appdir = root if (root / "usr").is_dir() and root != Path(root.anchor) else None
    base = value.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if base.lower().endswith((".png", ".svg", ".svgz", ".xpm")) else base
    if appdir is not None:
        for cand in sorted(appdir.glob(f"usr/share/**/{value}*")):
            if cand.is_file() and cand.suffix.lower() in (".png", ".svg", ".svgz", ".xpm") and cand.stem == stem:
                log.info("Desktop file %s: relative Icon=%s is the bundled /%s",
                         desktop_path.name, value, cand.relative_to(appdir).as_posix())
                return "/" + cand.relative_to(appdir).as_posix()
    log.info("Desktop file %s: relative Icon=%s became Icon=%s", desktop_path.name, value, stem)
    return stem


def fix_desktop_icon_entry(appdir: Path, desktop: Path, app: str) -> None:
    """Give the root .desktop file an `Icon=` theme name appimagetool can use (v1.1.7).

    appimagetool needs `Icon=<name>` and `<name>.png|.svg|.xpm` at the AppDir root.
    Two kinds of .desktop files broke the build before (6 of 30 random trixie apps):
      * `Icon=` is an absolute path (littlewizard, monsterz, vite, xastir:
        `Icon=/usr/share/pixmaps/xastir/icon.png`). The icon is copied from the AppDir
        (`AppDir/usr/share/...`) to the AppDir root as `<app>.<ext>` and `Icon=` becomes
        `<app>`; a file name such as `icon.png` is too generic to keep. When the AppDir
        has no such file (vite names `/usr/share/pixmap/vite.png`, which no package
        ships), `Icon=<app>` still lets `ensure_diricon()` find a theme icon or write
        the placeholder. Before, `ensure_diricon()` joined the absolute path to the
        AppDir, which yields the absolute path itself, and failed writing to the host.
      * No `Icon=` key at all (yapet, qviaggiatreno): `Icon=<app>` is added to
        `[Desktop Entry]`.
    Only the root .desktop file is changed; the copy in usr/share/applications stays as
    the package ships it.
    """
    lines = desktop.read_text(encoding="utf-8", errors="replace").splitlines()
    name = re.sub(r"[^A-Za-z0-9._+-]", "-", app.lower()) or "app"
    in_entry = False
    entry_idx = -1
    icon_idx = -1
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("["):
            in_entry = s == "[Desktop Entry]"
            if in_entry:
                entry_idx = i
        elif in_entry and s.startswith("Icon="):
            icon_idx = i
            break
    if icon_idx < 0:
        if entry_idx < 0:
            return
        lines.insert(entry_idx + 1, f"Icon={name}")
        desktop.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log.info("Desktop file %s has no Icon= line: added Icon=%s", desktop.name, name)
        return
    value = lines[icon_idx].split("=", 1)[1].strip()
    if not value.startswith("/") and "/" in value:
        # A relative path (v1.1.23, lomiri-radio-app: `Icon=assets/logo`, a click-package
        # habit) fails validation; look for the file in the app's own data dirs.
        found = None
        for cand in sorted(appdir.glob(f"usr/share/**/{value}*")):
            if cand.is_file() and cand.suffix.lower() in _ICON_EXTS and cand.stem == Path(value).name:
                found = cand
                break
        if found is None:
            lines[icon_idx] = f"Icon={name}"
            desktop.write_text("\n".join(lines) + "\n", encoding="utf-8")
            log.info("Desktop file %s: Icon=%s is a relative path the AppDir lacks; set Icon=%s",
                     desktop.name, value, name)
            return
        value = "/" + found.relative_to(appdir).as_posix()
    if not value.startswith("/"):
        return
    src = appdir / value.lstrip("/")
    ext = src.suffix.lower()
    if src.is_file() and ext in _ICON_EXTS:
        dest = appdir / f"{name}{'.svg' if ext == '.svgz' else ext}"
        if ext != ".svgz" and not dest.exists():
            shutil.copy2(src, dest)
            log.info("Desktop file %s: Icon=%s is an absolute path; copied %s to %s and set Icon=%s",
                     desktop.name, value, src.relative_to(appdir), dest.name, name)
        else:
            log.info("Desktop file %s: Icon=%s is an absolute path; set Icon=%s", desktop.name, value, name)
        # A copy in the theme too, so integrators that install hicolor icons find it.
        size = _icon_png_size(src) if ext == ".png" else 0
        sub = "scalable" if ext in (".svg", ".svgz") else (f"{size}x{size}" if size else "")
        hicolor = appdir / "usr/share/icons/hicolor"
        theme_dir = hicolor / sub / "apps"
        if sub and not any(hicolor.glob(f"*/apps/{name}.*")):
            theme_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, theme_dir / f"{name}{ext}")
    else:
        log.info("Desktop file %s: Icon=%s is an absolute path the AppDir lacks; set Icon=%s",
                 desktop.name, value, name)
    lines[icon_idx] = f"Icon={name}"
    desktop.write_text("\n".join(lines) + "\n", encoding="utf-8")


def strip_desktop_icon_extensions(appdir: Path) -> None:
    """Remove .png/.svg/.svgz/.xpm suffixes from Icon= lines in root .desktop files.

    Runs again after `script:` because recipes may drop in their own .desktop
    files after `fix_desktop_file()` already ran. Files are rewritten only when
    something actually changed.
    """
    for desktop in appdir.glob("*.desktop"):
        if not desktop.is_file():
            continue
        lines = desktop.read_text(encoding="utf-8", errors="replace").splitlines()
        updated = [_strip_icon_extension(line) if line.startswith("Icon=") else line for line in lines]
        if updated != lines:
            desktop.write_text("\n".join(updated) + "\n", encoding="utf-8")


_ICON_DIM_RE = re.compile(r"(?:^|[\\/])(\d+)x(\d+)(?:[\\/]|$)")


def _icon_png_size(path: Path) -> int:
    """Return icon pixel dimension from path (<N>x<N>) or PNG IHDR header (0 if unknown)."""
    # Size from the theme directory name (48x48) first, else from the PNG header: the IHDR chunk
    # right after the 8-byte signature holds width and height as big-endian 32-bit numbers.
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
    """Ensure a top-level PNG/XPM matching Icon= in desktop exists for appimagetool (.DirIcon).

    Preference order: an existing top-level icon; the largest PNG if it is at least
    64px (or of unknown size); an SVG rendered to 256px PNG (`convert`, then
    `rsvg-convert`); the SVG itself when no PNG exists at all; finally the small PNG.
    """
    icon_name = ""
    for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("Icon="):
            icon_name = line.split("=", 1)[1].strip()
            break
    # An absolute or relative path would join outside the AppDir root (v1.1.7);
    # fix_desktop_icon_entry() normally rewrites it first.
    icon_name = _strip_icon_extension(icon_name.rsplit("/", 1)[-1])
    if not icon_name:
        return
    if (
        (appdir / f"{icon_name}.png").is_file()
        or (appdir / f"{icon_name}.xpm").is_file()
        or (appdir / f"{icon_name}.svg").is_file()
    ):
        return

    # All PNGs named exactly like the Icon= value, in any theme size.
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
        # Largest first; the natural path order breaks ties so the choice is stable.
        best_png = sorted(pngs, key=lambda p: (_icon_png_size(p), _natural_sort_key(str(p))), reverse=True)[0]
        best_size = _icon_png_size(best_png)
        if best_size == 0 or best_size >= 64:
            shutil.copy2(best_png, appdir / f"{icon_name}.png")
            log.info("Selected .DirIcon PNG: %s -> %s.png", best_png.relative_to(appdir), icon_name)
            return

    svgs: List[Path] = []
    # The first SVG with the icon's name, searching the AppDir root first.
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
        return

    # v1.1.1 (Links2): some older packages ship only an XPM, usually in usr/share/pixmaps.
    # appimagetool accepts `<Icon>.xpm` at the AppDir root, so copy it as the last resort;
    # before, the build stopped with "links2{.png,.svg,.xpm} defined in desktop file but
    # not found".
    for sr in search_roots:
        if not sr.is_dir():
            continue
        xpms = sorted((p for p in sr.rglob("*")
                       if p.is_file() and p.name.lower() == f"{icon_name}.xpm".lower()),
                      key=lambda p: _natural_sort_key(str(p)))
        if xpms:
            # A PNG .DirIcon suits file-manager thumbnailers better; keep the XPM when
            # ImageMagick is missing or cannot read it.
            out_png = appdir / f"{icon_name}.png"
            if shutil.which("convert"):
                subprocess.run(["convert", str(xpms[0]), str(out_png)], capture_output=True, check=False)
                if out_png.is_file():
                    log.info("Converted XPM icon to PNG (convert): %s -> %s", xpms[0].relative_to(appdir), out_png.name)
                    return
            shutil.copy2(xpms[0], appdir / f"{icon_name}.xpm")
            log.info("Selected .DirIcon XPM: %s -> %s.xpm", xpms[0].relative_to(appdir), icon_name)
            return

    # v1.1.2: a generic placeholder instead of letting appimagetool stop; still a WARNING,
    # because the app's real icon is missing.
    write_placeholder_icon(appdir / f"{icon_name}.png")
    log.warning("No icon named %s (.png, .svg or .xpm) in the AppDir: wrote a generic placeholder "
                "%s.png; add the package that ships the real one, or copy it to the AppDir root in "
                "script: or post_script:", icon_name, icon_name)


def compile_schemas_and_mime(appdir: Path) -> None:
    """Compile bundled GLib schemas and MIME database when present."""
    schemas_dir = appdir / "usr/share/glib-2.0/schemas"
    if schemas_dir.is_dir() and shutil.which("glib-compile-schemas"):
        log.debug("Compiling GLib schemas in %s", schemas_dir)
        # Writes gschemas.compiled next to the XML files; GSETTINGS_SCHEMA_DIR in AppRun points
        # GLib there.
        subprocess.run(["glib-compile-schemas", "."], cwd=str(schemas_dir), check=False)
    elif schemas_dir.is_dir() and any(schemas_dir.glob("*.gschema.xml")):
        # v1.0.55 (found by the smoke test): without the compiled file GLib does not see the
        # app's schemas, and an app that reads its settings at start (gThumb) aborts with
        # "Settings schema '...' is not installed". This used to be skipped silently.
        log.warning("glib-compile-schemas not found (Debian package libglib2.0-bin): the bundled "
                    "GSettings schemas are not compiled, so apps that read their settings at start "
                    "stop with \"Settings schema ... is not installed\"")

    mime_pkg = appdir / "usr/share/mime/packages"
    if mime_pkg.is_dir() and shutil.which("update-mime-database"):
        log.debug("Compiling MIME database in usr/share/mime")
        subprocess.run(
            ["update-mime-database", str(appdir / "usr/share/mime")],
            capture_output=True,
            check=False,
        )


def _find_bundled_loader(appdir: Path) -> Optional[Path]:
    """Locate the bundled dynamic linker (ld-linux*.so.<N>, not a `...so.2-h` alias) inside AppDir."""
    for p in appdir.rglob("ld-linux*.so.[0-9]"):
        # Only the real loader near the top (lib64/, usr/lib/<triplet>/), not a copy deep inside
        # an app's private tree.
        if len(p.relative_to(appdir).parts) <= 4:
            return p
    return None


def link_bin_share(appdir: Path) -> bool:
    """Link usr/bin/share to ../share for relocated paths read from the program's dir (v1.1.16).

    binpatch turns `/usr/share/<app>` into `././/share/<app>`, which AppRun's cd into
    usr/ resolves. A Qt app that opens it relative to its own directory instead
    (`QDir(applicationDirPath()).cd(DATA_DIR)`) looks in usr/bin/share/<app> once
    `loader_in_bin` makes usr/bin its program's directory. Hedgewars: "Failed to open data
    directory: .../usr/bin/Data". Returns whether the link was made.
    """
    link = appdir / "usr/bin/share"
    if link.exists() or link.is_symlink() or not (appdir / "usr/share").is_dir() \
            or not (appdir / "usr/bin").is_dir():
        return False
    link.symlink_to("../share")
    log.info("loader_in_bin: usr/bin/share links to ../share, for relocated data paths the app "
             "opens from its own directory")
    return True


def link_games_share(appdir: Path, binpatched: Sequence[str]) -> bool:
    """Link usr/games/share to ../share when a binpatched program is in usr/games (v1.1.18).

    FreedroidRPG changes into its own directory before it opens its relocated
    `././/share/freedroidrpg` ("Data dirs not found! (current directory: .../usr/games)").
    With the link, the path resolves from usr/games as well as from usr/. Returns
    whether the link was made.
    """
    if not any(p.startswith("usr/games/") for p in binpatched):
        return False
    link = appdir / "usr/games/share"
    if link.exists() or link.is_symlink() or not (appdir / "usr/share").is_dir() \
            or not (appdir / "usr/games").is_dir():
        return False
    link.symlink_to("../share")
    log.info("usr/games/share links to ../share, for relocated data paths a game opens "
             "after changing into its own directory")
    return True


def link_appdir_aware_game_data(appdir: Path) -> List[str]:
    """Link usr/share/<name> to games/<name> for an AppImage-aware game (v1.1.21).

    X-Moto reads `$APPDIR/usr/share/xmoto/xmoto.bin` when APPDIR is set, but Debian
    keeps game data in usr/share/games/xmoto ("Package xmoto.bin not found"). When a
    bundled program reads $APPDIR itself, each usr/share/games/<name> with no
    usr/share/<name> gets that link. Returns the links made.
    """
    games = appdir / "usr/share/games"
    if not games.is_dir() or games.is_symlink():
        return []
    aware = False
    for d in ("usr/games", "usr/bin"):
        dd = appdir / d
        if not dd.is_dir():
            continue
        for prog in sorted(dd.iterdir()):
            if prog.is_symlink() or not prog.is_file():
                continue
            try:
                data = prog.read_bytes()
            except OSError:
                continue
            if data[:4] == b"\x7fELF" and b"\x00APPDIR\x00" in data:
                aware = True
                break
        if aware:
            break
    if not aware:
        return []
    made: List[str] = []
    for sub in sorted(games.iterdir()):
        if not sub.is_dir():
            continue
        link = appdir / "usr/share" / sub.name
        if link.exists() or link.is_symlink():
            continue
        link.symlink_to(f"games/{sub.name}")
        made.append(link.relative_to(appdir).as_posix())
    if made:
        log.info("%s link(s) to usr/share/games: the app reads its data from $APPDIR/usr/share",
                 ", ".join(made))
    return made


def link_sibling_programs(appdir: Path) -> List[str]:
    """Link the programs next to the app's real executable into usr/bin (v1.1.16).

    With `loader_in_bin` the app sees usr/bin as its program's directory. One that
    starts its helpers from there (Hedgewars runs `applicationDirPath() + "/hwengine"`;
    the real files are in usr/lib/hedgewars/bin, reached through usr/games/hedgewars)
    failed with "Unable to run engine at .../usr/bin/hwengine". For every link in
    usr/bin or usr/games that points at a program outside those dirs, the other
    programs in that program's directory get a link in usr/bin, unless the name is taken.
    """
    bin_dir = appdir / "usr/bin"
    if not bin_dir.is_dir():
        return []
    root = appdir.resolve()
    bin_dirs = {(appdir / d).resolve() for d in ("usr/bin", "usr/games", "bin", "usr/sbin")}
    real_dirs = []
    for d in ("usr/bin", "usr/games"):
        for entry in sorted((appdir / d).glob("*")) if (appdir / d).is_dir() else []:
            if not entry.is_symlink():
                continue
            target = entry.resolve()
            if not target.is_file() or root not in target.parents or target.parent in bin_dirs:
                continue
            if target.parent not in real_dirs:
                real_dirs.append(target.parent)
    made: List[str] = []
    for real_dir in real_dirs:
        for prog in sorted(real_dir.iterdir()):
            if not prog.is_file() or not os.access(prog, os.X_OK) or prog.name.endswith(".bin"):
                continue
            link = bin_dir / prog.name
            if link.exists() or link.is_symlink():
                continue
            link.symlink_to(os.path.relpath(prog, bin_dir))
            made.append(prog.name)
    if made:
        log.info("loader_in_bin: linked %d program(s) the app may start from its own directory "
                 "into usr/bin: %s", len(made), ", ".join(made))
    return made


_PERL_DIAG_PRIVLIB = "my $privlib = $Config{privlibexp};"


_TCL_USR_PATH = re.compile(r"(?<![\w/.$])/usr(/[^\s\]\}\"\[;]*)?")


def relocate_tcl_pkgindex(appdir: Path) -> List[str]:
    """Rewrite /usr paths in bundled Tcl pkgIndex.tcl files to `$dir`-relative ones (v1.1.17).

    Debian's Tk index loads its library by full path,
    `[file join /usr/lib/x86_64-linux-gnu libtk8.6.so]`, so a bundled Tcl looked for
    Tk on the host (Scid: "couldn't load file /usr/lib/.../libtk8.6.so"). Tcl sets `dir`
    to the index's own directory while it reads the file, so each /usr path that exists
    in the AppDir becomes `$dir/<up to usr>/...`. Paths inside braces, where `$dir` would
    not be substituted, and paths not bundled are left alone. Returns the changed files.
    """
    changed: List[str] = []
    usr = appdir / "usr"
    if not usr.is_dir():
        return changed
    for index in sorted(usr.rglob("pkgIndex.tcl")):
        if index.is_symlink() or not index.is_file():
            continue
        try:
            text = index.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "/usr" not in text:
            continue
        up = "/".join([".."] * (len(index.parent.relative_to(usr).parts)))
        out_lines = []
        for line in text.splitlines(keepends=True):
            if line.lstrip().startswith("#") or "/usr" not in line:
                out_lines.append(line)
                continue

            def repl(m: "re.Match[str]", line: str = line) -> str:
                """The `$dir`-relative path for one /usr match, or the match when it stays."""
                before = line[:m.start()]
                if before.count("{") > before.count("}"):
                    return m.group(0)
                rest = (m.group(1) or "").lstrip("/")
                if rest and not (usr / rest).exists():
                    return m.group(0)
                return "$dir/" + up + ("/" + rest if rest else "")

            out_lines.append(_TCL_USR_PATH.sub(repl, line))
        new_text = "".join(out_lines)
        if new_text != text:
            index.write_text(new_text, encoding="utf-8")
            changed.append(index.relative_to(appdir).as_posix())
    if changed:
        log.info("Tcl: %d pkgIndex.tcl file(s) load their libraries from the AppImage: %s",
                 len(changed), ", ".join(changed[:6]))
    return changed


# v1.1.25: /etc/<name> entries that are the system's or the desktop's, never one app's
# own config: a script that names them keeps the host's path.
_SHARED_ETC_NAMES = frozenset({
    "X11", "xdg", "alternatives", "profile.d", "default", "dbus-1", "ld.so.conf.d", "fonts",
    "apparmor.d", "sudoers.d", "bash_completion.d", "systemd", "init.d", "logrotate.d",
    "cron.d", "menu", "sound", "ssl", "ca-certificates", "pulse", "alsa", "gtk-2.0",
    "gtk-3.0", "java", "security", "pam.d", "udev", "modprobe.d", "sysctl.d", "tmpfiles.d",
    "environment", "passwd", "group", "hosts", "os-release", "mime.types", "mailcap",
    "fstab", "shells", "polkit-1", "binfmt.d", "gconf", "perl", "python3", "glvnd",
    "vulkan", "OpenCL", "GNUstep", "ld.so.cache", "ld.so.conf", "locale.gen", "timezone",
    "localtime", "machine-id", "resolv.conf", "nsswitch.conf", "debian_version", "lsb-release",
    "emacs", "texmf", "sgml", "xml", "ImageMagick-6", "ImageMagick-7", "fonts.conf",
})


def own_etc_entry(appdir: Path, name: str) -> bool:
    """True when `/etc/<name>` is a file or dir that the app itself ships in the AppDir (v1.1.25)."""
    if not name or name in _SHARED_ETC_NAMES or name.startswith(("java-", "python3.", "gtk-")):
        return False
    target = appdir / "etc" / name
    return target.exists() and not target.is_symlink()


# Tcl/Tk's own library dirs: their paths belong to the bundled Tcl itself.
_TCL_OWN_LIB_RE = re.compile(r"^usr/(?:share/tcltk/|lib/tcltk/|share/tcl[0-9.]*/|share/tk[0-9.]*/|"
                             r"lib/(?:[^/]+/)?tcl[0-9.]+/|lib/(?:[^/]+/)?tk[0-9.]+/|share/doc/|share/man/)")
# A /usr or /etc path in Tcl text, with the character before it (a space, `{`, `"`, ...).
_TCL_SCRIPT_PATH_RE = re.compile(
    r"(?P<pre>^|[\s\"{])(?P<path>/(?:usr|etc)/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*)(?P<post>/?)(?=[\s\"}\];]|$)")


def _tcl_script_files(appdir: Path) -> List[Path]:
    """Bundled Tcl scripts (`*.tcl` and tclsh/wish scripts) outside Tcl/Tk's own dirs."""
    usr = appdir / "usr"
    files: List[Path] = []
    if not usr.is_dir():
        return files
    for p in sorted(usr.rglob("*")):
        try:
            if p.is_symlink() or not p.is_file() or p.name == "pkgIndex.tcl" or p.stat().st_size > 2 * 1024 * 1024:
                continue
        except OSError:
            continue
        rel = p.relative_to(appdir).as_posix()
        if _TCL_OWN_LIB_RE.match(rel):
            continue
        if p.suffix != ".tcl":
            try:
                with p.open("rb") as fh:
                    head = fh.readline(200)
            except OSError:
                continue
            if not (head.startswith(b"#!") and re.search(rb"tclsh|wish", head)):
                continue
        files.append(p)
    return files


_TCL_SCRIPT_DIR_VAR_RE = re.compile(r"set\s+(\w+)\s+\[file\s+dirname\s+\[file\s+normalize\s+\[info\s+script\]\]\]")
_TCL_OWN_ETC_RE = re.compile(r"[\s\"{]/etc/([A-Za-z0-9._+-]+)[\s\"}]")


def _relocate_tcl_conf_values(appdir: Path, script: Path, text: str) -> List[str]:
    """Make `key /usr/...` lines of a Tcl script's own /etc config relative (v1.1.25).

    pfm's config.tcl reads `languageDir /usr/share/pfm/msgs` (and docDir, licenseDir,
    exampleDir) from /etc/pfm.conf and joins a relative value with its own folder
    (`set installDir [file dirname [file normalize [info script]]]`,
    `file join $installDir $languageDir`); the absolute host path left every menu
    label untranslated (`mnuDatabase`). Only keys the script joins that way, and only
    paths the AppDir has. Returns the changed config files.
    """
    m = _TCL_SCRIPT_DIR_VAR_RE.search(text)
    if not m:
        return []
    keys = set(re.findall(r"file\s+join\s+\$" + re.escape(m.group(1)) + r"\s+\$(\w+)", text))
    if not keys:
        return []
    changed: List[str] = []
    for name in sorted(set(_TCL_OWN_ETC_RE.findall(text))):
        conf = appdir / "etc" / name
        if conf.is_symlink() or not conf.is_file() or not own_etc_entry(appdir, name):
            continue
        try:
            lines = conf.read_text(encoding="utf-8").splitlines(keepends=True)
        except (OSError, UnicodeDecodeError):
            continue
        out = []
        for line in lines:
            lm = re.match(r"^(\s*(\w+)\s+)/usr/(\S+?)/?(\s*)$", line)
            if lm and lm.group(2) in keys and (appdir / "usr" / lm.group(3)).exists():
                rel = os.path.relpath(appdir / "usr" / lm.group(3), script.parent)
                line = lm.group(1) + rel + lm.group(4)
            out.append(line)
        if out != lines:
            conf.write_text("".join(out), encoding="utf-8")
            changed.append(conf.relative_to(appdir).as_posix())
    return changed


def relocate_tcl_script_paths(appdir: Path) -> List[str]:
    """Point the bundled /usr and own /etc paths of Tcl scripts into the AppImage (v1.1.25).

    Magic's GUI (usr/lib/x86_64-linux-gnu/magic/tcl/wrapper.tcl) loads its toolbar images
    with `image create photo ... -file /usr/share/magic/bitmaps/up.gif`; on a host without
    Magic the layout window opened without menu and toolbar. pfm's config.tcl reads
    `set configFile {/etc/pfm.conf}`, which the AppImage ships but the host lacks. Each
    path whose target the AppDir has (not one of the desktop's shared dirs, not a bundled
    program) becomes `$::env(APPDIR)/usr/...` (AppRun exports APPDIR); a braced word
    such as `{/etc/pfm.conf}`, where Tcl would not substitute, becomes a quoted one
    (a braced word that goes on after the path stays). Comment lines stay as they are.
    Returns the changed files.
    """
    changed: List[str] = []
    for p in _tcl_script_files(appdir):
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "/usr/" not in text and "/etc/" not in text:
            continue
        out: List[str] = []
        for line in text.splitlines(keepends=True):
            if line.lstrip().startswith("#") or ("/usr/" not in line and "/etc/" not in line):
                out.append(line)
                continue

            def repl(m: "re.Match[str]", line: str = line) -> str:
                """The AppImage path for one match, or the match when it stays the host's."""
                path, pre, post = m.group("path"), m.group("pre"), m.group("post")
                if path.startswith("/etc/"):
                    name = path[len("/etc/"):].split("/")[0]
                    if not own_etc_entry(appdir, name):
                        return m.group(0)
                    new = "$::env(APPDIR)" + path + post
                else:
                    inner = path[len("/usr/"):]
                    top = "/".join(inner.split("/")[:2])
                    if top in _PY_HOST_SHARED_DIRS or "/" not in inner:
                        return m.group(0)
                    target = appdir / "usr" / inner
                    if not target.exists() or (target.is_file() and _is_elf(target)):
                        return m.group(0)
                    new = "$::env(APPDIR)" + path + post
                if pre == "{":
                    # `{/etc/pfm.conf}` as a whole word: Tcl substitutes in quotes only.
                    end = m.end()
                    if line[end:end + 1] != "}" or line[end + 1:end + 2] not in ("", "\n", "\r", " ", "\t", ";", "]"):
                        return m.group(0)
                    return '"' + new + '"\x00'
                return pre + new
            new_line = _TCL_SCRIPT_PATH_RE.sub(repl, line)
            # Drop the `}` that closed a braced word turned into a quoted one.
            new_line = new_line.replace('"\x00}', '"')
            out.append(new_line)
        new_text = "".join(out)
        if new_text != text:
            mode = p.stat().st_mode
            p.write_text(new_text, encoding="utf-8")
            os.chmod(p, stat.S_IMODE(mode))
            changed.append(p.relative_to(appdir).as_posix())
            changed.extend(c for c in _relocate_tcl_conf_values(appdir, p, text) if c not in changed)
    if changed:
        log.info("Tcl scripts find their /usr and /etc paths in the AppImage through $APPDIR "
                 "(%d file(s): %s)", len(changed),
                 ", ".join(Path(c).name for c in changed[:6]) + (" ..." if len(changed) > 6 else ""))
    return changed


def patch_perl_diagnostics(appdir: Path) -> List[str]:
    """Let a bundled Perl's `diagnostics.pm` find perldiag.pod next to itself (v1.1.16).

    `use diagnostics` reads `$Config{privlibexp}/pod/perldiag.pod`, and Config.pm has
    the compiled-in /usr/share/perl/5.x; on a host with another Perl (or none) the module
    dies at compile time. Shutter stopped with "couldn't find diagnostic data in
    /usr/share/perl/5.40/pods/perldiag.pod" and "BEGIN failed". diagnostics.pm lives in
    privlib itself, so its own directory is used. Returns the patched files.
    """
    patched: List[str] = []
    for pm in sorted(appdir.glob("usr/share/perl/*/diagnostics.pm")):
        if pm.is_symlink():
            continue
        try:
            text = pm.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _PERL_DIAG_PRIVLIB not in text:
            continue
        mode = pm.stat().st_mode
        pm.write_text(text.replace(
            _PERL_DIAG_PRIVLIB,
            "my $privlib = do { require File::Basename; File::Basename::dirname(__FILE__) };"
            "  # pydeb2ai: perldiag.pod next to this file", 1), encoding="utf-8")
        os.chmod(pm, stat.S_IMODE(mode) | stat.S_IWUSR)
        patched.append(pm.relative_to(appdir).as_posix())
    if patched:
        log.info("Perl: diagnostics.pm reads perldiag.pod from the AppImage (%s)", ", ".join(patched))
    return patched


def build_aspell_hashes(appdir: Path, extra_lib_dirs: Sequence[str] = ()) -> List[str]:
    """Build the aspell word lists that Debian makes in postinst (v1.1.16).

    aspell dictionary packages ship `usr/share/aspell/<name>.cwl.gz` and a link
    `usr/lib/aspell/<name>.rws -> /var/lib/aspell/<name>.rws`; aspell-autobuildhash
    makes the .rws file at install time, which never happens for a bundle. With the
    bundled aspell and precat, each missing .rws is built in place (Lios: "The file
    /usr/lib/aspell/en-common.rws can not be opened for reading"). Returns the built names.
    """
    lib = appdir / "usr/lib/aspell"
    share = appdir / "usr/share/aspell"
    aspell = appdir / "usr/bin/aspell"
    precat = appdir / "usr/bin/precat"
    if not (lib.is_dir() and share.is_dir() and aspell.exists() and precat.exists()):
        return []
    env = dict(os.environ)
    env["PATH"] = f"{appdir / 'usr/bin'}:{env.get('PATH', '/usr/bin:/bin')}"
    env["LC_ALL"] = "C"
    lib_dirs = [str(appdir / d) for d in extra_lib_dirs] + [
        str(p) for p in sorted(appdir.glob("usr/lib/*-linux-gnu*")) if p.is_dir()]
    # With a bundled libc the programs are ld-linux shims that set their own
    # library path; LD_LIBRARY_PATH would hand that libc to the host's /bin/sh
    # (precat is a shell script), which then fails to start.
    if not any(appdir.glob("usr/lib/*-linux-gnu*/libc.so.6")) and not any(appdir.glob("lib*/**/libc.so.6")):
        env["LD_LIBRARY_PATH"] = ":".join(lib_dirs + ([env["LD_LIBRARY_PATH"]] if env.get("LD_LIBRARY_PATH") else []))
    built: List[str] = []
    failed: List[str] = []
    for rws in sorted(lib.glob("*.rws")):
        if rws.exists() and rws.stat().st_size > 0:
            continue
        name = rws.name[:-len(".rws")]
        cwl = share / f"{name}.cwl.gz"
        if not cwl.is_file():
            continue
        lang = name.split("-", 1)[0]
        if not (lib / f"{lang}.dat").exists() and (lib / f"{lang.split('_', 1)[0]}.dat").exists():
            lang = lang.split("_", 1)[0]  # en_GB-ise-w_accents uses en.dat
        tmp = lib / f".{name}.rws.pydeb2ai-tmp"
        try:
            words = subprocess.run([str(precat)], input=zlib.decompress(cwl.read_bytes(), 16 + zlib.MAX_WBITS),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=300, check=True).stdout
            subprocess.run([str(aspell), f"--local-data-dir={lib}", f"--lang={lang}", "create", "master", str(tmp)],
                           input=words, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=300, check=True)
            if not tmp.is_file() or tmp.stat().st_size == 0 or not words:
                raise OSError("empty word list")
        except (OSError, subprocess.SubprocessError, zlib.error) as exc:
            log.debug("aspell: could not build %s: %s", rws.name, exc)
            failed.append(name)
            if tmp.exists():
                tmp.unlink()
            continue
        if rws.is_symlink() or rws.exists():
            rws.unlink()
        os.replace(tmp, rws)
        built.append(name)
    if built:
        log.info("aspell: built %d dictionary word list(s) that Debian makes at install time (%s)",
                 len(built), ", ".join(built[:6]) + (" ..." if len(built) > 6 else ""))
    if failed:
        log.info("aspell: could not build %s (spell checking in those languages stays off)", ", ".join(failed))
    return built


def install_loader_in_bin(appdir: Path, bundle_libc: bool, enabled: bool) -> Optional[Path]:
    """Copy the bundled ld-linux into usr/bin for `loader_in_bin: true` (bundle_libc only).

    Under bundle_libc every program runs as `ld-linux --library-path ... prog`, so the
    kernel's idea of the running executable (/proc/self/exe, Qt's applicationDirPath,
    Blender's program path) is the loader, not the program. Apps that build paths from
    their executable's directory (`<exe dir>/../share`, `<exe dir>/../lib/...`) then
    look under usr/lib/<triplet>/ instead of usr/ (Krita: no resources, no plug-ins).
    With a real copy of the loader in usr/bin, which AppRun and every shim prefer, those
    paths land in the AppDir's usr/ again. It must be a copy: /proc/self/exe resolves
    symlinks, and a hard link would be stored as one file anyway by mksquashfs.
    """
    if not enabled:
        return None
    if not bundle_libc:
        log.warning("loader_in_bin: true has no effect without bundle_libc: true")
        return None
    bin_dir = appdir / LOADER_BIN_DIR
    # Already copied (re-run on the same AppDir).
    for existing in bin_dir.glob("ld-linux*.so.[0-9]"):
        if existing.is_file() and not existing.is_symlink():
            return existing
    loader = None
    for p in sorted(appdir.rglob("ld-linux*.so.[0-9]")):
        if p.is_file() and len(p.relative_to(appdir).parts) <= 4:
            loader = p
            break
    if loader is None:
        log.warning("loader_in_bin: no bundled ld-linux found; AppRun keeps its default loader")
        return None
    src = loader.resolve()
    bin_dir.mkdir(parents=True, exist_ok=True)
    dest = bin_dir / loader.name
    # A symlink would make /proc/self/exe point back into usr/lib, defeating the purpose.
    if dest.is_symlink():
        dest.unlink()
    shutil.copy2(src, dest)
    os.chmod(dest, 0o755)
    log.info("loader_in_bin: copied %s to %s, so apps see usr/bin as their executable's directory",
             loader.relative_to(appdir), dest.relative_to(appdir))
    return dest


# The loader loop of render_ld_shim (install_gnustep_app_loaders makes it try the
# app's own loader copy first). GNUstep strips this library-combo folder name when it
# looks for an app's bundle from the program's folder.
_SHIM_MARKER = "# Generated by pydeb2ai: run the real binary via the AppDir's bundled ld-linux."
_GS_SHIM_LOOP = f'for _LDSO in "$HERE"/{LOADER_BIN_DIR}/ld-linux*.so.[0-9]; do'
_GS_LIBRARY_COMBO = "gnu-gnu-gnu"


def install_gnustep_app_loaders(appdir: Path, bundle_libc: bool) -> List[str]:
    """Copy the bundled loader into each GNUstep `.app` folder (v1.1.25); return the copies.

    GNUstep finds an app's bundle from the folder of the program it runs as, which under
    bundle_libc is the bundled loader in usr/lib/<triplet>/: Gomoku and the GNUstep
    examples showed no window, SimpleAgenda stopped with "Bad application class
    '(null)'", and every window was named `ld-linux-x86-64.so.2`. The copy is
    `X.app/gnu-gnu-gnu/X`: GNUstep drops the library-combo folder when it looks for the
    bundle, and names the app after the program. AppRun runs the program in `X.app/`
    through it (`_SH_GNUSTEP_APP_LOADER`). Only for .app folders under a GNUstep dir that
    hold an ELF program named after the folder, or a wrap_bins shim of one (then the
    shim tries the copy first).
    """
    if not bundle_libc:
        return []
    loader = next((p for p in sorted(appdir.rglob("ld-linux*.so.[0-9]"))
                   if p.is_file() and len(p.relative_to(appdir).parts) <= 4), None)
    if loader is None:
        return []
    src = loader.resolve()
    made: List[str] = []
    for app_dir in sorted(appdir.glob("usr/lib/**/*.app")):
        if not app_dir.is_dir() or app_dir.is_symlink() or "GNUstep" not in app_dir.parts:
            continue
        prog = app_dir / app_dir.name[:-len(".app")]
        if not prog.is_file() or prog.is_symlink():
            continue
        # A program that wrap_bins turned into an ld-linux shim (`X` + `X.bin`, as
        # drafts list .app programs): the shim is taught to prefer the copy below.
        shim_text = None
        if not _is_elf(prog):
            real = prog.with_name(prog.name + ".bin")
            try:
                shim_text = prog.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if (_SHIM_MARKER not in shim_text or _GS_SHIM_LOOP not in shim_text
                    or not real.is_file() or not _is_elf(real)):
                continue
        # Named after the app: GNUstep names the app and its windows after the program.
        dest = app_dir / _GS_LIBRARY_COMBO / prog.name
        if dest.exists() or dest.is_symlink():
            continue
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(src, dest)
        os.chmod(dest, 0o755)
        if shim_text is not None:
            own = f'for _LDSO in "$SELF_DIR"/{_GS_LIBRARY_COMBO}/{shlex.quote(prog.name)} ' + _GS_SHIM_LOOP[len("for _LDSO in "):]
            prog.write_text(shim_text.replace(_GS_SHIM_LOOP, own, 1), encoding="utf-8")
        made.append(dest.relative_to(appdir).as_posix())
    if made:
        log.info("GNUstep: a loader copy in %d .app folder(s), so each app finds its bundle: %s",
                 len(made), ", ".join(Path(m).name for m in made[:6]) + (" ..." if len(made) > 6 else ""))
    return made


def link_top_share_for_lib_programs(appdir: Path) -> bool:
    """With loader_in_bin, an AppDir-level `share -> usr/share` link (v1.1.23).

    The copied loader makes usr/bin every program's executable dir, also for a program
    that lives in usr/lib/<app>/: Notepadqq's usr/lib/notepadqq/notepadqq-bin adds
    `../../share` to it and opened usr/bin/../../share/notepadqq/editor/index.html,
    which is the AppDir's share/. Returns True when the link was made.
    """
    link = appdir / "share"
    if link.exists() or link.is_symlink() or not (appdir / "usr/share").is_dir():
        return False
    lib = appdir / "usr/lib"
    if not lib.is_dir():
        return False
    # The programs that usr/bin starts: links into usr/lib/<app>/ and the paths its scripts name
    # (a helper such as usr/lib/udev/libinput-device-group does not count).
    launched: Set[Path] = set()
    launch_text = b""
    entries = [e for d in ("usr/bin", "usr/games") if (appdir / d).is_dir() for e in sorted((appdir / d).iterdir())]
    for entry in entries:
        try:
            if entry.is_symlink():
                # The dir of a linked program or launcher script (Notepadqq's notepadqq.sh).
                launched.add(entry.resolve().parent)
            elif entry.is_file() and entry.stat().st_size < 64 * 1024:
                with entry.open("rb") as fh:
                    head = fh.read(64 * 1024)
                if head.startswith(b"#!"):
                    launch_text += head
        except OSError:
            continue
    for d in sorted(lib.iterdir()):
        if not d.is_dir() or d.is_symlink() or d.name.endswith("-linux-gnu") or d.name in ("jvm", "pydeb2ai"):
            continue
        for p in sorted(d.iterdir()):
            try:
                if p.is_symlink() or not p.is_file() or ".so" in p.name:
                    continue
                with p.open("rb") as fh:
                    if fh.read(4) != b"\x7fELF":
                        continue
                # A wrapped program is `<name>.bin` behind the `<name>` shim by now.
                name = p.name[:-4] if p.name.endswith(".bin") else p.name
                if d.resolve() not in launched and f"lib/{d.name}/{name}".encode() not in launch_text:
                    continue
            except OSError:
                continue
            link.symlink_to("usr/share")
            log.info("loader_in_bin: linked share -> usr/share for %s, which finds its data "
                     "from its own dir", p.relative_to(appdir))
            return True
    return False


_OGRE_PLUGIN_FOLDER_RE = re.compile(r"^(PluginFolder[ \t]*=[ \t]*)/usr(/\S*)[ \t]*$", re.MULTILINE)


_OGRE_RESOURCE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*[ \t]*=[ \t]*)/usr(/\S+)[ \t]*$", re.MULTILINE)


def relocate_ogre_resource_files(appdir: Path) -> List[str]:
    """Relocate OGRE resources.cfg locations (`MPK=/usr/share/...`) for chdir_usr (v1.1.23).

    Funguloids then stopped with "Unable to open /usr/share/games/funguloids/bootstrap.mpk":
    these paths are opened from the current dir, which AppRun makes usr/, so the
    same-length `././` of a binpatched program finds them. Only paths the AppDir has.
    """
    changed: List[str] = []
    usr = appdir / "usr"
    if not usr.is_dir():
        return changed
    for cfg in sorted(usr.rglob("resources*.cfg")):
        if cfg.is_symlink() or not cfg.is_file():
            continue
        try:
            text = cfg.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "[" not in text:
            continue  # not an OGRE resource file (no [group] sections)

        def repl(m: "re.Match[str]") -> str:
            """`/usr/<path>` -> `././<path>` when the AppDir has that path."""
            target = appdir / ("usr" + m.group(2).rstrip("/"))
            if target.exists():
                return m.group(1) + "././" + m.group(2)
            return m.group(0)
        new = _OGRE_RESOURCE_RE.sub(repl, text)
        if new != text:
            cfg.write_text(new, encoding="utf-8")
            changed.append(cfg.relative_to(appdir).as_posix())
    if changed:
        log.info("OGRE: resource locations in %s now name the bundled files (read from usr/)",
                 ", ".join(changed))
    return changed


def relocate_ogre_plugin_folders(appdir: Path) -> List[str]:
    """Point OGRE's plugins.cfg `PluginFolder=/usr/...` at the bundle (v1.1.23); return the files.

    Funguloids stopped with "Could not load dynamic library
    /usr/lib/x86_64-linux-gnu/OGRE-14.6/RenderSystem_GL": OGRE reads its plugin dir from
    this text file, and resolves a relative one from the file's own dir (the error then
    named `<cfg dir>/././/lib/...`), so the dir becomes a path relative to the file.
    """
    changed: List[str] = []
    usr = appdir / "usr"
    if not usr.is_dir():
        return changed
    for cfg in sorted(usr.rglob("plugins*.cfg")):
        if cfg.is_symlink() or not cfg.is_file():
            continue
        try:
            text = cfg.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        def repl(m: "re.Match[str]") -> str:
            """`/usr/<dir>` -> the path from the .cfg file's dir when the AppDir has that dir."""
            target = appdir / ("usr" + m.group(2).rstrip("/"))
            if target.is_dir():
                return m.group(1) + os.path.relpath(target, cfg.parent) + "/"
            return m.group(0)
        new = _OGRE_PLUGIN_FOLDER_RE.sub(repl, text)
        if new != text:
            cfg.write_text(new, encoding="utf-8")
            changed.append(cfg.relative_to(appdir).as_posix())
    if changed:
        log.info("OGRE: PluginFolder in %s now names the bundled plugins (read from usr/)",
                 ", ".join(changed))
    return changed


def generate_pixbuf_cache(appdir: Path, bundle_libc: bool) -> None:
    """Auto-generate relocatable gdk-pixbuf loaders.cache when loaders exist.

    `GDK_PIXBUF_MODULEDIR` is set to an AppDir-RELATIVE path so the cache stores
    `"usr/lib/..."` entries; the bundle_libc AppRun rewrites them to the real mount
    path at launch (see `render_libc_apprun`).
    """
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
    # A non-empty cache from the package or an earlier run is kept.
    if cache_file.is_file() and cache_file.stat().st_size > 0:
        return

    rel_loaders = str(loaders_dir.relative_to(appdir))
    env = os.environ.copy()
    env["GDK_PIXBUF_MODULEDIR"] = rel_loaders

    if bundle_libc:
        loader = _find_bundled_loader(appdir)
        query_bins = [p for p in usr_lib.rglob("gdk-pixbuf-query-loaders") if p.is_file()]
        if loader and query_bins:
            # Run the bundled query tool through the bundled loader (cwd=AppDir, so the
            # relative search path resolves) because the host loader may be too old.
            lib_path = bundled_lib_path("")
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
    else:
        # Without bundle_libc a query tool runs on the host loader (same glibc). Debian keeps
        # it in usr/lib/<triplet>/gdk-pixbuf-2.0/, not in PATH, so up to v1.1.5 native builds
        # on Debian made no cache and the AppImage used the host's loaders: Xiphos' SVG
        # icons failed on a host without librsvg2-common. Since v1.1.6 the bundled tool
        # (with the bundled libraries) comes first, then the host's.
        tools = [p for p in usr_lib.rglob("gdk-pixbuf-query-loaders") if p.is_file() and os.access(p, os.X_OK)]
        host_tool = shutil.which("gdk-pixbuf-query-loaders")
        if host_tool:
            tools.append(Path(host_tool))
        tools.extend(Path(p) for p in sorted(glob.glob("/usr/lib/*-linux-gnu/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders")))
        env["LD_LIBRARY_PATH"] = ":".join(
            [str(appdir / d) for d in BUNDLED_LIB_DIRS] + ([env["LD_LIBRARY_PATH"]] if env.get("LD_LIBRARY_PATH") else []))
        for tool in tools:
            try:
                res = subprocess.run([str(tool)], cwd=str(appdir), env=env, capture_output=True, check=False)
            except OSError:
                continue
            if res.returncode == 0 and res.stdout and b"usr/lib" in res.stdout:
                cache_file.write_bytes(res.stdout)
                log.info("Generated gdk-pixbuf loaders.cache with %s", tool)
                break
        else:
            log.info("No gdk-pixbuf-query-loaders found: the AppImage uses the host's image loaders")


def _is_shell_script(path: Path) -> bool:
    """Return True if `path` already starts with `#!/bin/sh` (i.e. is one of our shims)."""
    try:
        with open(path, "rb") as fh:
            return fh.read(9) == b"#!/bin/sh"
    except OSError:
        return False


def _is_elf(path: Path) -> bool:
    """Return True if `path` starts with the ELF magic bytes."""
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def _rel_up(appdir: Path, directory: Path) -> str:
    """Return the `../..` path leading from `directory` back up to `appdir` (or `.`)."""
    depth = len(directory.relative_to(appdir).parts)
    return "/".join([".."] * depth) if depth > 0 else "."


def install_glycin_bwrap_shim(
    appdir: Path, bundle_libc: bool, extra_lib_dirs: Optional[Sequence[str]] = None
) -> None:
    """Install a /bin/sh `bwrap` shim under bundle_libc when glycin-loaders are bundled.

    glycin (GNOME's image loader, used by GTK4 apps such as Gthumb) sandboxes each
    loader with `bwrap ... /usr/libexec/glycin-loaders/<loader> ...`. Inside an
    AppImage that absolute path does not exist and the host bwrap would use the host
    glibc, so this shim ignores the sandbox options, maps the loader path into the
    AppDir, and runs it through the bundled ld-linux instead.
    """
    if not bundle_libc or not (appdir / "usr/libexec/glycin-loaders").is_dir():
        return
    # glycin finds bwrap through PATH, where AppRun puts usr/bin first.
    bwrap = appdir / "usr/bin/bwrap"
    if bwrap.is_file() and _is_shell_script(bwrap):
        return
    bwrap.parent.mkdir(parents=True, exist_ok=True)
    lib_path = bundled_lib_path("$HERE", extra_lib_dirs)
    bwrap.write_text(
        '#!/bin/sh\n'
        '# Generated by pydeb2ai: replace the bwrap sandbox for glycin loaders (see appdir.py).\n'
        'HERE="$(dirname "$(readlink -f "$0")")/../.."\n'
        'while [ $# -gt 0 ]; do\n'
        '  case "$1" in\n'
        '    /usr/libexec/glycin-loaders/*)\n'
        '      BIN="$HERE$1"\n'
        '      shift\n'
        + sh_find_loader("      ") +
        f'      LIB_PATH="{lib_path}"\n'
        '      exec "$LOADER" --library-path "$LIB_PATH" "$BIN" "$@"\n'
        '      ;;\n'
        '  esac\n'
        '  shift\n'
        'done\n'
        'echo "bwrap shim: no /usr/libexec/glycin-loaders/* command given" >&2\n'
        'exit 1\n',
        encoding="utf-8",
    )
    os.chmod(bwrap, 0o755)
    log.info("Installed glycin bwrap shim at usr/bin/bwrap")


# Debian/Ubuntu install GStreamer plugins in `usr/lib/<triplet>/gstreamer-1.0/` and the
# out-of-process plugin scanner in `usr/lib/<triplet>/gstreamer1.0/gstreamer-1.0/`.
_GST_PLUGIN_DIR_GLOB = "usr/lib/*/gstreamer-1.0"
_GST_SCANNER_GLOB = "usr/lib/*/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"


def _find_bundled_gstreamer(appdir: Path) -> Tuple[Optional[Path], Optional[Path]]:
    """Return (plugin dir, gst-plugin-scanner) bundled in `appdir`, each None when absent.

    A plugin dir only counts when it holds at least one `libgst*.so`: an empty dir left
    behind by a package must not redirect GStreamer away from the host plugins.
    """
    plugin_dir = next(
        (d for d in sorted(appdir.glob(_GST_PLUGIN_DIR_GLOB)) if d.is_dir() and any(d.glob("libgst*.so"))),
        None,
    )
    scanner = next(
        (p for p in sorted(appdir.glob(_GST_SCANNER_GLOB)) if p.is_file() or p.is_symlink()),
        None,
    )
    return plugin_dir, scanner


def gstreamer_env_defaults(appdir: Path, app_name: str) -> Dict[str, str]:
    """AppRun environment that pins GStreamer to the plugins bundled in `appdir`.

    Without it, a bundled (newer) libgstreamer reads the host's plugin dir and the host's
    `~/.cache/gstreamer-1.0` registry, mixing plugins built for two GStreamer releases.
    The registry goes to a per-app file so the host registry is never rewritten with
    AppImage mount paths. Returns {} when no bundled plugins exist.
    """
    plugin_dir, scanner = _find_bundled_gstreamer(appdir)
    if plugin_dir is None:
        return {}
    env = {
        "GST_PLUGIN_SYSTEM_PATH_1_0": f"$HERE/{plugin_dir.relative_to(appdir).as_posix()}",
        "GST_REGISTRY_1_0": f"/tmp/{app_name}-gst-registry.bin",
    }
    if scanner is not None:
        env["GST_PLUGIN_SCANNER_1_0"] = f"$HERE/{scanner.relative_to(appdir).as_posix()}"
    return env


def gtk4_env_defaults(appdir: Path) -> Dict[str, str]:
    """AppRun environment for a bundled GTK 4.20 or newer; {} when none is bundled.

    GTK 4.20 draws symbolic icons with its own SVG-to-render-node converter. Some
    third-party themes trip it: with elementary-xfce 0.21, icons such as user-home or
    the navigation arrows convert without error but draw blank (gthumb 4 and Foliate
    from Ubuntu resolute on trixie). `GDK_DISABLE=icon-nodes`, read by GDK in release
    builds, switches back to the pre-4.20 loader, which renders those themes and
    Adwaita alike. The library name encodes the version: libgtk-4.so.1.<minor*100>.<micro>.
    """
    newest = -1
    usr_lib = appdir / "usr/lib"
    if usr_lib.is_dir():
        for lib in usr_lib.glob("*/libgtk-4.so.1.*"):
            m = re.match(r"libgtk-4\.so\.1\.(\d+)", lib.name)
            if m:
                newest = max(newest, int(m.group(1)))
    # minor*100: GTK 4.20 is libgtk-4.so.1.2000.x.
    if newest >= 2000:
        return {"GDK_DISABLE": "icon-nodes"}
    return {}


def media_env_defaults(appdir: Path) -> Dict[str, str]:
    """AppRun environment for bundled MLT, frei0r, LADSPA and LV2 plugins; {} when none is bundled.

    MLT (the engine behind Kdenlive, Shotcut, Flowblade) loads its modules, profiles and
    presets from compiled-in `/usr` paths, and its frei0r/LADSPA modules read
    `FREI0R_PATH`/`LADSPA_PATH` or fall back to `/usr/lib/...`. Bundled under an AppImage
    they would be looked up on the host. Each variable is only set when the directory
    exists in the AppDir; a recipe's `env:` value wins (cli.py merges it on top).

    LV2 (v1.1.5): lilv reads `LV2_PATH` or its compiled-in `/usr/lib/lv2`. It turns each
    dir into a `file://` URI, so the dir must be absolute: EasyEffects aborted with
    "attempt to map invalid URI '././/lib/lv2/...'" after the automatic relocation.
    """
    env: Dict[str, str] = {}
    # MLT 7 modules live in usr/lib/<triplet>/mlt-7, its data (profiles, presets) in
    # usr/share/mlt-7.
    mlt_modules = next((d for d in sorted(appdir.glob("usr/lib/*/mlt-7")) if d.is_dir()), None)
    if mlt_modules is not None:
        env["MLT_REPOSITORY"] = f"$HERE/{mlt_modules.relative_to(appdir).as_posix()}"
        mlt_data = appdir / "usr/share/mlt-7"
        if mlt_data.is_dir():
            env["MLT_DATA"] = "$HERE/usr/share/mlt-7"
            if (mlt_data / "profiles").is_dir():
                env["MLT_PROFILES_PATH"] = "$HERE/usr/share/mlt-7/profiles"
            if (mlt_data / "presets").is_dir():
                env["MLT_PRESETS_PATH"] = "$HERE/usr/share/mlt-7/presets"
    for var, globs in (
        ("FREI0R_PATH", ("usr/lib/frei0r-1", "usr/lib/*/frei0r-1")),
        ("LADSPA_PATH", ("usr/lib/ladspa", "usr/lib/*/ladspa")),
        ("LV2_PATH", ("usr/lib/lv2", "usr/lib/*/lv2")),
    ):
        # A LADSPA/frei0r dir holds the .so files; an LV2 dir holds one <name>.lv2 bundle each.
        dirs = [d for g in globs for d in sorted(appdir.glob(g))
                if d.is_dir() and (any(d.glob("*.so")) or any(d.glob("*.lv2/manifest.ttl")))]
        if dirs:
            env[var] = ":".join(f"$HERE/{d.relative_to(appdir).as_posix()}" for d in dirs)
    return env


def install_gst_plugin_scanner_shim(
    appdir: Path, bundle_libc: bool, extra_lib_dirs: Optional[Sequence[str]] = None
) -> bool:
    """Wrap the bundled `gst-plugin-scanner` with an ld-linux shim under bundle_libc.

    GStreamer forks the scanner as a separate program to load each plugin safely. Started
    directly, it uses the host loader and the host's older libgstreamer, so every bundled
    plugin fails with errors such as "undefined symbol: gst_state_get_name" (seen when
    bundling Ubuntu resolute's GStreamer 1.28 on trixie's 1.26). Returns True when wrapped.
    """
    if not bundle_libc:
        return False
    _, scanner = _find_bundled_gstreamer(appdir)
    if scanner is None:
        return False
    rel = scanner.relative_to(appdir).as_posix()
    # Reuse the wrap_bins machinery; it skips the scanner if a recipe already wrapped it.
    return install_wrap_bins_shims(appdir, [rel], bundle_libc=True, extra_lib_dirs=extra_lib_dirs) > 0


def install_python3_libc_shim(
    appdir: Path, bundle_libc: bool, extra_lib_dirs: Optional[Sequence[str]] = None
) -> None:
    """Wrap bundled python3.<minor> under bundle_libc for multiprocessing.spawn compatibility.

    `multiprocessing` (spawn/forkserver) and `subprocess([sys.executable, ...])` exec
    the interpreter directly, bypassing AppRun. The real ELF moves to
    `usr/bin/python3.bin` and `usr/bin/python3` becomes an ld-linux shim whose
    `--argv0` keeps `sys.executable` pointing at the shim, so children are wrapped too.
    """
    if not bundle_libc:
        return
    usr_bin = appdir / "usr/bin"
    if not usr_bin.is_dir():
        return
    # usr/bin/python3 is normally a symlink to python3.<minor>; once it is a shell script, the
    # shim is already installed.
    py3_link = usr_bin / "python3"
    if py3_link.is_file() and not py3_link.is_symlink() and _is_shell_script(py3_link):
        return

    candidates = [
        p
        for p in usr_bin.iterdir()
        if p.is_file()
        and not p.is_symlink()
        and re.match(r"^python3\.\d+$", p.name)
    ]
    if not candidates:
        return
    # Pick the newest interpreter (python3.13 > python3.9) by Debian version order.
    bundled_py = sorted(candidates, key=lambda p: version_sort_key(p.name.replace("python", "")))[-1]
    py_bin = usr_bin / "python3.bin"
    # The real interpreter becomes python3.bin; python3 becomes the shim below.
    shutil.move(str(bundled_py), str(py_bin))
    if py3_link.exists() or py3_link.is_symlink():
        py3_link.unlink()

    py3_link.write_text(
        render_ld_shim(
            here_expr='$(dirname "$(dirname "$SELF_DIR")")',
            target_expr="$HERE/usr/bin/python3.bin",
            extra_lib_dirs=extra_lib_dirs,
            argv0_expr="$HERE/usr/bin/python3",
        ),
        encoding="utf-8",
    )
    os.chmod(py3_link, 0o755)
    # Keep the versioned name, pointing at the shim: apps that embed Python look for
    # `python3.<minor>` to set sys.executable (Blender searches its own bin dir, then
    # PATH). Without it Blender picked the host's `python` from an activated venv, whose
    # pyvenv.cfg made that venv sys.prefix, so the bundled numpy was not on sys.path.
    os.symlink("python3", str(bundled_py))
    log.info("Wrapped %s -> usr/bin/python3.bin with ld-linux --argv0 shim", bundled_py.name)


def install_qtwebengine_libc_shim(
    appdir: Path, bundle_libc: bool, extra_lib_dirs: Optional[Sequence[str]] = None
) -> None:
    """Wrap bundled QtWebEngineProcess under bundle_libc so it uses bundled ld-linux.

    Chromium's zygote launches `QtWebEngineProcess` by absolute path, so it would
    otherwise start under the host loader and crash on newer-glibc symbols.
    """
    if not bundle_libc:
        return
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return
    for qwe in sorted(usr_lib.rglob("QtWebEngineProcess")):
        if not qwe.is_file() or qwe.is_symlink() or _is_shell_script(qwe):
            continue
        # Same pattern as wrap_bins: real ELF to <name>.bin, a shell shim under the original
        # name.
        qwe_bin = qwe.with_name("QtWebEngineProcess.bin")
        shutil.move(str(qwe), str(qwe_bin))
        qwe.write_text(
            render_ld_shim(
                here_expr=f"$SELF_DIR/{_rel_up(appdir, qwe.parent)}",
                target_expr="$SELF_DIR/QtWebEngineProcess.bin",
                extra_lib_dirs=extra_lib_dirs,
            ),
            encoding="utf-8",
        )
        os.chmod(qwe, 0o755)
        log.info("Wrapped %s with ld-linux shim", qwe.relative_to(appdir))


# Where a bare wrap_bins: name is looked up (the same dirs AppRun puts on PATH).
_WRAP_BIN_SEARCH_DIRS = ("usr/bin", "usr/sbin", "usr/games", "bin", "sbin")
# An entry containing any of these is a glob pattern.
_WRAP_GLOB_CHARS = re.compile(r"[*?\[]")


def _locate_wrap_target(appdir: Path, entry: str) -> Optional[Path]:
    """Resolve a `wrap_bins:` entry (bare name or AppDir-relative path) inside `appdir`."""
    cleaned = entry.strip().lstrip("/")
    if not cleaned:
        return None
    # A path is taken as is; a bare name is searched in the bin dirs.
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
    quiet: bool = False,
) -> int:
    """Wrap declared helper ELF binaries with bundled `ld-linux --library-path` shims.

    Under `bundle_libc: true`, child processes spawned by the main app (for example
    `mpv`, `ffmpeg`, `gs`, or CLI helpers) are executed by the host kernel loader
    by default, which crashes against an older host glibc. Listing them in `wrap_bins:`
    moves each ELF binary to `<name>.bin` and replaces `<name>` with a pure POSIX
    `/bin/sh` wrapper pointing at the AppDir's bundled `ld-linux` and library paths
    (including detected private library directories such as `pulseaudio`).

    Skips gracefully when `bundle_libc` is False, when the target is missing (logs a
    warning), when it is a symlink leaving the AppDir (a symlink inside it wraps its
    target, v1.0.35), when `<name>.bin` already exists, or when it is
    already a script (e.g. a custom arg-filtering wrapper created in `script:`).
    An entry with glob characters (`usr/lib/*/gimp/3.0/plug-ins/*/*`, v1.0.36) wraps
    every ELF program it matches. Backups lose their execute bit: they are only ever
    run through ld-linux. `quiet` logs each wrapped file at DEBUG instead of INFO
    (auto-wrapping logs one summary line instead). Returns the number of binaries wrapped.
    """
    if not wrap_bins:
        return 0
    if not bundle_libc:
        # Without a bundled loader the host kernel already runs these binaries natively.
        log.warning("wrap_bins: ignored because bundle_libc is not enabled: %s", ", ".join(wrap_bins))
        return 0

    # Library search path for the shims: the standard dirs plus the app's private lib dirs.
    if extra_lib_dirs is None:
        extra_lib_dirs = detect_private_lib_dirs(appdir)

    wrapped = 0
    seen = set()
    appdir_resolved = appdir.resolve()
    targets: List[Tuple[str, Optional[Path], bool]] = []
    for raw_entry in wrap_bins:
        if _WRAP_GLOB_CHARS.search(raw_entry):
            # `usr/lib/*/gimp/3.0/plug-ins/*/*` (GIMP): every matching file, except
            # backups of already wrapped programs. Non-ELF matches (Python plug-ins)
            # are skipped below like any script.
            pattern = raw_entry.strip().lstrip("/")
            matches = [
                m for m in sorted(appdir.glob(pattern))
                if not _is_wrap_backup(m) and (m.is_file() or m.is_symlink())
            ] if pattern else []
            if not matches:
                log.warning("wrap_bins pattern matched nothing in AppDir (skipping): %s", raw_entry)
                continue
            log.info("wrap_bins: %s matched %d file(s)", raw_entry, len(matches))
            targets.extend((raw_entry, m, True) for m in matches)
        else:
            targets.append((raw_entry, _locate_wrap_target(appdir, raw_entry), False))

    # Each target: resolve symlinks, skip anything already wrapped or not ELF, then move the ELF
    # to <name>.bin and write the shim.
    for raw_entry, target, from_pattern in targets:
        if target is None:
            log.warning("wrap_bins entry not found in AppDir (skipping): %s", raw_entry)
            continue
        if target in seen:
            continue
        seen.add(target)

        if target.is_symlink():
            # `melt` -> `melt-7` (Kdenlive): wrap the real file the link points to, so
            # both names start through the bundled loader. Links leaving the AppDir
            # (or dangling) are skipped.
            link = target
            try:
                target = target.resolve(strict=True)
            except OSError:
                log.warning("wrap_bins entry is a dangling symlink (skipping): %s", raw_entry)
                continue
            if appdir_resolved not in target.parents:
                log.warning("wrap_bins entry points outside the AppDir (skipping): %s", raw_entry)
                continue
            log.info("wrap_bins: %s is a symlink, wrapping its target %s",
                     link.relative_to(appdir), target.relative_to(appdir_resolved))
            if target in seen:
                continue
            seen.add(target)
            appdir_for_target = appdir_resolved
        else:
            appdir_for_target = appdir
        if not target.is_file():
            log.debug("Skipping non-regular wrap_bins target: %s", target.relative_to(appdir_for_target))
            continue

        backup = target.with_name(f"{target.name}.bin")
        if backup.exists():
            log.debug("wrap_bins target already wrapped (%s exists): %s",
                      backup.name, target.relative_to(appdir_for_target))
            continue

        if not _is_elf(target):
            log.debug("Skipping non-ELF wrap_bins target (already a script?): %s",
                      target.relative_to(appdir_for_target))
            continue
        if from_pattern:
            # A pattern over a program's directory (`usr/lib/klayout/*`, v1.1.16) also
            # matches its shared libraries, which are often executable; a shim in place of
            # one makes the loader fail with "invalid ELF header". Only programs (with a
            # PT_INTERP) are wrapped from patterns.
            from .report import read_elf_info
            info = read_elf_info(target)
            if info is not None and not info.has_interp:
                log.debug("Skipping shared library or static program matched by wrap_bins pattern: %s",
                          target.relative_to(appdir_for_target))
                continue

        shutil.move(str(target), str(backup))
        # The backup is only ever started as `ld-linux <backup>`, which needs no
        # execute bit. Dropping it keeps programs that pick "the executable named
        # like the directory" from running the backup directly: GIMP takes the first
        # executable `plug-ins/<name>/<name>[.ext]` it finds, `<name>.bin` included,
        # and the kernel would start that with the host loader (v1.0.36).
        os.chmod(backup, stat.S_IMODE(backup.stat().st_mode) & ~0o111)
        # The shim finds the AppDir from its own location, so it works wherever the AppImage is
        # mounted; argv0 keeps the program's own name in argv[0].
        wrapper = render_ld_shim(
            here_expr=f'$(cd "$SELF_DIR/{_rel_up(appdir_for_target, target.parent)}" && pwd)',
            target_expr=f"$SELF_DIR/{backup.name}",
            extra_lib_dirs=extra_lib_dirs,
            argv0_expr="$0",
        )
        target.write_text(wrapper, encoding="utf-8")
        os.chmod(target, 0o755)
        # Pattern matches are summed up in one line ("matched N file(s)") instead.
        log.log(logging.DEBUG if quiet or from_pattern else logging.INFO, "Wrapped %s -> %s with ld-linux shim",
                target.relative_to(appdir_for_target), backup.name)
        wrapped += 1
    return wrapped


def _desktop_exec_target(appdir: Path) -> Optional[Path]:
    """Return the AppDir file the root .desktop `Exec=` starts (AppRun's entrypoint).

    Mirrors AppRun's own parsing: field codes are ignored and leading `env` plus its
    `NAME=VALUE` words are skipped, so `Exec=env GDK_BACKEND=x11 audacity %F` gives
    `usr/bin/audacity`. Returns the resolved path, or None when it is not in the AppDir.
    """
    for desktop in sorted(appdir.glob("*.desktop")):
        try:
            text = desktop.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"^Exec=(.*)$", text, re.MULTILINE)
        if not m:
            continue
        # Drop field codes such as %F/%U and skip an `env NAME=VALUE ...` prefix.
        words = [w for w in m.group(1).split() if not w.startswith("%")]
        if words and os.path.basename(words[0]) == "env":
            words = words[1:]
            while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
                words = words[1:]
        if not words:
            return None
        target = _locate_wrap_target(appdir, os.path.basename(words[0]))
        if target is None:
            return None
        try:
            return target.resolve(strict=True)
        except OSError:
            return None
    return None


def auto_wrap_path_bins(
    appdir: Path,
    bundle_libc: bool,
    extra_lib_dirs: Optional[Sequence[str]] = None,
) -> List[str]:
    """Wrap every dynamically linked program in the AppDir's bin dirs (bundle_libc only).

    AppRun starts the app through the bundled loader, but anything the app then runs
    by name goes through PATH (`$HERE/usr/bin` first) and the kernel starts it with
    the HOST loader and glibc. Kdenlive runs `melt`, `kdenlive_render`, `ffprobe`,
    `mediainfo` and `update-mime-database` this way; before v1.0.35 each had to be
    listed in `wrap_bins:` (`update-mime-database` failed with "libxml2.so.16: cannot
    open shared object file"). This wraps all of them, in usr/bin, usr/sbin,
    usr/games, bin and sbin, except:
      * AppRun's own entrypoint (the `Exec=` program), which AppRun already starts
        through the loader and which must stay an ELF file for it;
      * symlinks (their targets are wrapped), scripts and existing shims;
      * static executables and shared libraries (no `PT_INTERP`), which ld-linux
        cannot run as programs.
    Recipes opt out with `auto_wrap_bins: false`. Returns the wrapped paths.
    """
    if not bundle_libc:
        return []
    from .report import read_elf_info

    # The Exec= program must stay ELF: AppRun starts it through the loader itself.
    main_target = _desktop_exec_target(appdir)
    candidates: List[str] = []
    for rel_dir in _WRAP_BIN_SEARCH_DIRS:
        bin_dir = appdir / rel_dir
        if not bin_dir.is_dir() or bin_dir.is_symlink():
            continue
        for p in sorted(bin_dir.iterdir()):
            if p.is_symlink() or not p.is_file() or _is_wrap_backup(p):
                continue
            if main_target is not None and p.resolve() == main_target:
                continue
            # Already wrapped (by wrap_bins: or the recipe).
            if p.with_name(f"{p.name}.bin").exists():
                continue
            info = read_elf_info(p)
            if info is None or not info.has_interp:
                continue
            candidates.append(p.relative_to(appdir).as_posix())
    if not candidates:
        return []
    install_wrap_bins_shims(appdir, candidates, bundle_libc=True, extra_lib_dirs=extra_lib_dirs, quiet=True)
    shown = ", ".join(os.path.basename(c) for c in candidates[:12])
    more = f" (+{len(candidates) - 12} more)" if len(candidates) > 12 else ""
    log.info("Auto-wrapped %d helper program(s) with ld-linux shims: %s%s", len(candidates), shown, more)
    return candidates


def auto_wrap_named_helpers(
    appdir: Path,
    bundle_libc: bool,
    extra_lib_dirs: Optional[Sequence[str]] = None,
) -> List[str]:
    """Wrap programs outside the bin dirs that another bundled file names (bundle_libc only).

    A library or the app that names a program (`kioworker` in libKF6KIOCore,
    `gio-launch-desktop` in libgio, `dconf-service` in libdconf, OBS's `obs-ffmpeg-mux`)
    usually starts it by its full path, bypassing AppRun, so the kernel would run it
    with the HOST loader and glibc. Before v1.0.47 the build report only warned about
    these and recipes listed them in `wrap_bins:` (Inkscape, Blender, OBS); Kdenlive
    v1.0.45 still warned about six. Programs found only by scanning a directory (GIMP's
    plug-ins) are not named anywhere and still need `wrap_bins:`. Build-time tools and
    `gst-ptp-helper` are left alone, as in the report. Recipes opt out with
    `auto_wrap_bins: false`. Returns the wrapped paths.
    """
    if not bundle_libc:
        return []
    from .report import named_helpers_to_wrap, unwrapped_helpers

    # Same selection as the build report's WARNING, so the report has nothing left to warn
    # about.
    named = named_helpers_to_wrap(appdir, unwrapped_helpers(appdir))
    if not named:
        return []
    install_wrap_bins_shims(appdir, named, bundle_libc=True, extra_lib_dirs=extra_lib_dirs, quiet=True)
    shown = ", ".join(named[:12])
    more = f" (+{len(named) - 12} more)" if len(named) > 12 else ""
    log.info("Auto-wrapped %d helper program(s) named by bundled binaries: %s%s", len(named), shown, more)
    return named


# WebKitGTK API versions whose helper programs live in usr/lib/<triplet>/<dir>/.
_WEBKITGTK_DIRS = ("webkitgtk-6.0", "webkit2gtk-4.1", "webkit2gtk-4.0")
_WEBKIT_HELPERS = ("WebKitWebProcess", "WebKitNetworkProcess", "WebKitGPUProcess")


def relocate_webkitgtk(appdir: Path) -> List[str]:
    """Point a bundled WebKitGTK at its own helper processes; return the helpers found.

    Release builds of WebKitGTK start `WebKitWebProcess`/`WebKitNetworkProcess` only
    from the compiled-in PKGLIBEXECDIR, e.g. `/usr/lib/x86_64-linux-gnu/webkitgtk-6.0`
    (`WEBKIT_EXEC_PATH` is honoured in developer builds only), so a bundled WebKit
    on a host without it aborts with "Failed to spawn child process
    .../WebKitNetworkProcess (No such file or directory)" (Foliate, Ubuntu resolute).

    Only that directory prefix is rewritten, to the same-length `././/lib/...`, inside
    the libwebkit*gtk libraries; the injected-bundle path below it moves along. The
    relative path resolves against `$HERE/usr`, so callers must make AppRun
    `cd "$HERE/usr"` whenever this returns helpers. Every other `/usr` string in the
    library (fonts, xdg-dbus-proxy, bwrap, ...) is left alone.
    """
    helpers: List[str] = []
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return helpers
    for triplet_dir in sorted(p for p in usr_lib.iterdir() if p.is_dir() and not p.is_symlink()):
        for name in _WEBKITGTK_DIRS:
            helper_dir = triplet_dir / name
            found = [
                helper_dir / h for h in _WEBKIT_HELPERS
                if (helper_dir / h).is_file() and not (helper_dir / h).is_symlink()
            ]
            if not found:
                continue
            # '/usr' -> '././' keeps the string length, so offsets inside the library stay
            # valid.
            prefix = f"/usr/lib/{triplet_dir.name}/{name}".encode()
            relocated = b"././" + prefix[len(b"/usr"):]
            patched_libs = []
            for lib in sorted(triplet_dir.glob("libwebkit*gtk-*.so*")):
                if not lib.is_file() or lib.is_symlink():
                    continue
                data = lib.read_bytes()
                if prefix in data:
                    lib.write_bytes(data.replace(prefix, relocated))
                    patched_libs.append(lib.name)
                elif relocated in data:
                    # Already relocated (re-run on the same AppDir): still report it.
                    patched_libs.append(lib.name)
            if not patched_libs:
                log.warning("Bundled %s helpers found but no libwebkit library references %s",
                            name, prefix.decode())
                continue
            log.info("WebKitGTK: relocated %s -> %s in %s", prefix.decode(), relocated.decode(),
                     ", ".join(patched_libs))
            helpers.extend(h.relative_to(appdir).as_posix() for h in found)
    return helpers


# KDE Frameworks helper dirs (`usr/lib/<triplet>/libexec/kf6`, `.../kf5`).
_KF_LIBEXEC_DIRS = ("kf6", "kf5")


def link_kf_kioexec(appdir: Path) -> List[str]:
    """Link a bundled KIO's `kioexec` into every directory Qt may see as the app's own;
    return the links made (AppDir-relative).

    KIO starts `kioexec` (to open a remote file in an app that only takes local
    files) from `QCoreApplication::applicationDirPath()` and otherwise only from the
    compiled-in `/usr/lib/<triplet>/libexec/kf6`, so a bundled KDE app ran the host's
    copy, or nothing on a host without KDE. The app's directory is usr/bin, or under
    `bundle_libc` the directory of the bundled loader: the same directories that get
    a Qt6 `qt.conf` (`qt6_conf_dirs`). The wrapper shims resolve their own path with
    `readlink -f`, so a symlink works for wrapped and native helpers alike.

    The other KDE helpers need no link: KIO finds `kioworker` next to the bundled
    libKF6KIOCore by itself, and `kconf_update`, `purposeprocess` (Purpose plugins
    packaged as QML only; the Share menus of Okular and Kate run their plugins
    in-process) and drkonqi are only ever looked up at the host path.
    """
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return []
    target = None
    for triplet_dir in sorted(p for p in usr_lib.iterdir() if p.is_dir() and not p.is_symlink()):
        for kf in _KF_LIBEXEC_DIRS:
            candidate = triplet_dir / "libexec" / kf / "kioexec"
            if candidate.is_file():
                target = candidate
                break
        if target is not None:
            break
    if target is None:
        return []
    root = appdir.resolve()
    target = target.resolve()
    linked: List[str] = []
    for app_dir in qt6_conf_dirs(appdir):
        app_dir.mkdir(parents=True, exist_ok=True)
        app_dir = app_dir.resolve()
        link = app_dir / "kioexec"
        if link.exists() or link.is_symlink():
            continue
        link.symlink_to(os.path.relpath(target, app_dir))
        linked.append(link.relative_to(root).as_posix())
    if linked:
        log.info("KIO: linked %s into %s (KIO starts it from the app's own directory)",
                 target.relative_to(root).as_posix(), ", ".join(str(Path(l).parent) for l in linked))
    return linked


# What Debian's `openssl` package puts in /usr/lib/ssl (OpenSSL's OPENSSLDIR): links into
# the host's /etc/ssl, so the system's CA store and configuration are used.
_OPENSSL_DIR_LINKS = (
    ("certs", "/etc/ssl/certs"),
    ("cert.pem", "/etc/ssl/certs/ca-certificates.crt"),
    ("openssl.cnf", "/etc/ssl/openssl.cnf"),
    ("private", "/etc/ssl/private"),
)


def link_openssl_dir(appdir: Path) -> List[str]:
    """Give a bundled OpenSSL the host's CA store; return the links made (v1.1.1).

    libcrypto finds certificates in its compiled-in OPENSSLDIR, `/usr/lib/ssl`, which
    after `binpatch` is `././lib/ssl`, so `usr/lib/ssl` inside the AppDir. Debian's
    `openssl` package fills that directory with links to `/etc/ssl`, but `libssl3t64`
    alone does not depend on it: the Links2 AppImage had no `usr/lib/ssl` and asked
    "doesn't have a valid certificate" for every HTTPS site. Missing links are added
    whenever a libcrypto is bundled; entries that exist are left alone.
    """
    usr_lib = appdir / "usr/lib"
    if not usr_lib.is_dir():
        return []
    if not any(p.name.startswith("libcrypto.so.") for p in usr_lib.rglob("libcrypto.so.*")):
        return []
    ssl_dir = usr_lib / "ssl"
    ssl_dir.mkdir(exist_ok=True)
    made: List[str] = []
    for name, target in _OPENSSL_DIR_LINKS:
        link = ssl_dir / name
        if link.exists() or link.is_symlink():
            continue
        link.symlink_to(target)
        made.append(f"usr/lib/ssl/{name}")
    if made:
        log.info("OpenSSL: linked %s to the host's /etc/ssl (CA certificates and openssl.cnf)",
                 ", ".join(Path(m).name for m in made))
    return made


def _bundled_java_home(appdir: Path) -> Optional[Path]:
    """The bundled Java runtime's home in usr/lib/jvm: `default-java` first, else the newest."""
    jvm = appdir / "usr/lib/jvm"
    if not jvm.is_dir():
        return None
    homes = [jvm / "default-java"] + sorted(
        (p for p in jvm.iterdir() if p.name != "default-java"),
        key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)[:1]] or [0], reverse=True)
    root = appdir.resolve()
    for home in homes:
        java = home / "bin/java"
        try:
            if java.is_file() and root in java.resolve().parents:
                return home
        except OSError:
            continue
    return None


def _relativize_java_etc_links(appdir: Path, home: Path) -> List[str]:
    """Point the runtime's links to its bundled /etc/java-* files inside the AppDir (v1.1.14).

    Debian's JRE keeps its configuration in /etc/java-<N>-openjdk and links it from
    `<home>/conf` (`conf/security/java.security -> /etc/java-25-openjdk/security/...`):
    on a host without that JRE, Jaxe stopped with "Error loading java.security file".
    Only links whose target the AppDir has are changed; others (the CA store in
    /etc/ssl/certs/java) stay the host's.
    """
    root = appdir.resolve()
    changed: List[str] = []
    for link in sorted(home.resolve().rglob("*")):
        if not link.is_symlink():
            continue
        try:
            target = os.readlink(link)
        except OSError:
            continue
        if not target.startswith("/etc/java"):
            continue
        inside = root / target.lstrip("/")
        if not (inside.exists() or inside.is_symlink()):
            continue
        link.unlink()
        link.symlink_to(os.path.relpath(inside, link.parent))
        changed.append(link.relative_to(root).as_posix())
    if changed:
        log.info("Java: %d runtime config link(s) now point at the bundled /etc/java files", len(changed))
    return changed


# JNA's own directory name for each Debian triplet (com/sun/jna/<name>/libjnidispatch.so).
_JNA_PLATFORM_DIRS = {"x86_64-linux-gnu": "linux-x86-64", "aarch64-linux-gnu": "linux-aarch64",
                      "i386-linux-gnu": "linux-x86", "arm-linux-gnueabihf": "linux-arm"}


def add_jna_dispatch_to_jars(appdir: Path) -> List[str]:
    """Put the bundled `libjnidispatch` into Debian's JNA jars (v1.1.25); return the jars changed.

    Debian's JNA loads its native part only from the fixed host paths
    `/usr/lib/jni` and `/usr/lib/<triplet>/jni` (it ignores `jna.boot.library.path`),
    then from the class path, where upstream jars carry
    `com/sun/jna/<platform>/libjnidispatch.so` and Debian's do not. On a host
    without libjna-jni every JNA call failed (Xperia Flashtool: "Libusb not
    found"). Each real `usr/share/java/jna*.jar` that has `com/sun/jna/Native.class`
    and no such entry gets the bundled `libjnidispatch.system.so` added, which
    JNA extracts to a temp file and loads.
    """
    changed: List[str] = []
    for jar in sorted(appdir.glob("usr/share/java/jna*.jar")):
        if jar.is_symlink() or not jar.is_file():
            continue
        try:
            with zipfile.ZipFile(jar) as z:
                names = set(z.namelist())
        except (OSError, zipfile.BadZipFile):
            continue
        if "com/sun/jna/Native.class" not in names:
            continue
        adds = []
        for triplet, plat in _JNA_PLATFORM_DIRS.items():
            entry = f"com/sun/jna/{plat}/libjnidispatch.so"
            lib = appdir / "usr/lib" / triplet / "jni/libjnidispatch.system.so"
            if entry not in names and lib.is_file():
                adds.append((lib, entry))
        if not adds:
            continue
        with zipfile.ZipFile(jar, "a", compression=zipfile.ZIP_DEFLATED) as z:
            for lib, entry in adds:
                z.write(lib.resolve(), entry)
        changed.append(jar.relative_to(appdir).as_posix())
    if changed:
        log.info("JNA: added the bundled libjnidispatch to %s (Debian's JNA only looks in /usr/lib/jni)",
                 ", ".join(Path(c).name for c in changed))
    return changed


def link_java_runtime(appdir: Path) -> List[str]:
    """Make the bundled Java runtime's programs reachable as usr/bin/<name>; return the links (v1.1.14).

    Debian makes /usr/bin/java with update-alternatives in the JRE's postinst, which
    never runs for a bundle, so launchers that run `java` from PATH (Jaxe: "exec:
    java: not found") found no Java on a host without one. Each program in the
    bundled runtime's bin/ that usr/bin lacks gets a relative link; the runtime's own
    wrapper finds its home through `readlink -f`.
    """
    home = _bundled_java_home(appdir)
    if home is None:
        return []
    _relativize_java_etc_links(appdir, home)
    usr_bin = appdir / "usr/bin"
    usr_bin.mkdir(parents=True, exist_ok=True)
    made: List[str] = []
    for prog in sorted((home / "bin").iterdir()):
        if prog.name.endswith(".bin") or not prog.is_file():
            continue
        link = usr_bin / prog.name
        if link.exists() or link.is_symlink():
            continue
        link.symlink_to(os.path.relpath(prog, usr_bin))
        made.append(f"usr/bin/{prog.name}")
    if made:
        log.info("Java: linked the bundled runtime's %s into usr/bin (%s)",
                 ", ".join(Path(m).name for m in made), home.name)
    return made


# Debian's java-wrappers (find_java_runtime, run_java), which Java launchers source:
# sourced shell fragments without a `#!` line that name /usr/lib/jvm and
# /usr/lib/java-wrappers by absolute path.
_JAVA_WRAPPERS_DIR = "usr/lib/java-wrappers"


_JVM_ALT_RE = re.compile(rb"^__jvm_alt=.*$", re.MULTILINE)


def _prefer_bundled_jvm(appdir: Path, data: bytes) -> bytes:
    """Make jvm-list.sh's `__jvm_alt` the bundled runtime (v1.1.15).

    java-wrappers takes the runtime the host's alternatives system names
    (`readlink /etc/alternatives/java`) when the launcher's list holds it, tested with
    `fgrep "$__jvm_alt"`. On a host without Java that is empty, `fgrep ""` matches
    every list, and find_java_runtime set an empty JAVA_HOME: JabRef and PLM stopped
    with "No java runtime was found". With the bundled runtime's directory name the
    test picks it whenever the launcher accepts its version.
    """
    home = _bundled_java_home(appdir)
    if home is None:
        return data
    try:
        name = home.resolve().name
    except OSError:
        return data
    m = _JVM_ALT_RE.search(data)
    if not m or b"pydeb2ai" in m.group():
        return data
    line = (b'__jvm_alt="${_pydeb2ai_usr}/lib/jvm/' + name.encode() +
            b'"  # pydeb2ai: the bundled runtime, not the host\'s alternative')
    return data[:m.start()] + line + data[m.end():]


def link_bundled_java(appdir: Path) -> Optional[str]:
    """usr/bin/java -> the bundled JRE's bin/java when no package installs one (v1.1.19).

    Debian's usr/bin/java is an update-alternatives link that no .deb ships, so a
    launcher running `/usr/bin/java` (DavMail's davmail-server) found no Java in the
    AppImage. Returns the link target, or None.
    """
    link = appdir / "usr/bin/java"
    if link.exists() or link.is_symlink():
        return None
    javas = sorted(p for p in (appdir / "usr/lib/jvm").glob("*/bin/java") if p.is_file())
    if not javas:
        return None
    target = os.path.relpath(javas[0], link.parent)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    log.info("Linked usr/bin/java -> %s (the bundled Java runtime)", target)
    return target


def relocate_java_wrappers(appdir: Path) -> List[str]:
    """Point the bundled java-wrappers at the AppDir; return the files changed (v1.1.14).

    BaseX's launcher (made relative by binpatch) sources java-wrappers.sh, which sources
    `/usr/lib/java-wrappers/jvm-list.sh` and looks for runtimes in /usr/lib/jvm: on a
    host without java-wrappers the launcher stopped ("cannot open
    /usr/lib/java-wrappers/jvm-list.sh"). Their /usr paths become `${_pydeb2ai_usr}`,
    like a binpatched shell script's; the sourced fragments read it from PYDEB2AI_USR,
    or from the launcher's own usr/ (they run with the launcher's `$0`).
    """
    base = appdir / _JAVA_WRAPPERS_DIR
    if not base.is_dir():
        return []
    root = appdir.resolve()
    changed: List[str] = []
    seen: Set[Path] = set()
    for entry in sorted(base.iterdir()):
        # Debian's files are links into usr/share/java-wrappers.
        try:
            path = entry.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if path in seen or not path.is_file() or root not in path.parents:
            continue
        seen.add(path)
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b"/usr" not in data or b"\0" in data[:4096]:
            continue
        if b"# pydeb2ai: this AppImage's usr/" in data:
            continue  # already relocated (v1.1.15: a second run patched the marker line)
        if is_shell_script(data):
            new = binpatch_shell_script(data, path.relative_to(appdir).as_posix(), appdir)
        else:
            # A sourced fragment: patched as if it were a script in usr/bin, whose `$0` it shares.
            fake = b"#!/bin/sh\n"
            new = binpatch_shell_script(fake + data, "usr/bin/" + path.name, appdir)
            new = new[len(fake):] if new != fake + data else data
        if path.name == "jvm-list.sh":
            new = _prefer_bundled_jvm(appdir, new)
        if new != data:
            path.write_bytes(new)
            changed.append(path.relative_to(root).as_posix())
    if changed:
        write_stable_usr_marker(appdir)
        log.info("java-wrappers: /usr paths now point inside the AppImage (%s)",
                 ", ".join(Path(c).name for c in changed))
    return changed


def _manifest_fold(line: str) -> str:
    """Fold one manifest line into 72-byte lines with a leading space (JAR spec)."""
    raw = line.encode("utf-8")
    parts = [raw[:72]]
    raw = raw[72:]
    while raw:
        parts.append(b" " + raw[:71])
        raw = raw[71:]
    return "\r\n".join(p.decode("utf-8", "replace") for p in parts)


def relativize_jar_class_paths(appdir: Path) -> List[str]:
    """Make the `Class-Path:` of bundled jars relative; return the jars changed (v1.1.15).

    Debian's jars name the jars they need by absolute path (jaxb-runtime.jar:
    `Class-Path: /usr/share/java/jaxb-core.jar ...`). Java resolves them on the host,
    so on a host without those packages JabRef stopped with "NoClassDefFoundError:
    javax/xml/bind/JAXBException" and PLM with a missing class. Each /usr entry
    becomes a path relative to the jar's own directory (`jaxb-core.jar`), which Java
    resolves next to the jar inside the AppImage. Only the manifest changes; the other
    entries are copied as they are.
    """
    import zipfile
    root = appdir.resolve()
    changed: List[str] = []
    for base in ("usr/share/java", "usr/share", "usr/lib"):
        d = appdir / base
        if not d.is_dir():
            continue
        for jar in sorted(d.rglob("*.jar")):
            if jar.is_symlink() or not jar.is_file():
                continue
            rel = jar.relative_to(appdir).as_posix()
            if rel in changed:
                continue
            try:
                with zipfile.ZipFile(jar) as zf:
                    try:
                        text = zf.read("META-INF/MANIFEST.MF").decode("utf-8")
                    except KeyError:
                        continue
                    lines = re.sub(r"\r?\n ", "", text).splitlines()
                    out: List[str] = []
                    hit = False
                    for line in lines:
                        if line.startswith("Class-Path:") and "/usr/" in line:
                            entries = line[len("Class-Path:"):].split()
                            new_entries = [
                                os.path.relpath(e.lstrip("/"), jar.parent.relative_to(appdir).as_posix())
                                if e.startswith("/usr/") else e for e in entries]
                            line = "Class-Path: " + " ".join(new_entries)
                            hit = True
                        out.append(line)
                    if not hit:
                        continue
                    manifest = "\r\n".join(_manifest_fold(l) if l else l for l in out)
                    if not manifest.endswith("\r\n"):
                        manifest += "\r\n"
                    tmp = jar.with_name(jar.name + ".pydeb2ai-tmp")
                    with zipfile.ZipFile(tmp, "w") as new_zf:
                        for info in zf.infolist():
                            data = zf.read(info.filename)
                            if info.filename == "META-INF/MANIFEST.MF":
                                data = manifest.encode("utf-8")
                            new_zf.writestr(info, data)
            except (OSError, zipfile.BadZipFile, UnicodeDecodeError, ValueError):
                continue
            mode = jar.stat().st_mode
            os.replace(tmp, jar)
            os.chmod(jar, stat.S_IMODE(mode))
            changed.append(rel)
    if changed:
        log.info("Java: %d bundled jar(s) name their Class-Path jars relatively now (were /usr paths)",
                 len(changed))
    return changed


_JAR_LAUNCHER = """#!/bin/sh
# Generated by pydeb2ai: Debian starts this executable jar through binfmt (jarwrapper),
# which a host without Java lacks.
exec java -jar "$(dirname "$(readlink -f "$0")")/{rel}" "$@"
"""


def install_jar_launchers(appdir: Path) -> List[str]:
    """Replace program links to executable jars with `java -jar` launchers (v1.1.15).

    TerrainTool's usr/bin/terraintool links to ../share/terraintool/terraintool.jar;
    Debian runs such jars through binfmt_misc (jarwrapper), and the AppImage stopped
    with "invalid ELF header". The link becomes a script that runs the jar with the
    `java` on PATH (the bundled runtime's link, `link_java_runtime`).
    """
    made: List[str] = []
    root = appdir.resolve()
    for sub in ("usr/bin", "usr/games"):
        d = appdir / sub
        if not d.is_dir():
            continue
        for prog in sorted(d.iterdir()):
            if not prog.is_symlink():
                continue
            try:
                target = prog.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if target.suffix != ".jar" or root not in target.parents:
                continue
            rel = os.path.relpath(target, prog.parent.resolve())
            prog.unlink()
            prog.write_text(_JAR_LAUNCHER.format(rel=rel), encoding="utf-8")
            prog.chmod(0o755)
            made.append(prog.relative_to(appdir).as_posix())
    if made:
        log.info("Java: %s start their executable jar with java -jar", ", ".join(made))
    return made


def relocate_openmw_config(appdir: Path) -> List[str]:
    """Give OpenMW its config next to its executable; return the files written (v1.1.14).

    OpenMW and OpenMW-CS read a "global" config from /etc/openmw (openmw-data), a
    path built in code that binpatch cannot reach: on a host without OpenMW, OpenMW-CS
    stopped with "No default settings file found". They read a "local" config first,
    from their executable's directory, so the files are copied to each directory the
    program may run from (usr/bin and the bundled loaders' directories, see
    `qt6_conf_dirs`), with openmw.cfg's /usr paths made relative to it (`?local?`).
    """
    src = appdir / "etc/openmw"
    if not (src / "openmw.cfg").is_file():
        return []
    usr = (appdir / "usr").resolve()
    written: List[str] = []
    for exe_dir in qt6_conf_dirs(appdir):
        exe_dir.mkdir(parents=True, exist_ok=True)
        rel = os.path.relpath(usr, exe_dir.resolve())
        for f in sorted(src.iterdir()):
            dest = exe_dir / f.name
            if not f.is_file() or dest.exists() or dest.is_symlink():
                continue
            if f.name == "openmw.cfg":
                text = f.read_text(encoding="utf-8", errors="surrogateescape")
                text = re.sub(r"^([A-Za-z-]+=\"?)/usr/", lambda m: f"{m.group(1)}?local?{rel}/", text, flags=re.M)
                dest.write_text(text, encoding="utf-8", errors="surrogateescape")
            else:
                shutil.copy2(f, dest)
            written.append(os.path.relpath(dest.resolve(), appdir.resolve()))
    if written:
        log.info("OpenMW: its /etc/openmw config is now read from next to the program (%d files)", len(written))
    return written


# Debian's matplotlib (python3-matplotlib) keeps its data in /usr/share/matplotlib/mpl-data
# and is patched to fall back to that path when no mpl-data dir sits next to the module.
_MPL_DATA_RETURN_RE = re.compile(r"^(?P<indent>[ \t]+)return '/usr/share/matplotlib/mpl-data'[ \t]*$", re.M)


def relocate_matplotlib_data(appdir: Path) -> List[str]:
    """Point a bundled Debian matplotlib at its data in the AppDir; return the files changed (v1.1.12).

    Pitivi and Graphs stopped with "No such file or directory:
    '/usr/share/matplotlib/mpl-data/matplotlibrc'": `get_data_path()` returns that
    absolute path. It is rewritten to the same dir found from the module's own location,
    so it works wherever the AppImage is mounted. (Debian also reads matplotlibrc only
    from /etc; AppRun sets MATPLOTLIBRC for that.)
    """
    data_dir = appdir / "usr/share/matplotlib/mpl-data"
    if not data_dir.is_dir():
        return []
    changed: List[str] = []
    for init in sorted(appdir.glob("usr/lib/python3*/*-packages/matplotlib/__init__.py")):
        if not init.is_file() or init.is_symlink():
            continue
        text = init.read_text(encoding="utf-8", errors="surrogateescape")
        rel = os.path.relpath(data_dir, init.parent)
        new, n = _MPL_DATA_RETURN_RE.subn(
            lambda m: (f"{m.group('indent')}return os.path.normpath(os.path.join("
                       f"os.path.dirname(os.path.realpath(__file__)), {rel!r}))"), text)
        if n:
            init.write_text(new, encoding="utf-8", errors="surrogateescape")
            changed.append(init.relative_to(appdir).as_posix())
    if changed:
        log.info("matplotlib: its data dir is now found inside the AppImage (%s)", ", ".join(changed))
    return changed


# A quoted /usr/share/<x> or /usr/lib/<x> path in Python code, a trailing slash allowed
# (Mugshot's '/usr/share/mugshot/', pyfiglet's '/usr/share/figlet/').
# A string token's quotes, triple ones too (v1.1.20, IDJC's
# `sys.path.insert(0, """/usr/lib/idjc/site-packages""")`).
_PY_QUOTE = '(?P<q>"""|\'\'\'|["\'])'
# A whole Python string token that is one /usr data path (`r`/`u` prefixes allowed;
# bytes and f-strings are left alone). Matched against tokens, never raw text, so a
# path inside a longer string or after a prefix letter stays as it is (v1.1.15).
_PY_USR_DATA_LITERAL_RE = re.compile(
    r"""(?P<prefix>[rRuU]?)""" + _PY_QUOTE + r"""(?P<path>/usr/(?:share|lib)/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*/?)(?P=q)\Z""")
# v1.1.25 (Inkcut): a /usr data path with a `%s` or `{}` placeholder in its last parts,
# `"/usr/share/icons/silk/16x16/%s.png" % name`.
_PY_USR_FORMAT_LITERAL_RE = re.compile(
    r"""(?P<prefix>[rRuU]?)""" + _PY_QUOTE
    + r"""(?P<path>(?P<dir>/usr/(?:share|lib)/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*)"""
    r"""/[A-Za-z0-9._+-]*(?:%[sd]|\{[A-Za-z0-9_]*\})[A-Za-z0-9._+%{}/-]*)(?P=q)\Z""")
# Icon themes every desktop has: a format path into them stays the host's.
_PY_HOST_ICON_THEMES = frozenset({"hicolor", "Adwaita", "gnome", "breeze", "breeze-dark",
                                  "locolor", "HighContrast", "oxygen", "Yaru", "elementary"})
# A bare data root (Hamster's `DATA_DIR = "/usr/share"`, v1.1.18).
_PY_BARE_USR_SHARE_LITERAL_RE = re.compile(r"""(?P<prefix>[rRuU]?)""" + _PY_QUOTE + r"""(?P<path>/usr/share/?)(?P=q)\Z""")
# A quoted plain name, a candidate for the app's own usr/share/<name> dir.
_PY_NAME_LITERAL_RE = re.compile(r"""["']([A-Za-z0-9][A-Za-z0-9._+-]{2,})["']""")


# `os.path.join("/", "usr", "share", ...)` (Bookletimposer, v1.1.18): the path in parts.
_PY_SPLIT_USR_JOIN_RE = re.compile(r"""os\.path\.join\(\s*(["'])/\1\s*,\s*(["'])usr\2\s*,""")


def _relocate_split_usr_join(text: str, usr_up: str, appdir: Path) -> str:
    """Point `os.path.join("/", "usr", ...)` at the AppDir's usr/ in a file that names its data dir."""
    if not _PY_SPLIT_USR_JOIN_RE.search(text):
        return text
    if not any((appdir / "usr/share" / m.group(1)).is_dir()
               and f"share/{m.group(1)}" not in _PY_HOST_SHARED_DIRS
               for m in _PY_NAME_LITERAL_RE.finditer(text)):
        return text
    usr = ('__import__("os").path.normpath(__import__("os").path.join(__import__("os").path.dirname('
           '__import__("os").path.realpath(__file__)), ' + repr(usr_up) + '))')
    return _PY_SPLIT_USR_JOIN_RE.sub(lambda m: "os.path.join(" + usr + ",", text)


def _owns_share_dir(text: str, appdir: Path) -> bool:
    """True when `text` quotes a bare /usr/share and the name of a usr/share dir the AppDir ships."""
    if not re.search(r"""["']/usr/share/?["']""", text):
        return False
    for m in _PY_NAME_LITERAL_RE.finditer(text):
        name = m.group(1)
        if f"share/{name}" in _PY_HOST_SHARED_DIRS:
            continue
        if (appdir / "usr/share" / name).is_dir():
            return True
    return False


# A Python launcher's own-dir test (Flowblade: `realpath(launch_dir) == "/usr/bin"`).
_PY_USR_BIN_LITERAL_RE = re.compile(r"""(?P<prefix>[rRuU]?)""" + _PY_QUOTE + r"""(?P<path>/usr/(?:bin|games))(?P=q)\Z""")
# Shared dirs whose /usr path stays the host's: the desktop's data, not the app's.
# Shared dirs where a quoted path to one bundled file is relocated all the same (v1.1.23).
_PY_OWN_FILE_SHARED_DIRS = frozenset({"share/fonts", "share/pixmaps", "share/icons", "share/sounds"})
_PY_HOST_SHARED_DIRS = frozenset({
    "share/locale", "share/icons", "share/applications", "share/pixmaps", "share/X11",
    "share/fonts", "share/mime", "share/doc", "share/man", "share/info", "share/glib-2.0",
    "share/dbus-1", "share/themes", "share/sounds", "share/zoneinfo", "share/gir-1.0",
    "share/metainfo", "share/appdata", "share/help", "share/gtk-doc", "share/common-licenses",
    "share/xml", "share/sgml", "share/misc", "share/ca-certificates", "share/polkit-1",
    "share/thumbnailers", "share/python3", "share/perl5", "share/hunspell", "share/myspell",
    "share/dict", "share/mime-info", "share/backgrounds", "share/wallpapers",
    "lib/locale", "lib/python3", "lib/girepository-1.0", "lib/os-release", "lib/systemd", "lib/udev",
})


def _python_files_to_relocate(appdir: Path) -> List[Path]:
    """Bundled Python modules and launcher scripts that relocate_python_usr_literals reads."""
    dirs = sorted(appdir.glob("usr/lib/python3*/dist-packages")) + sorted(
        appdir.glob("usr/lib/python3/dist-packages"))
    dirs += sorted(d for d in appdir.glob("usr/share/*") if d.name not in ("doc", "man", "locale", "icons"))
    dirs += sorted(d for d in appdir.glob("usr/lib/*")
                   if not d.name.startswith("python") and d.name != "jvm")
    files: List[Path] = []
    seen: Set[Path] = set()
    for d in dirs:
        if not d.is_dir() or d.is_symlink():
            continue
        for py in sorted(d.rglob("*.py")):
            if py.is_file() and not py.is_symlink() and "__pycache__" not in py.parts and py not in seen:
                seen.add(py)
                files.append(py)
    for sub in ("usr/bin", "usr/games"):
        d = appdir / sub
        if not d.is_dir():
            continue
        for prog in sorted(d.iterdir()):
            if prog.is_symlink() or not prog.is_file() or prog in seen:
                continue
            try:
                with prog.open("rb") as fh:
                    head = fh.readline(200)
            except OSError:
                continue
            if head.startswith(b"#!") and b"python" in head:
                seen.add(prog)
                files.append(prog)
    return files


def _replace_python_string_tokens(text: str, rules) -> Optional[str]:
    """Apply `(regex, func)` rules to whole string tokens of Python source (v1.1.15).

    Each STRING token that a rule's regex matches in full is replaced by `func(match)`.
    Returns None when the source does not tokenize.
    """
    import io
    import tokenize
    line_starts = [0]
    for line in io.StringIO(text):  # the lines tokenize reads (split at \n only)
        line_starts.append(line_starts[-1] + len(line))
    edits = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type != tokenize.STRING or "/usr/" not in tok.string:
                continue
            for rx, func in rules:
                m = rx.match(tok.string)
                if m:
                    repl = func(m)
                    if repl != tok.string:
                        start = line_starts[tok.start[0] - 1] + tok.start[1]
                        end = line_starts[tok.end[0] - 1] + tok.end[1]
                        edits.append((start, end, repl))
                    break
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return None
    for start, end, repl in reversed(edits):
        text = text[:start] + repl + text[end:]
    return text


_PY_SHEBANG_RE = re.compile(rb"#![ \t]*/usr/bin/(python3(?:\.[0-9]+)?)[ \t]*\n")
_PY_STDLIB_DIR_RE = re.compile(r"^usr/lib/python3\.[0-9]+/")



# --- v1.1.21: quoted /usr data paths in bundled Perl code -----------------------------

# A whole quoted Perl string that is one /usr data path, not after a word character
# (m"..", q'..') or a backslash. Variables (`$`, `@`) never match, so an interpolated
# string stays as it is.
_PERL_USR_LITERAL_RE = re.compile(
    r"""(?<![\w\\])(?P<q>["'])(?P<path>/usr/(?:share|lib|libexec)/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*/?)(?P=q)""")
# Perl's own module dirs: their /usr paths are perl's, which the AppRun handles.
_PERL_CORE_DIR_RE = re.compile(r"^usr/(?:share/perl/|lib/[^/]+/perl(?:-base)?/|share/doc/|share/man/)")
_PERL_DOC_NAME_RE = re.compile(rb"""["']/usr/share/doc/([A-Za-z0-9][A-Za-z0-9._+-]*)""")


def _is_perl_file(path: Path) -> bool:
    """A Perl module (.pm/.pl) or a script whose first line runs perl."""
    if path.suffix in (".pm", ".pl"):
        return True
    try:
        with path.open("rb") as fh:
            head = fh.readline(200)
    except OSError:
        return False
    return head.startswith(b"#!") and b"perl" in head


def _perl_files_to_relocate(appdir: Path) -> List[Path]:
    """Bundled Perl modules and scripts (outside perl's own dirs and the doc dirs)."""
    files: List[Path] = []
    usr = appdir / "usr"
    if not usr.is_dir():
        return files
    for dirpath, dirnames, filenames in os.walk(usr):
        here = Path(dirpath)
        rel_here = here.relative_to(appdir).as_posix() + "/"
        if _PERL_CORE_DIR_RE.match(rel_here):
            dirnames[:] = []
            continue
        dirnames.sort()
        for name in sorted(filenames):
            p = here / name
            if p.is_symlink() or not p.is_file():
                continue
            try:
                if p.stat().st_size > 4 * 1024 * 1024:
                    continue
            except OSError:
                continue
            if _is_perl_file(p):
                files.append(p)
    return files


def perl_named_doc_dirs(appdir: Path) -> List[str]:
    """usr/share/doc/<name> dirs that bundled Perl code names as a quoted path (v1.1.21).

    Auto Multiple Choice opens its help from `"/usr/share/doc/auto-multiple-choice"`;
    prune_docs keeps those dirs so relocate_perl_usr_literals can point there.
    """
    doc = appdir / "usr/share/doc"
    if not doc.is_dir():
        return []
    names: Set[str] = set()
    for p in _perl_files_to_relocate(appdir):
        try:
            data = p.read_bytes()
        except OSError:
            continue
        for m in _PERL_DOC_NAME_RE.finditer(data):
            name = m.group(1).decode("ascii")
            if (doc / name).is_dir():
                names.add(name)
    return sorted(names)


def relocate_perl_usr_literals(appdir: Path) -> List[str]:
    """Point quoted /usr data paths in bundled Perl code into the AppImage; return the files (v1.1.21).

    Auto Multiple Choice keeps its dirs in `%install_dirs` (`"/usr/share/doc/auto-multiple-choice"`,
    `"/usr/share/auto-multiple-choice/icons"`); on a host without them it fell back to its
    module dir, and its Help menu opened `.../usr/share/perl5/html/` ("File not found").
    Each quoted path the AppDir has becomes `(($ENV{APPDIR} // "") . "/usr/...")`, which
    AppRun's `APPDIR` points into the AppImage. The desktop's shared dirs stay (the
    app's own usr/share/doc/<name> is relocated when it was bundled), so does a bundled
    program file (an ELF run by its path needs the bundled loader), POD, comment lines
    and everything after `__END__`/`__DATA__`.
    """
    changed: List[str] = []
    for p in _perl_files_to_relocate(appdir):
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "/usr/" not in text:
            continue

        def literal(m: "re.Match[str]") -> str:
            """The replacement for one quoted /usr path (itself when it stays the host's)."""
            path = m.group("path")
            inner = path[len("/usr/"):].rstrip("/")
            parts = inner.split("/")
            top = "/".join(parts[:2])
            own_doc = top == "share/doc" and len(parts) >= 3
            if (top in _PY_HOST_SHARED_DIRS and not own_doc) or inner.startswith(("share/zoneinfo", "lib/python")):
                return m.group()
            target = appdir / "usr" / inner
            if not (target.exists() or target.is_symlink()):
                return m.group()
            if target.is_file() and not target.is_symlink() and _is_elf(target):
                return m.group()
            return '(($ENV{APPDIR} // "") . ' + m.group() + ")"

        out: List[str] = []
        in_pod = False
        done = False
        for line in text.splitlines(keepends=True):
            stripped = line.lstrip()
            if done:
                out.append(line)
                continue
            if line.startswith("="):
                in_pod = not line.startswith("=cut")
                out.append(line)
                continue
            if not in_pod and stripped.startswith(("__END__", "__DATA__")):
                done = True
                out.append(line)
                continue
            if in_pod or stripped.startswith("#") or "/usr/" not in line or "$ENV{APPDIR}" in line:
                out.append(line)
                continue
            out.append(_PERL_USR_LITERAL_RE.sub(literal, line))
        new = "".join(out)
        if new == text:
            continue
        mode = p.stat().st_mode
        p.write_text(new, encoding="utf-8")
        os.chmod(p, stat.S_IMODE(mode))
        changed.append(p.relative_to(appdir).as_posix())
    if changed:
        shown = ", ".join(Path(c).name for c in changed[:6]) + (" ..." if len(changed) > 6 else "")
        log.info("Perl code finds its quoted /usr data paths in the AppImage through $APPDIR "
                 "(%d file(s): %s)", len(changed), shown)
    return changed


def env_python_shebangs(appdir: Path) -> List[str]:
    """`#!/usr/bin/python3` -> `#!/usr/bin/env python3` in bundled scripts (v1.1.20).

    A script that another bundled program runs by its path (system-config-printer's
    shell launcher execs share/system-config-printer/system-config-printer.py) is
    started by the kernel, which read `/usr/bin/python3`: the host's Python 3.13 with
    the AppImage's PYTHONHOME for 3.14 ("Failed to import encodings module"). Through
    `env`, PATH finds the bundled interpreter, which AppRun puts first. Only when the
    AppImage ships that interpreter; shebangs with arguments and the standard library
    are left alone. Returns the files changed.
    """
    usr = appdir / "usr"
    if not usr.is_dir():
        return []
    changed: List[str] = []
    for path in usr.rglob("*"):
        try:
            if path.is_symlink() or not path.is_file() or not (path.stat().st_mode & 0o111):
                continue
            rel = path.relative_to(appdir).as_posix()
            if _PY_STDLIB_DIR_RE.match(rel):
                continue
            with path.open("rb") as fh:
                head = fh.read(64)
            m = _PY_SHEBANG_RE.match(head)
            if not m:
                continue
            interp = m.group(1).decode()
            if not (usr / "bin" / interp).exists():
                continue
            data = path.read_bytes()
            mode = path.stat().st_mode
            path.write_bytes(b"#!/usr/bin/env " + m.group(1) + b"\n" + data[m.end():])
            os.chmod(path, stat.S_IMODE(mode))
            changed.append(rel)
        except OSError:
            continue
    if changed:
        log.info("Python scripts run the bundled Python through env (%d file(s): %s)", len(changed),
                 ", ".join(Path(c).name for c in changed[:6]) + (" ..." if len(changed) > 6 else ""))
    return changed


def relocate_python_usr_literals(appdir: Path) -> List[str]:
    """Point quoted /usr data paths in bundled Python code into the AppDir; return the files (v1.1.15).

    v1.1.8 does this in the draft for the app's own modules only. Data paths sit in
    other bundled modules too: Gaupol's `DATA_DIR = '/usr/share/gaupol'` is in
    python3-aeidon, pyfiglet's `'/usr/share/figlet/'` (ASCII Draw: "FontNotFound:
    standard") in a dependency, MyPaint's brush dir in mypaint-data; Mugshot's
    `'/usr/share/mugshot/'` ends in a slash, which the draft's pattern missed. Each
    literal whose path the AppDir has (and which is not one of the desktop's shared
    dirs, `_PY_HOST_SHARED_DIRS`) becomes a path built from the file's own location.

    A Python launcher in usr/bin or usr/games also gets its exact `"/usr/bin"`: Flowblade
    tests `realpath(launch_dir) == "/usr/bin"` to find its modules. A file that no longer
    compiles after the change is left as it was.
    """
    changed: List[str] = []
    for py in _python_files_to_relocate(appdir):
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel_dir = py.parent.relative_to(appdir)
        usr_up = "/".join([".."] * (len(rel_dir.parts) - 1)) or "."
        split = _relocate_split_usr_join(text, usr_up, appdir)
        if "/usr/" not in split:
            if split != text:
                try:
                    compile(split, str(py), "exec")
                except (SyntaxError, ValueError):
                    continue
                mode = py.stat().st_mode
                py.write_text(split, encoding="utf-8")
                os.chmod(py, stat.S_IMODE(mode))
                changed.append(py.relative_to(appdir).as_posix())
            continue
        text_orig, text = text, split
        own_mo = any(next(iter(appdir.glob(f"usr/share/locale/*/LC_MESSAGES/{n}.mo")), None)
                     for n in {py.stem, py.parent.name} if n and "*" not in n and "[" not in n)

        def literal(m: "re.Match[str]") -> str:
            """The replacement for one quoted /usr path (itself when it stays the host's)."""
            path = m.group("path")
            inner = path[len("/usr/"):].rstrip("/")
            top = "/".join(inner.split("/")[:2])
            if inner == "share/locale" and own_mo:
                pass  # v1.1.23 (Loook): the app's own translations, which the host lacks
            elif top in _PY_OWN_FILE_SHARED_DIRS and (appdir / "usr" / inner).is_file():
                pass  # v1.1.23 (pyRacerz): one bundled font file, such as fonts-radisnoir's
            elif top in _PY_HOST_SHARED_DIRS or inner.startswith(("share/zoneinfo", "lib/python")):
                return m.group()
            target = appdir / "usr" / inner
            if not (target.exists() or target.is_symlink()):
                return m.group()
            rel = f"{usr_up}/{path[len('/usr/'):]}"
            return ('__import__("os").path.join(__import__("os").path.dirname('
                    '__import__("os").path.realpath(__file__)), ' + repr(rel) + ')')

        def bare_share(m: "re.Match[str]") -> str:
            """The replacement for a bare `"/usr/share"` (with or without a final slash)."""
            rel = f"{usr_up}/share" + ("/" if m.group("path").endswith("/") else "")
            return ('__import__("os").path.join(__import__("os").path.dirname('
                    '__import__("os").path.realpath(__file__)), ' + repr(rel) + ')')

        def own_dir(m: "re.Match[str]") -> str:
            """The replacement for a launcher's own `"/usr/bin"` (itself for other dirs)."""
            if m.group("path") != "/" + rel_dir.as_posix():
                return m.group()
            return ('__import__("os").path.normpath(__import__("os").path.join('
                    '__import__("os").path.dirname(__import__("os").path.realpath(__file__)), '
                    + repr("../" + m.group("path")[len("/usr/"):]) + '))')

        def fmt_literal(m: "re.Match[str]") -> str:
            """A format-string path whose fixed folder the AppDir ships (v1.1.25, Inkcut)."""
            inner = m.group("dir")[len("/usr/"):]
            parts = inner.split("/")
            top = "/".join(parts[:2])
            if top in _PY_HOST_SHARED_DIRS and not (
                    top == "share/icons" and len(parts) >= 3 and parts[2] not in _PY_HOST_ICON_THEMES):
                return m.group()
            target = appdir / "usr" / inner
            if not target.is_dir() or target.is_symlink():
                return m.group()
            rel = f"{usr_up}/{m.group('path')[len('/usr/'):]}"
            return ('__import__("os").path.join(__import__("os").path.dirname('
                    '__import__("os").path.realpath(__file__)), ' + repr(rel) + ')')

        rules = [(_PY_USR_DATA_LITERAL_RE, literal), (_PY_USR_FORMAT_LITERAL_RE, fmt_literal)]
        if _owns_share_dir(text, appdir):
            # v1.1.18 (Hamster): `DATA_DIR = "/usr/share"` next to `PACKAGE = "hamster"`,
            # joined later into /usr/share/hamster/*.ui. Only in a file that names a data
            # dir the AppImage ships, so a module that means the desktop's /usr/share keeps it.
            rules.append((_PY_BARE_USR_SHARE_LITERAL_RE, bare_share))
        if rel_dir.as_posix() in ("usr/bin", "usr/games"):
            rules.append((_PY_USR_BIN_LITERAL_RE, own_dir))
        new = _replace_python_string_tokens(text, rules)
        if new is None:
            continue
        if new == text_orig:
            continue
        try:
            compile(new, str(py), "exec")
        except (SyntaxError, ValueError):
            log.debug("Python /usr paths: %s would not compile after the change; left as it is",
                      py.relative_to(appdir).as_posix())
            continue
        mode = py.stat().st_mode
        py.write_text(new, encoding="utf-8")
        os.chmod(py, stat.S_IMODE(mode))
        changed.append(py.relative_to(appdir).as_posix())
    if changed:
        log.info("Python: quoted /usr data paths now point inside the AppImage (%d file(s): %s)",
                 len(changed), ", ".join(Path(c).name for c in changed[:8]) + (" ..." if len(changed) > 8 else ""))
    return changed


_CTYPES_MARKER = "# pydeb2ai: find_library looks in the AppImage first"
_CTYPES_WRAPPER = """

""" + _CTYPES_MARKER + """ (v1.1.15)
def _pydeb2ai_find_library(_host_find_library):
    import glob as _glob
    import os as _os
    import re as _re
    _usr = _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.dirname(
        _os.path.realpath(__file__)))))
    _dirs = sorted(_glob.glob(_os.path.join(_usr, "lib", "*-linux-gnu*"))) + [
        _os.path.join(_usr, "lib")] + sorted(_glob.glob(_os.path.join(_usr, "..", "lib", "*-linux-gnu*")))

    def find_library(name):
        for _d in _dirs:
            _hits = [_h for _h in _glob.glob(_os.path.join(_d, "lib%s.so*" % name))
                     if _re.match(r"lib%s\\.so(\\.[0-9]+)*$" % _re.escape(name), _os.path.basename(_h))]
            # The soname (libmpv.so.2) before the dev link (libmpv.so) and full versions.
            _hits.sort(key=lambda _h: (_os.path.basename(_h).count(".") != 2, len(_h), _h))
            if _hits:
                return _hits[0]
        return _host_find_library(name)
    return find_library


find_library = _pydeb2ai_find_library(find_library)
"""


def patch_ctypes_find_library(appdir: Path) -> List[str]:
    """Make the bundled Python's `ctypes.util.find_library` look in the AppDir first (v1.1.15).

    Python modules that load a C library through ctypes ask `find_library()`, which
    reads the host's ldconfig cache (or runs gcc/ld): a library only the AppImage has
    is never found. Cine stopped with "Cannot find libmpv" (python-mpv) and Iotas with
    "The 'enchant' C library was not found" (pyenchant). The wrapper returns the
    bundled `lib<name>.so.<N>` by its full path, and asks the host otherwise.
    """
    changed: List[str] = []
    for util in sorted(appdir.glob("usr/lib/python3*/ctypes/util.py")):
        if util.is_symlink() or not util.is_file():
            continue
        try:
            text = util.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _CTYPES_MARKER in text or "def find_library" not in text:
            continue
        util.write_text(text + _CTYPES_WRAPPER, encoding="utf-8")
        changed.append(util.relative_to(appdir).as_posix())
    if changed:
        log.info("Python: ctypes.util.find_library looks in the AppImage's library dirs first (%s)",
                 ", ".join(changed))
    return changed


# `imports.package.init({ ..., prefix: "/usr", libdir: "/usr/lib/<triplet>" })` in a gjs
# launcher (GNOME Maps): the quoted /usr path of the prefix:, libdir: and datadir: keys.
_GJS_PACKAGE_PATH_RE = re.compile(
    r"""(?P<key>\b(?:prefix|libdir|datadir)\s*:\s*)(?P<q>["'])(?P<path>/usr(?:/[^"'\s]*)?)(?P=q)""")


_GJS_ES_IMPORT_RE = re.compile(r"^import\s.*\bfrom\s+['\"]", re.M)


def relocate_gjs_package_init(appdir: Path) -> List[str]:
    """Point gjs launchers' `imports.package.init` paths into the AppDir; return the files (v1.1.13).

    GNOME Maps' launcher calls `imports.package.init({prefix: "/usr", ...})`, and gjs
    loads the app's GResource bundles from that prefix: on a host without the app the
    resources are missing ("Unable to load file ... resource:///org/gnome/Maps/src/main.js").
    The paths become `(GLib.getenv("APPDIR") || "") + "/usr..."`: AppRun exports
    APPDIR, and without it the path is the old one. A file without a `#!` line counts
    when it is in usr/share/<app>/ (v1.1.14: GNOME Extensions' entry module, which
    its shell launcher starts as `gjs -m <file>`).
    """
    changed: List[str] = []
    seen = set()
    candidates = list(appdir.glob("usr/bin/*")) + list(appdir.glob("usr/share/*/*"))
    for path in sorted(candidates):
        try:
            real = path.resolve()
            if real in seen or not real.is_file() or real.stat().st_size > 256 * 1024:
                continue
            seen.add(real)
            if appdir.resolve() not in real.parents:
                continue
            with open(real, "rb") as fh:
                head = fh.readline()
            # v1.1.14 (Extensions): an entry module started as `gjs -m <file>` by a shell
            # launcher has no `#!` line; under usr/share/<app>/ it counts too.
            if head.startswith(b"#!"):
                if b"gjs" not in head:
                    continue
            elif path.parent.parent != appdir / "usr/share":
                continue
            text = real.read_text(encoding="utf-8", errors="surrogateescape")
        except OSError:
            continue
        if "imports.package.init" not in text:
            continue
        if not head.startswith(b"#!") and not _GJS_ES_IMPORT_RE.search(text):
            # Without `#!`, only an ES module (`gjs -m`) is taken as a gjs program.
            continue
        new, n = _GJS_PACKAGE_PATH_RE.subn(
            lambda m: (f'{m.group("key")}(imports.gi.GLib.getenv("APPDIR") || "") + '
                       f'"{m.group("path")}"'), text)
        if n:
            real.write_text(new, encoding="utf-8", errors="surrogateescape")
            changed.append(real.relative_to(appdir.resolve()).as_posix())
    if changed:
        log.info("gjs: imports.package.init paths now point inside the AppImage (%s)", ", ".join(changed))
    return changed


# R's launcher script (r-base-core: usr/lib/R/bin/R, copied to usr/bin/R) has its home
# and share dirs written in as absolute /usr paths.
_R_SCRIPT_LINES = (
    (re.compile(r"^R_HOME_DIR=/usr/lib/R[ \t]*$", re.M),
     'R_HOME_DIR="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"'),
    (re.compile(r"^(R_SHARE_DIR|R_INCLUDE_DIR|R_DOC_DIR)=/usr/share/R/([A-Za-z]+)[ \t]*$", re.M),
     r'\1="${R_HOME_DIR}/../../share/R/\2"'),
)


def relocate_r_home(appdir: Path) -> List[str]:
    """Make a bundled R find its home inside the AppDir; return what changed (v1.1.12).

    RKWard said "R backend has failed to start": R's launcher script sets
    `R_HOME=/usr/lib/R` (ignoring any R_HOME from the environment), and R's
    `usr/lib/R/etc` files are links to the host's `/etc/R`, where the package's install
    script also makes `Renviron`. The launcher now finds R_HOME from its own location,
    `usr/bin/R` becomes a link to it, the `/etc/R` links point at the bundled copies,
    and `Renviron` is made from the packaged `Renviron.ucf` as the install script does.
    """
    r_home = appdir / "usr/lib/R"
    script = r_home / "bin/R"
    if not script.is_file() or script.is_symlink():
        return []
    changed: List[str] = []
    text = script.read_text(encoding="utf-8", errors="surrogateescape")
    new = text
    for pattern, repl in _R_SCRIPT_LINES:
        new = pattern.sub(repl, new)
    if new != text:
        script.write_text(new, encoding="utf-8", errors="surrogateescape")
        changed.append("usr/lib/R/bin/R")
    usr_bin_r = appdir / "usr/bin/R"
    if usr_bin_r.is_file() and not usr_bin_r.is_symlink():
        try:
            same_script = "R_HOME_DIR=/usr/lib/R" in usr_bin_r.read_text(encoding="utf-8", errors="replace")
        except OSError:
            same_script = False
        if same_script:
            usr_bin_r.unlink()
            usr_bin_r.symlink_to("../lib/R/bin/R")
            changed.append("usr/bin/R")
    etc_dir = r_home / "etc"
    bundled_etc = appdir / "etc/R"
    if etc_dir.is_dir():
        for link in sorted(etc_dir.iterdir()):
            if not link.is_symlink():
                continue
            target = os.readlink(link)
            if not target.startswith("/etc/R/"):
                continue
            name = target[len("/etc/R/"):]
            dest = bundled_etc / name
            if not dest.is_file() and name == "Renviron" and (etc_dir / "Renviron.ucf").is_file():
                bundled_etc.mkdir(parents=True, exist_ok=True)
                shutil.copy2(etc_dir / "Renviron.ucf", dest)
            if dest.is_file():
                link.unlink()
                link.symlink_to(os.path.relpath(dest, etc_dir))
                changed.append(link.relative_to(appdir).as_posix())
    if changed:
        log.info("R: R_HOME and its etc files are now found inside the AppImage (%s)",
                 ", ".join(Path(c).name for c in changed))
    return changed


# A /usr path in a binary: /usr/<well-known dir>, optionally one more path component, and no
# further name characters (so random bytes like '/usrX' are not listed).
_USR_STRING_RE = re.compile(
    rb"/usr/(?:share|lib|lib64|libexec|bin|sbin|games|local)(?:/[A-Za-z0-9._+-]+)?(?![A-Za-z0-9._+-])"
)


def _describe_usr_strings(data: bytes, limit: int = 4) -> str:
    """Name the /usr paths a binpatch relocates, for the build log."""
    found: List[str] = []
    for m in _USR_STRING_RE.finditer(data):
        text = m.group().decode("ascii", "replace")
        # Paths that do not matter at run time are not listed.
        if text.startswith(("/usr/lib/debug", "/usr/include", "/usr/bin/env")) or text in found:
            continue
        found.append(text)
    if not found:
        return "no path strings"
    return ", ".join(found[:limit]) + (f" and {len(found) - limit} more" if len(found) > limit else "")


# `/usr`, its first directory and, when there is one, the next path component: group 1 is
# everything after `/usr`, group 2 the directory (`bin`, `share`, `local`), group 3 the name.
_BINPATCH_PATH_RE = re.compile(rb"/usr(/([A-Za-z0-9_+-]+)(?:/([A-Za-z0-9._+-]+))?)?")
_PATH_TAIL_RE = re.compile(rb"[A-Za-z0-9._+/-]*")
# Shell scripts: `/usr` plus, when it names a program in usr/bin or usr/sbin, that name.
_BINPATCH_USR_RE = re.compile(rb"/usr(/s?bin/([A-Za-z0-9._+-]+))?")


def _binpatch_bytes(data: bytes, appdir: Optional[Path] = None) -> bytes:
    """Replace `/usr` with the same-length `././`, keeping host paths intact.

    Always kept: `/usr/bin/env` (shebangs) and `/usr/local/...` (v1.1.11), which no
    package ships and the AppDir never has. With `appdir` (v1.1.6), a `/usr/bin/<prog>`
    or `/usr/sbin/<prog>` string whose program the AppDir does not bundle is kept too:
    it is a host command. Claws Mail's default "local sendmail" command became
    `././/sbin/sendmail -t -i` before. Since v1.1.11 the same goes for any
    host lookup: Riseup VPN's binary looks for host polkit
    agents (`/usr/lib/mate-polkit`, `/usr/lib/policykit-1-gnome`) and for its helper in
    `/usr/local/sbin`, and `././` pointed those lookups into the AppImage, where they can
    never be found. So since v1.1.11 `/usr/<dir>/<name>` is kept when `<name>` is a
    polkit agent the AppDir lacks (`polkit` or `policykit` anywhere in the path: those
    are the host session's). Other missing paths are still relocated, because a recipe's
    `script:` may create them after the binpatch.
    """
    def repl(m: "re.Match[bytes]") -> bytes:
        """Relocate one `/usr` match, or keep it when it names something only the host has."""
        rest, top, name = m.group(1), m.group(2), m.group(3)
        if top == b"local":
            return m.group(0)
        if top in (b"bin", b"sbin") and name == b"env":
            return m.group(0)
        if top in (b"bin", b"sbin") and name and appdir is not None \
                and not (appdir / ("usr" + rest.decode("ascii"))).exists():
            return m.group(0)
        # The whole path, not only its first two parts: KDE's agent is
        # /usr/lib/kde4/libexec/polkit-kde-authentication-agent-1.
        tail = _PATH_TAIL_RE.match(data, m.end()).group(0)
        if (rest and re.search(rb"polkit|policykit", rest + tail)
                and not (appdir is not None and (appdir / ("usr" + rest.decode("ascii"))).exists())):
            return m.group(0)
        return b"././" + (rest or b"")
    data = _BINPATCH_PATH_RE.sub(repl, data)
    if appdir is not None and _USR16 in data:
        data = _binpatch_utf16(data, appdir)
    if appdir is not None and _USR32 in data:
        data = _binpatch_utf32(data, appdir)
    return data


_USR16 = "/usr/".encode("utf-16-le")
_RELOC16 = "././".encode("utf-16-le")


def _binpatch_utf16(data: bytes, appdir: Path) -> bytes:
    """Relocate `/usr/...` strings stored as UTF-16LE (Qt's QStringLiteral, v1.1.17).

    Lomiri Clock looks for its main QML in `QStringLiteral("/usr/share/lomiri-clock-app")`,
    which the byte pattern never matched, so the AppImage looked on the host ("Invalid
    empty URL"). Only paths whose target the AppDir has are relocated: UTF-16 strings are
    also how Qt code names host files it merely reads.
    """
    out = bytearray(data)
    start = data.find(_USR16)
    while start >= 0:
        end = start + len(_USR16)
        # Read the rest of the path while the code units are printable ASCII.
        while end + 1 < len(data) and data[end + 1] == 0 and 0x21 <= data[end] < 0x7f \
                and chr(data[end]) not in "\"'<>|;,":
            end += 2
        path = data[start:end:2].decode("ascii")
        rel = path[len("/usr/"):].rstrip("/")
        if rel and not rel.startswith("local") and (appdir / "usr" / rel).exists():
            if start >= 2 and data[start - 2:start] == b"/\x00":
                # `//usr/share/...` (Lomiri Clock's QStringLiteral): `/././/share` would be
                # the absolute /share, so the six units become `./././`.
                out[start - 2:start + len(_USR16)] = "./././".encode("utf-16-le")
            else:
                out[start:start + len(_RELOC16)] = _RELOC16
        start = data.find(_USR16, end)
    return bytes(out)


_USR32 = "/usr/".encode("utf-32-le")
_RELOC32 = "././".encode("utf-32-le")


def _binpatch_utf32(data: bytes, appdir: Path) -> bytes:
    """Relocate `/usr/...` strings stored as UTF-32LE (wxWidgets' `wxT("...")`, v1.1.22).

    QuteMol names its data dir as `wxT("/usr/share/qutemol/")`, a wchar_t string, so it
    loaded its images from the host ("Failed to load image from file
    /usr/share/qutemol//image/geo1.png"). Like the UTF-16 case, only paths the AppDir has.
    """
    out = bytearray(data)
    start = data.find(_USR32)
    while start >= 0:
        end = start + len(_USR32)
        while end + 3 < len(data) and data[end + 1:end + 4] == b"\x00\x00\x00" \
                and 0x21 <= data[end] < 0x7f and chr(data[end]) not in "\"'<>|;,":
            end += 4
        path = data[start:end:4].decode("ascii")
        rel = path[len("/usr/"):].rstrip("/")
        if rel and not rel.startswith("local") and (appdir / "usr" / rel).exists():
            out[start:start + len(_RELOC32)] = _RELOC32
        start = data.find(_USR32, end)
    return bytes(out)


# Shell scripts (v1.1.9, Fritzing). A same-length `././` only works for paths that the
# program opens while AppRun has changed into usr/. Debian's Fritzing launcher (a sh
# script in usr/bin) makes symlinks in ~/.local to `/usr/share/fritzing/parts/...`;
# as `././/share/...` they pointed nowhere and Fritzing said "Unable to find parts git
# repository". A shell script has no fixed string lengths, so its `/usr` paths become
# `${_pydeb2ai_usr}`: AppRun's stable link to the AppDir's usr/ (PYDEB2AI_USR), or
# else the usr/ next to the script itself.
_SHELL_SHEBANG_RE = re.compile(rb"^#![ \t]*(?:/usr)?/bin/(?:env[ \t]+)?(?:sh|bash|dash|ksh|mksh|zsh|ash)(?![A-Za-z0-9_.+-])")
SHELL_USR_VAR = "_pydeb2ai_usr"
# The file AppRun reads to keep PYDEB2AI_USR, a link with a fixed path, pointing at the
# AppDir's usr/: symlinks a script makes from it outlive the random mount point.
STABLE_USR_MARKER = "usr/lib/pydeb2ai/stable-usr"
# Characters that may come right before a `/usr` that starts a path word.
_SHELL_PATH_START = b" \t=:\"'(`;|&<>"
_HEREDOC_RE = re.compile(rb"<<-?[ \t]*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def is_shell_script(data: bytes) -> bool:
    """True when `data` starts with a POSIX-shell `#!` line (sh, bash, dash, ... or env)."""
    return bool(_SHELL_SHEBANG_RE.match(data))


def _shell_usr_repl(data: bytes, i: int, appdir: Optional[Path], literal: bool) -> Tuple[bytes, int]:
    """Rewrite of the `/usr` at `data[i]` in a shell script, and how many bytes it covers.

    Inside single quotes or a quoted heredoc (`literal`), and after a character that
    does not start a path (`${DESTDIR}/usr`), the old `././` stays. A `/usr/bin/<prog>`
    the AppDir does not bundle (or `/usr/bin/env`) is a host command and is kept.
    """
    m = _BINPATCH_USR_RE.match(data, i)
    assert m is not None
    whole = m.group(0)
    end = m.end()
    nxt = data[end:end + 1] if not m.group(1) else b""
    if m.group(1):
        prog = m.group(2)
        if prog == b"env" or (appdir is not None and not (appdir / ("usr" + m.group(1).decode("ascii"))).exists()):
            return whole, end - i
    elif nxt and nxt not in b"/ \t\n\"'`;:|&)}<>":
        # `/usrfoo`: not a /usr path at all.
        return whole, end - i
    elif re.match(rb"/local(?![A-Za-z0-9._+-])", data[end:end + 7]):
        # /usr/local is the host's own (v1.1.11): no package ships it.
        return whole, end - i
    prev = data[i - 1:i]
    if literal or (prev and prev not in _SHELL_PATH_START and prev != b"\n"):
        return b"././" + (m.group(1) or b""), end - i
    return b"${" + SHELL_USR_VAR.encode() + b"}" + (m.group(1) or b""), end - i


_SH_ETC_RE = re.compile(rb"/etc/([A-Za-z0-9][A-Za-z0-9._+-]*)")


def _shell_etc_repl(data: bytes, i: int, appdir: Optional[Path], literal: bool) -> Tuple[bytes, int]:
    """Rewrite of the `/etc/<name>` at `data[i]` in a shell script, and how many bytes it covers (v1.1.25).

    GNUmed's bash launcher tests `/etc/gnumed/gnumed-client.conf` and OpenRefine's
    `refine` reads `/etc/openrefine/refine.ini`: files the AppImage ships in its etc/
    but the host lacks ("Global config file ... missing"). When the AppDir has the
    app's own `etc/<name>` (see `own_etc_entry`), the path becomes
    `${_pydeb2ai_usr}/../etc/<name>`; single-quoted text and a `/etc` inside a longer
    word stay as they are.
    """
    m = _SH_ETC_RE.match(data, i)
    if m is None:
        return data[i:i + 1], 1
    prev = data[i - 1:i]
    name = m.group(1).decode("ascii", "replace").rstrip(".")
    if (literal or appdir is None or (prev and prev not in _SHELL_PATH_START and prev != b"\n")
            or not own_etc_entry(appdir, name)):
        return m.group(0), m.end() - i
    return b"${" + SHELL_USR_VAR.encode() + b"}/../etc/" + m.group(1), m.end() - i


def binpatch_shell_script(data: bytes, rel_path: str, appdir: Optional[Path] = None,
                          usr: bool = True) -> bytes:
    """Relocate the `/usr` paths of a shell script to its own AppDir (v1.1.9).

    Paths become `${_pydeb2ai_usr}/...`, set by a line added after the `#!` line from
    PYDEB2AI_USR (AppRun's stable link) or, when the script runs outside AppRun, from
    the script's own location. The `#!` line itself is never changed. Single-quoted
    text, comments and quoted heredocs are tracked so that quotes stay balanced:
    single-quoted paths get the old `././`, comments are left alone.
    """
    etc = appdir is not None and b"/etc/" in data
    if b"/usr" not in data and not etc:
        return data
    nl = data.find(b"\n")
    if nl < 0:
        return data
    head, body = data[:nl + 1], data[nl + 1:]

    def at_usr(j: int) -> bool:
        """A `/usr` this pass rewrites starts at body[j] (only `/etc` with usr=False)."""
        return usr and body.startswith(b"/usr", j)

    def at_etc(j: int) -> bool:
        """An `/etc/` that may be the app's own config starts at body[j]."""
        return etc and body.startswith(b"/etc/", j)
    out = bytearray()
    i = 0
    n = len(body)
    in_single = in_double = False
    heredocs: List[Tuple[bytes, bool]] = []  # pending (delimiter, quoted) on this line
    heredoc: Optional[Tuple[bytes, bool]] = None  # the heredoc being read
    changed = False
    at_line_start = True
    while i < n:
        if heredoc is not None and at_line_start:
            eol = body.find(b"\n", i)
            eol = n if eol < 0 else eol
            line = body[i:eol]
            if line.lstrip(b"\t") == heredoc[0]:
                heredoc = heredocs.pop(0) if heredocs else None
                out += body[i:eol + 1]
                i = eol + 1
                continue
            # Heredoc body: expanded unless its delimiter was quoted.
            j = i
            while j < eol:
                if at_usr(j) or at_etc(j):
                    fn = _shell_usr_repl if at_usr(j) else _shell_etc_repl
                    rep, used = fn(body, j, appdir, heredoc[1])
                    changed |= rep != body[j:j + used]
                    out += rep
                    j += used
                else:
                    out.append(body[j])
                    j += 1
            out += body[eol:eol + 1]
            i = eol + 1
            continue
        c = body[i:i + 1]
        at_line_start = False
        if c == b"\n":
            out += c
            i += 1
            at_line_start = True
            if heredocs and not in_single and not in_double and heredoc is None:
                heredoc = heredocs.pop(0)
            continue
        if in_single:
            if c == b"'":
                in_single = False
            elif at_usr(i):
                rep, used = _shell_usr_repl(body, i, appdir, True)
                changed |= rep != body[i:i + used]
                out += rep
                i += used
                continue
            out += c
            i += 1
            continue
        if c == b"\\":
            out += body[i:i + 2]
            i += 2
            continue
        if c == b'"':
            in_double = not in_double
        elif c == b"'" and not in_double:
            in_single = True
        elif c == b"#" and not in_double and (i == 0 or body[i - 1:i] in b" \t\n;&|("):
            eol = body.find(b"\n", i)
            eol = n if eol < 0 else eol
            out += body[i:eol]
            i = eol
            continue
        elif c == b"<" and not in_double and body.startswith(b"<<", i) and not body.startswith(b"<<<", i):
            m = _HEREDOC_RE.match(body, i)
            if m:
                heredocs.append((m.group(2), bool(m.group(1))))
                out += m.group(0)
                i = m.end()
                continue
        elif at_usr(i) or at_etc(i):
            fn = _shell_usr_repl if at_usr(i) else _shell_etc_repl
            rep, used = fn(body, i, appdir, False)
            changed |= rep != body[i:i + used]
            out += rep
            i += used
            continue
        out += c
        i += 1
    if not changed:
        return data
    patched = bytes(out)
    if ("${" + SHELL_USR_VAR + "}").encode() in patched:
        up = "/".join([".."] * len(Path(rel_path).parent.parts)) or "."
        setter = (f'{SHELL_USR_VAR}="${{PYDEB2AI_USR:-$(dirname "$(readlink -f "$0")")/{up}/usr}}"'
                  "  # pydeb2ai: this AppImage's usr/\n").encode()
        head += setter
    return head + patched


# A Tcl script started by sh (tkrev, v1.1.18): `# ... \` then `exec wish "$0" ...`. Tcl
# reads the backslash line and the exec line as one comment; sh runs the exec.
# v1.1.23 (WordNet's wnb): sh may run several such lines, `/usr/lib/wordnet/wishwn "$0" &`
# then `exec true`; each follows a comment line that ends in a backslash.
_TCL_IN_SH_RE = re.compile(
    rb"\A#![^\n]*\n(?:(?:#[^\n]*\n)*?#[^\n]*\\\n[^\n]*\n)*?(?:#[^\n]*\n)*?#[^\n]*\\\n[ \t]*exec[ \t][^\n]*\n")
_TCL_SH_LINE_USR_RE = re.compile(rb"(?<![A-Za-z0-9_.+/$-])/usr(/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*)")
_TCL_ETC_RE = re.compile(rb"(?<![A-Za-z0-9_.+/$-])/etc/([A-Za-z0-9][A-Za-z0-9_.+-]*)(?=/)")
_TCL_USR_RE = re.compile(rb"(?<![A-Za-z0-9_.+/$-])/usr(?=/(?:share|lib|bin|games)(?![A-Za-z0-9_.+-]))")


def binpatch_tcl_in_sh(data: bytes, rel_path: str, appdir: Optional[Path]) -> Optional[bytes]:
    """Relocate the /usr paths of a Tcl script that sh restarts with wish/tclsh (v1.1.18).

    The shell's `_pydeb2ai_usr=` line on line 2 was read by Tcl too, and tkrev stopped
    with "can't read PYDEB2AI_USR...". The sh part only runs `exec`, so the paths are
    rewritten in the Tcl part to `$::env(PYDEB2AI_USR)`, which a Tcl line right after the
    exec line sets from the script's own location when AppRun did not. Returns None when
    `data` is not such a script.
    """
    m = _TCL_IN_SH_RE.match(data)
    if not m or not re.search(rb"wish|tclsh", m.group(0)):
        return None
    head, body = data[:m.end()], data[m.end():]
    up = "/".join([".."] * len(Path(rel_path).parent.parts)) or "."
    if appdir is not None:
        # The lines sh runs (Tcl skips them): a bundled program such as WordNet's
        # /usr/lib/wordnet/wishwn is found from AppRun's PYDEB2AI_USR or the script's place.
        sh_usr = ('"${PYDEB2AI_USR:-$(dirname "$(readlink -f "$0")")/' + up + '/usr}"').encode()

        def sh_repl(mm: "re.Match[bytes]") -> bytes:
            """`/usr/<path>` -> the AppImage's usr/ when the AppDir has that path."""
            if (appdir / ("usr" + mm.group(1).decode("ascii", "replace"))).exists():
                return sh_usr + mm.group(1)
            return mm.group(0)
        lines = head.split(b"\n")
        head = b"\n".join([lines[0]] + [ln if ln.lstrip().startswith(b"#") else _TCL_SH_LINE_USR_RE.sub(sh_repl, ln)
                                         for ln in lines[1:]])
    new = _TCL_USR_RE.sub(b"$::env(PYDEB2AI_USR)", body)
    if appdir is not None:
        # The app's own /etc files it ships (tkrev's /etc/tkrev/tkrev_def.tcl holds its
        # defaults: "can't read cvscfg(vcspref)" without it).
        def etc(m: "re.Match[bytes]") -> bytes:
            """`/etc/<name>/...` -> the AppDir's etc/ when the AppDir has that dir."""
            name = m.group(1).decode("ascii", "replace")
            if (appdir / "etc" / name).exists():
                return b"$::env(PYDEB2AI_USR)/../etc/" + m.group(1)
            return m.group(0)
        new = _TCL_ETC_RE.sub(etc, new)
    if new == body:
        return data if head == data[:m.end()] else head + body
    setter = ("if {![info exists ::env(PYDEB2AI_USR)]} {set ::env(PYDEB2AI_USR) [file normalize "
              f"[file join [file dirname [file normalize [info script]]] {up}/usr]]}}"
              "  ;# pydeb2ai: this AppImage's usr/\n").encode()
    return head + setter + new


# A whole C string that names a program in usr/bin or usr/sbin (v1.1.25).
_C_PROGRAM_STRING_RE = re.compile(rb"(?<=\x00)/usr/s?bin/([A-Za-z0-9._+-]+)(?=\x00)")


def _bare_bundled_programs(data: bytes, appdir: Optional[Path]) -> bytes:
    """Turn `/usr/bin/<prog>` C strings into the bare `<prog>` in programs that set a child's folder (v1.1.25).

    VYM starts `/usr/bin/unzip` through QProcess with the working directory set to a
    temp dir; as `././/bin/unzip` that path was looked up there ("Couldn't start tool to
    decompress data"). A bare name is found through PATH, where AppRun puts the bundled
    usr/bin first; the string ends earlier and the rest becomes NUL bytes, so the file's
    layout stays the same. VYM also checks that the tool exists ("Couldn't find tar tool
    to zip data"), seen from usr/, so `usr/<prog>` links to it. Only for ELF programs that call QProcess::setWorkingDirectory,
    and only for programs the AppDir bundles.
    """
    if (appdir is None or not data.startswith(b"\x7fELF")
            or b"setWorkingDirectory" not in data or b"/usr/" not in data):
        return data

    def repl(m: "re.Match[bytes]") -> bytes:
        """The bare program name, padded with NULs, when the AppDir bundles it."""
        rel = m.group(0).decode("ascii")[1:]
        if m.group(1) == b"env" or not (appdir / rel).exists():
            return m.group(0)
        # VYM first checks that the file exists, relative to its folder, which is usr/
        # for binpatched programs: `usr/<prog> -> bin/<prog>` answers that check.
        link = appdir / "usr" / m.group(1).decode("ascii")
        if not link.exists() and not link.is_symlink():
            link.symlink_to(rel[len("usr/"):])
        return m.group(1) + b"\x00" * (len(m.group(0)) - len(m.group(1)))
    return _C_PROGRAM_STRING_RE.sub(repl, data)


def _binpatch_file_bytes(data: bytes, rel_path: str, appdir: Optional[Path]) -> bytes:
    """`binpatch_shell_script` for shell scripts, the same-length `_binpatch_bytes` otherwise."""
    if is_shell_script(data):
        tcl = binpatch_tcl_in_sh(data, rel_path, appdir)
        if tcl is not None:
            return tcl
        return binpatch_shell_script(data, rel_path, appdir)
    return _relocate_own_etc(_binpatch_bytes(_bare_bundled_programs(data, appdir), appdir), appdir)


# The app's own config dir in a binpatched program (v1.1.19, Amphetamine): the game
# reads /etc/amphetamine/amph.conf, which the AppImage ships but the host lacks, and
# crashed in fseek() on the NULL file. `/etc/<name>/` becomes the same-length
# `etc//<name>/`, read from usr/ (AppRun cd's there for binpatched files) through the
# usr/etc -> ../etc link that `link_usr_etc` adds. Dirs the host has keep their path.
_OWN_ETC_RE = re.compile(rb"(?<![A-Za-z0-9._/-])/etc/([A-Za-z0-9._+-]+)")


def _relocate_own_etc(data: bytes, appdir: Optional[Path], host_root: Path = Path("/")) -> bytes:
    """Point an ELF file's `/etc/<name>` at the AppImage's own etc/<name> (see above)."""
    if appdir is None or b"/etc/" not in data or not data.startswith(b"\x7fELF"):
        return data

    def repl(m: "re.Match[bytes]") -> bytes:
        """Relocate one match when its name is a dir the AppImage ships and the host lacks."""
        # The longest leading part of the name that the AppImage ships as etc/<name>:
        # Amphetamine keeps "/etc/amphetamine" in a fixed-size char array, so "rb" (the
        # next string) follows without a NUL.
        word = m.group(1).decode("ascii", "replace")
        for n in range(len(word), min(len(word), 3) - 1, -1):
            name = word[:n]
            if (appdir / "etc" / name).is_dir():
                if (host_root / "etc" / name).exists():
                    return m.group(0)
                return b"etc//" + m.group(1)
        return m.group(0)

    return _OWN_ETC_RE.sub(repl, data)


def link_usr_etc(appdir: Path) -> bool:
    """usr/etc -> ../etc, for programs whose own /etc/<name>/ became `etc//<name>/`."""
    link = appdir / "usr/etc"
    if link.exists() or link.is_symlink() or not (appdir / "etc").is_dir():
        return False
    link.symlink_to("../etc")
    return True


def write_stable_usr_marker(appdir: Path) -> None:
    """Ask AppRun for the stable usr/ link (PYDEB2AI_USR) that rewritten scripts use."""
    marker = appdir / STABLE_USR_MARKER
    if marker.exists():
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    name = appdir.name[:-len(".AppDir")] if appdir.name.endswith(".AppDir") else appdir.name
    name = re.sub(r"[^A-Za-z0-9._+-]", "_", name) or "app"
    marker.write_text(name + "\n", encoding="utf-8")


# Documentation-only trees removed by `prune_docs: true` (never needed at runtime by
# the verified recipes; apps whose built-in help lives in usr/share/doc, such as
# htmldoc, must leave prune_docs off and prune selectively in `script:`).
PRUNE_DOC_DIRS = (
    "usr/share/doc",
    "usr/share/man",
    "usr/share/info",
    "usr/share/lintian",
    "usr/share/bug",
)


def drop_python_sitecustomize_links(appdir: Path) -> List[str]:
    """Remove `usr/lib/python3.X/sitecustomize.py` links into the host's /etc.

    Debian/Ubuntu ship it as a link to `/etc/python3.X/sitecustomize.py` (Ubuntu's
    apport crash hook). Inside an AppImage the link resolves on the host, where that
    file is missing (trixie has no /etc/python3.14) or belongs to another Python.
    """
    removed: List[str] = []
    lib = appdir / "usr/lib"
    # Each python3* dir is checked directly: Python 3.9's glob skips dangling links.
    for link in sorted(d / "sitecustomize.py" for d in lib.glob("python3*") if d.is_dir()):
        # Only absolute links (into the host's /etc); a real file shipped by the package stays.
        if link.is_symlink() and os.readlink(link).startswith("/"):
            link.unlink()
            removed.append(link.relative_to(appdir).as_posix())
    if removed:
        log.info("Removed host-pointing Python sitecustomize link(s): %s", ", ".join(removed))
    return removed


def _keep_linked_doc_files(appdir: Path) -> List[str]:
    """Replace links from outside PRUNE_DOC_DIRS into them by the files they name (v1.1.15).

    Some packages keep data the app reads in usr/share/doc and link to it: Veusz's
    `usr/share/veusz/examples -> ../doc/veusz/examples` (its Examples menu stopped the
    start with "No such file or directory"), PyChess's `usr/share/pychess/LICENSE`
    (its main window stayed empty). Those files are copied to the link's place before
    the doc dirs go.
    """
    root = appdir.resolve()
    doc_roots = [(root / rel) for rel in PRUNE_DOC_DIRS]
    kept: List[str] = []
    for dirpath, dirnames, filenames in os.walk(appdir):
        here = Path(dirpath)
        rel_here = here.relative_to(appdir).as_posix()
        if any(rel_here == r or rel_here.startswith(r + "/") for r in PRUNE_DOC_DIRS):
            dirnames[:] = []
            continue
        for name in list(dirnames) + filenames:
            link = here / name
            if not link.is_symlink():
                continue
            try:
                target = link.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            if not any(d == target or d in target.parents for d in doc_roots):
                continue
            link.unlink()
            if target.is_dir():
                shutil.copytree(target, link, symlinks=True)
            else:
                shutil.copy2(target, link)
            kept.append(link.relative_to(appdir).as_posix())
    if kept:
        log.info("prune_docs: kept %s, which bundled links name (copied out of the doc dirs)",
                 ", ".join(kept))
    return kept


def fill_common_license_links(appdir: Path, host_root: Path = Path("/")) -> List[str]:
    """Give dangling links into usr/share/common-licenses the build host's text (v1.1.15).

    PyChess reads `usr/share/pychess/LICENSE -> ../common-licenses/GPL-3` for its About
    and log windows; base-files, which ships those texts, is never bundled, so the link
    dangled and PyChess's main window stayed empty ("No such file or directory"). The
    license file is copied from the building host (every Debian/Ubuntu has it).
    """
    filled: List[str] = []
    lic_dir = appdir / "usr/share/common-licenses"
    for dirpath, dirnames, filenames in os.walk(appdir / "usr"):
        for name in filenames + dirnames:
            link = Path(dirpath) / name
            if not link.is_symlink() or link.exists():
                continue
            try:
                target = os.readlink(link)
            except OSError:
                continue
            dest = Path(os.path.normpath(link.parent / target)) if not target.startswith("/") \
                else appdir / target.lstrip("/")
            try:
                rel = dest.relative_to(lic_dir)
            except ValueError:
                continue
            src = host_root / "usr/share/common-licenses" / rel
            if not src.is_file():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            filled.append(link.relative_to(appdir).as_posix())
    if filled:
        log.info("Copied the host's license text for %s (links into usr/share/common-licenses)",
                 ", ".join(filled))
    return filled


_ELF_DOC_NAME_RE = re.compile(rb"share/doc/([A-Za-z0-9][A-Za-z0-9_.+-]*)")


def elf_named_doc_dirs(appdir: Path) -> List[str]:
    """usr/share/doc/<name> dirs that a bundled program (not a library) names (v1.1.23)."""
    doc = appdir / "usr/share/doc"
    if not doc.is_dir():
        return []
    names: Set[str] = set()
    for sub in ("usr/bin", "usr/games", "usr/sbin", "usr/libexec", "usr/lib"):
        base = appdir / sub
        if not base.is_dir():
            continue
        files = base.iterdir() if sub != "usr/lib" else (
            p for d in base.iterdir() if d.is_dir() and not d.is_symlink() and not d.name.endswith("-linux-gnu")
            for p in d.iterdir())
        for p in files:
            try:
                if p.is_symlink() or not p.is_file() or ".so" in p.name or p.stat().st_size > 200 * 1024 * 1024:
                    continue
                with p.open("rb") as fh:
                    if fh.read(4) != b"\x7fELF":
                        continue
                data = p.read_bytes()
            except OSError:
                continue
            for m in _ELF_DOC_NAME_RE.finditer(data):
                name = m.group(1).decode("ascii", "replace").rstrip(".")
                # Only the program's own doc dir: bwrap's usage text names share/doc/bubblewrap.
                if name.lower() == p.name.lower() and (doc / name).is_dir() and not (doc / name).is_symlink():
                    names.add(name)
    return sorted(names)


def prune_doc_dirs(appdir: Path) -> List[str]:
    """Delete `PRUNE_DOC_DIRS` from the AppDir and return the ones that existed."""
    _keep_linked_doc_files(appdir)
    # v1.1.21: an app's own doc dir that its Perl code opens (Auto Multiple Choice's help).
    perl_docs = perl_named_doc_dirs(appdir)
    # v1.1.23: one that a bundled program names (massXpert 3 checks that
    # usr/share/doc/massxpert3 exists: "The initialization of the file system hierarchy failed").
    elf_docs = elf_named_doc_dirs(appdir)
    keep_docs = sorted(set(perl_docs) | set(elf_docs))
    removed: List[str] = []
    for rel in PRUNE_DOC_DIRS:
        target = appdir / rel
        if rel == "usr/share/doc" and keep_docs and target.is_dir() and not target.is_symlink():
            for child in sorted(target.iterdir()):
                if child.name in keep_docs:
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            log.info("prune_docs: kept usr/share/doc/%s, which the app's %s names",
                     ", usr/share/doc/".join(keep_docs),
                     "Perl code" if not elf_docs else ("programs" if not perl_docs else "Perl code and programs"))
            removed.append(rel + " (except the kept dirs)")
            continue
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        else:
            continue
        removed.append(rel)
    if removed:
        log.info("prune_docs: removed %s", ", ".join(removed))
    return removed


_RELOCATED_SHARE_DIR_RE = re.compile(rb"\./\./(/share/[A-Za-z0-9._+/-]+)")


def link_share_in_chdir_dirs(appdir: Path, patched: bytes, rel_p: str) -> List[str]:
    """Add a `share` link in each bundled data dir that a binpatched program may change into.

    A relocated `././/share/games/asylum` resolves from usr/, where AppRun starts the
    program. Games that change into their data dir and then name it again (v1.1.22:
    Asylum's `chdir("././/share/games/asylum")` twice, "Couldn't find resources directory")
    look for it inside itself. `<dir>/share -> <relative path to usr/share>` makes the
    same relative path work from there too. Only for programs that call chdir, only for
    directories the AppDir has, and never over an existing name. Returns the links made.
    """
    usr_share = appdir / "usr/share"
    made: List[str] = []
    seen: Set[str] = set()
    for m in _RELOCATED_SHARE_DIR_RE.finditer(patched):
        rel = m.group(1).decode("ascii", "replace").strip("/")
        if rel in seen:
            continue
        seen.add(rel)
        target = appdir / "usr" / rel
        if (not target.is_dir() or target.is_symlink() or target == usr_share
                or usr_share not in target.parents):
            continue
        link = target / "share"
        if link.exists() or link.is_symlink():
            continue
        link.symlink_to(os.path.relpath(usr_share, target))
        made.append(f"usr/{rel}/share")
    if made:
        log.info("binpatch_files: %s changes into its data dir: linked %s back to usr/share so "
                 "its relocated paths work from there too", rel_p, ", ".join(made))
    return made


_CONFIG_SUFFIXES = frozenset({".inp", ".conf", ".cfg", ".ini", ".rc"})


def relocate_named_config_files(appdir: Path, patched: bytes, rel_p: str) -> List[str]:
    """Relocate /usr paths in the text config files a binpatched program names (v1.1.22).

    projectM reads `././/share/projectM/config.inp`, whose `Preset Path = /usr/share/
    projectM/presets` still pointed at the host ("Playlist File Error"). Each bundled
    text file (under 1 MB, no NUL bytes) named by a relocated path gets the same
    same-length `././` treatment; the program reads it from usr/ like its own strings.
    Returns the files changed.
    """
    changed: List[str] = []
    seen: Set[str] = set()
    for m in _RELOCATED_SHARE_DIR_RE.finditer(patched):
        rel = m.group(1).decode("ascii", "replace").strip("/")
        if rel in seen:
            continue
        seen.add(rel)
        target = appdir / "usr" / rel
        if target.is_dir() and not target.is_symlink() and target != appdir / "usr/share":
            # A dir the program joins a file name to (projectM: `././/share/projectM` +
            # `/config.inp`): its own config files directly inside.
            files = [f for f in sorted(target.iterdir()) if f.suffix in _CONFIG_SUFFIXES]
        else:
            files = [target]
        for f in files:
            if not f.is_file() or f.is_symlink() or f.stat().st_size > 1 << 20:
                continue
            data = f.read_bytes()
            if b"\x00" in data or b"/usr/" not in data:
                continue
            new = _binpatch_bytes(data, appdir)
            if new != data:
                f.write_bytes(new)
                changed.append(f.relative_to(appdir).as_posix())
    if changed:
        log.info("binpatch_files: relocated /usr paths in %s, which %s reads",
                 ", ".join(changed), rel_p)
    return changed


def apply_binpatch_files(appdir: Path, patterns: Sequence[str]) -> int:
    """Relocate `/usr` -> `././` in the AppDir files matched by `patterns` only.

    The targeted alternative to global `binpatch: true`, safe under `bundle_libc: true`
    because the bundled glibc is never touched. Patterns are AppDir-relative globs
    (`usr/bin/gthumb`, `usr/lib/x86_64-linux-gnu/gthumb/extensions/*.so`). A pattern
    matching nothing is an error so recipe typos cannot silently produce a broken app.
    Returns the number of files modified.
    """
    count = 0
    appdir_resolved = appdir.resolve()
    patterns = list(patterns)
    queued = {p.strip().lstrip("/") for p in patterns}
    for pattern in patterns:
        rel = pattern.strip().lstrip("/")
        matches = sorted(p for p in appdir.glob(rel) if p.is_file() and not p.is_symlink())
        if not matches:
            raise RuntimeError(f"binpatch_files: pattern matched no regular file in AppDir: {pattern}")
        for p in matches:
            # A symlinked directory in the pattern must not lead the patch out of the AppDir.
            if appdir_resolved not in p.resolve().parents:
                raise RuntimeError(f"binpatch_files: refusing to patch outside AppDir: {p}")
            data = p.read_bytes()
            rel_p = p.relative_to(appdir).as_posix()
            patched = _binpatch_file_bytes(data, rel_p, appdir)
            if patched != data:
                p.write_bytes(patched)
                count += 1
                if is_shell_script(data):
                    write_stable_usr_marker(appdir)
                    log.info("binpatch_files: shell script %s now finds its /usr paths in the AppImage (%s)",
                             rel_p, _describe_usr_strings(data))
                    # A bundled shell launcher it runs by its /usr path gets the same
                    # treatment (v1.1.19): DavMail's davmail runs /usr/bin/davmail-server,
                    # another package's script, which runs /usr/bin/java.
                    for m in re.finditer(rb"/usr/(?:bin|sbin|games)/[A-Za-z0-9._+-]+", data):
                        target = m.group().decode("ascii")[1:]
                        tp = appdir / target
                        if (target not in queued and tp.is_file() and not tp.is_symlink()
                                and is_shell_script(tp.read_bytes()[:4096])):
                            queued.add(target)
                            patterns.append(target)
                else:
                    log.info("binpatch_files: relocated /usr -> ././ in %s (%s)", rel_p,
                             _describe_usr_strings(data))
                    if ".so" not in p.name:
                        # Programs only: a library's paths are its own (libasound's alsa dir).
                        if b"chdir" in data:
                            link_share_in_chdir_dirs(appdir, patched, rel_p)
                        relocate_named_config_files(appdir, patched, rel_p)
                    if b"etc//" in patched and b"etc//" not in data and link_usr_etc(appdir):
                        log.info("binpatch_files: %s reads its own /etc dir from the AppImage "
                                 "(usr/etc -> ../etc)", rel_p)
            else:
                log.debug("binpatch_files: no /usr strings in %s", p.relative_to(appdir))
    return count


# Every `/usr/...` path a shell script names, and the next character (v1.1.23).
_SH_USR_TOKEN_RE = re.compile(rb"(?<![A-Za-z0-9_.+/$-])/usr((?:/[A-Za-z0-9_.+-]+)*)(.?)")
# Dirs a script names to reach the host as a whole (`XDG_DATA_DIRS=/usr/share:...`):
# such a script keeps its paths.
_SH_SHARED_TOP_DIRS = frozenset({"", "/share", "/lib", "/lib64", "/include", "/local",
                                 "/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
                                 "/lib/i386-linux-gnu", "/share/applications", "/share/icons"})
# Where launcher scripts live; docs, translations and language-module dirs are left out.
_SH_SKIP_DIRS = ("usr/share/doc", "usr/share/man", "usr/share/info", "usr/share/locale",
                 "usr/share/help", "usr/lib/python3", "usr/share/python3", "usr/share/perl",
                 "usr/lib/pydeb2ai")


def _shell_script_relocatable(data: bytes, appdir: Path, host_root: Path) -> bool:
    """True when every /usr path of a shell script is safe to point at the AppImage.

    At least one path must name something the AppDir bundles (a program, data file or
    dir) other than a host command. A path only the host has (`/usr/share/zoneinfo`)
    or a whole shared dir (`/usr/share` alone) keeps the script as it is.
    """
    bundled = False
    for m in _SH_USR_TOKEN_RE.finditer(data):
        sub = m.group(1).decode("ascii", "replace").rstrip(".")
        nxt = m.group(2)
        if sub.startswith("/local") or sub in ("/bin/env",):
            continue
        if re.match(r"/s?bin/[^/]+$", sub) and not (appdir / ("usr" + sub)).exists():
            continue  # a host command, kept by binpatch_shell_script
        if sub in _SH_SHARED_TOP_DIRS and nxt != b"/":
            return False
        inside = appdir / ("usr" + sub)
        if inside.exists() or inside.is_symlink():
            if sub not in _SH_SHARED_TOP_DIRS and sub not in ("/bin", "/sbin", "/games"):
                bundled = True
            elif nxt == b"/":
                bundled = True  # `/usr/games/${DPBINARY}`
            continue
        if (host_root / ("usr" + sub)).exists():
            return False
    return bundled


# `dpkg-architecture -qDEB_HOST_MULTIARCH` (or -qDEB_HOST_ARCH) in backquotes or $( ).
_DPKG_ARCH_CALL_RE = re.compile(
    rb"(?:`|\$\()[ \t]*(?:/usr/bin/)?dpkg-architecture[ \t]+-q[ \t]*(DEB_HOST_MULTIARCH|DEB_HOST_ARCH)[ \t]*(?:2>[ \t]*/dev/null[ \t]*)?(?:`|\))")
_TRIPLET_DEB_ARCH = {"x86_64-linux-gnu": "amd64", "aarch64-linux-gnu": "arm64", "i386-linux-gnu": "i386",
                     "arm-linux-gnueabihf": "armhf", "riscv64-linux-gnu": "riscv64"}


def fix_dpkg_architecture_calls(appdir: Path) -> List[str]:
    """Replace `dpkg-architecture -q...` in bundled shell launchers by its fixed value (v1.1.25).

    Geotranz's launcher sets `ARCH="`dpkg-architecture -qDEB_HOST_MULTIARCH`"`. The
    bundled dpkg-architecture is a Perl script from the app's release that the host's
    perl ran with the bundled XS modules ("Perl API version v5.42.0 of List::Util does not
    match v5.40.0"), so ARCH was empty and the launcher stopped ("could not find
    libjnimsp_ccs.so library"). An AppImage is built for one architecture, so the answer
    is known: the triplet of the AppDir's usr/lib/<triplet>. Returns the changed files.
    """
    triplets = [d.name for d in sorted((appdir / "usr/lib").glob("*-linux-gnu*")) if d.is_dir()]
    triplet = next((t for t in triplets if t in _TRIPLET_DEB_ARCH), "")
    if not triplet:
        return []
    values = {b"DEB_HOST_MULTIARCH": triplet.encode(), b"DEB_HOST_ARCH": _TRIPLET_DEB_ARCH[triplet].encode()}
    changed: List[str] = []
    for sub in ("usr/bin", "usr/sbin", "usr/games", "usr/share", "usr/lib", "usr/libexec"):
        base = appdir / sub
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(appdir).as_posix()
            if any(rel.startswith(d) for d in _SH_SKIP_DIRS):
                continue
            try:
                if p.is_symlink() or not p.is_file() or p.stat().st_size > 1024 * 1024:
                    continue
                with p.open("rb") as fh:
                    head = fh.read(128)
                if not is_shell_script(head):
                    continue
                data = p.read_bytes()
            except OSError:
                continue
            if b"dpkg-architecture" not in data:
                continue
            new = _DPKG_ARCH_CALL_RE.sub(lambda m: values[m.group(1)], data)
            if new != data:
                mode = p.stat().st_mode
                p.write_bytes(new)
                os.chmod(p, stat.S_IMODE(mode))
                changed.append(rel)
    if changed:
        log.info("Shell launchers use the fixed architecture (%s) instead of running dpkg-architecture: %s",
                 triplet, ", ".join(changed[:6]))
    return changed


def relocate_bundled_shell_scripts(appdir: Path, host_root: Path = Path("/")) -> List[str]:
    """Point the /usr paths of bundled shell launchers at the AppImage (v1.1.23); return them.

    Drafts list the shell scripts they find in binpatch_files, but only for paths the
    app's own package ships, and not every script: Nexuiz's usr/games/nexuiz runs
    `/usr/games/darkplaces -basedir /usr/share/games/nexuiz` (other packages), WordNet's
    usr/bin/wnb runs the Tcl script usr/share/wordnet/bin/wnb, which sh restarts as
    /usr/lib/wordnet/wishwn, and Display Dhammapada's bash launcher reads
    /usr/share/games/fortunes. Each executable shell script under usr/ whose /usr paths
    the AppDir all has (see `_shell_script_relocatable`) gets the same relocation as a
    binpatch_files entry; one that already has it is left alone.
    """
    usr = appdir / "usr"
    if not usr.is_dir():
        return []
    changed: List[str] = []
    # The runtime's own dir name (java-25-openjdk-amd64), which launchers grep for "jdk".
    java_alt = next((p.relative_to(appdir / "usr").as_posix() for p in sorted((appdir / "usr/lib/jvm").glob("*/bin/java"))
                     if p.parts[-3] != "default-java" and p.is_file() and not p.is_symlink()), "") \
        if (appdir / "usr/lib/jvm").is_dir() else ""
    for p in sorted(usr.rglob("*")):
        try:
            if p.is_symlink() or not p.is_file() or not os.access(p, os.X_OK):
                continue
            if p.stat().st_size > 1024 * 1024:
                continue
        except OSError:
            continue
        rel = p.relative_to(appdir).as_posix()
        if any(rel == d or rel.startswith(d) for d in _SH_SKIP_DIRS):
            continue
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if not is_shell_script(data):
            continue
        orig = data
        if java_alt and b"/etc/alternatives/java" in data:
            # v1.1.23 (JFractionLab): `ls -l /etc/alternatives/java | grep jdk` finds the
            # host's runtime; the bundled usr/bin/java link names the bundled JDK.
            data = data.replace(b"/etc/alternatives/java", b"/usr/" + java_alt.encode())
            if b"PYDEB2AI_USR" in orig:
                data = orig.replace(b"/etc/alternatives/java",
                                    ("${" + SHELL_USR_VAR + "}/" + java_alt).encode())
                mode = p.stat().st_mode
                p.write_bytes(data)
                os.chmod(p, mode)
                changed.append(rel)
                continue
        if b"PYDEB2AI_USR" in data:
            continue
        # v1.1.25 (OpenRefine's refine): the app's own /etc files, which the AppImage ships.
        own_etc = any(own_etc_entry(appdir, m.group(1).decode("ascii", "replace").rstrip("."))
                      for m in _SH_ETC_RE.finditer(data))
        if b"/usr" not in data and not own_etc:
            continue
        if not _shell_script_relocatable(data.split(b"\n", 1)[1] if b"\n" in data else b"", appdir, host_root):
            if not own_etc:
                continue
            new = binpatch_shell_script(data, rel, appdir, usr=False)
        else:
            new = _binpatch_file_bytes(data, rel, appdir)
        if new != orig:
            mode = p.stat().st_mode
            p.write_bytes(new)
            os.chmod(p, mode)
            changed.append(rel)
    if changed:
        write_stable_usr_marker(appdir)
        log.info("Relocated the /usr paths of %d bundled shell script(s) to the AppImage: %s",
                 len(changed), ", ".join(changed[:12]) + (" ..." if len(changed) > 12 else ""))
    return changed


def apply_binpatch(appdir: Path) -> int:
    """Replace /usr with ././ inside usr/ files (preserving /usr/bin/env).

    `././` has the same byte length as `/usr`, so ELF string tables and offsets stay
    valid; at runtime AppRun does `cd "$HERE/usr"` so `././share/...` resolves inside
    the AppDir. Never combine with `bundle_libc: true` (it would corrupt the bundled
    glibc's own paths); use targeted `sed` on the app binaries instead.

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
            # Scripts keep their unbundled /usr/bin commands (v1.1.9); other files are
            # patched as before.
            if is_shell_script(data):
                patched = binpatch_shell_script(data, p.relative_to(appdir).as_posix(), appdir)
            else:
                patched = _binpatch_bytes(data)
            if patched != data:
                p.write_bytes(patched)
                count += 1
                if is_shell_script(data):
                    write_stable_usr_marker(appdir)
    log.info("Applied binpatch (/usr -> ././) to %d file(s)", count)
    return count


_UNION_PRELOAD_URLS = (
    "https://raw.githubusercontent.com/project-portable/libunionpreload/master/libunionpreload.c",
    "https://raw.githubusercontent.com/mikix/deb2snap/master/src/preload.c",
)


def build_union_preload(appdir: Path) -> None:
    """Download and compile libunionpreload.so for union: true recipes.

    The preload library overlays the AppDir onto `/` for file lookups. The upstream
    source is the deb2snap preload with its `SNAP*` identifiers renamed to `UNION*`.
    """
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
    # Longest names first, so SNAPPY is not turned into UNIONPY.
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
    host_keep: Optional[Dict[str, str]] = None,
) -> int:
    """Remove system libraries listed in excludelist (honoring bundle_libc & include_libs).

    `host_keep` (soname -> reason) are libraries the host check (v1.0.48) keeps
    because the host's copy is missing or too old.

    Also drops development leftovers (`usr/include`, `cmake`, `pkgconfig`, `*.la`).
    Anything under `usr/optional/` is preserved (AppImageKit's optional-lib convention).
    A blacklisted symlink also removes its in-AppDir target so no orphan remains.
    """
    keep = set(include_libs)
    matched_keep = set()
    blacklist: List[str] = []
    if not excludelist_path.is_file():
        log.warning("excludelist not found at %s (no libraries pruned)", excludelist_path)
    for lib in read_list_file(excludelist_path):
        # Under bundle_libc glibc is part of the bundle, never pruned.
        if bundle_libc and lib in LIBC_LIBS:
            continue
        if lib in keep:
            # Log each kept library once, even if a list names it twice.
            if lib not in matched_keep:
                log.info("Keeping excluded library (recipe override): %s", lib)
            matched_keep.add(lib)
            continue
        if host_keep and lib in host_keep:
            if lib not in matched_keep:
                log.info("Keeping excluded library (host check): %s: %s", lib, host_keep[lib])
            matched_keep.add(lib)
            continue
        blacklist.append(lib)
    for lib in sorted(keep - matched_keep - set(host_keep or ())):
        log.debug("include_libs entry not in excludelist (no-op): %s", lib)

    blacklist_set = set(blacklist)
    appdir_resolved = appdir.resolve()
    removed = 0

    # Remove every file or symlink named like a blacklisted library, wherever it is (the list is
    # collected first because entries are deleted while walking).
    for p in list(appdir.rglob("*")):
        # Cheap name check first: almost every file is not blacklisted.
        if p.name not in blacklist_set:
            continue
        if "usr/optional" in p.relative_to(appdir).as_posix():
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

    # Headers, CMake/pkg-config files and libtool archives are only needed to compile against
    # the libraries, never to run them.
    for dev_dir in ("usr/include", "usr/lib/cmake", "usr/lib/pkgconfig"):
        dp = appdir / dev_dir
        if dp.exists():
            shutil.rmtree(dp, ignore_errors=True)
    kept_la = 0
    for la in appdir.rglob("*.la"):
        if not (la.is_file() or la.is_symlink()):
            continue
        if not _is_plain_lib_dir(la.parent.relative_to(appdir).as_posix()):
            # A libtool archive in a module directory is how libltdl finds the module:
            # ImageMagick opens `coders/png.la`, and without the .la files it could read
            # no image format at all ("no decode delegate", v1.1.4). Only the ones next to
            # the shared libraries themselves are build-time leftovers. `installed=yes`
            # makes libltdl try the compiled-in libdir first, which loaded the HOST's
            # ImageMagick coders when the host had them; with `installed=no` it opens the
            # module next to the .la file.
            kept_la += 1
            if la.is_file() and not la.is_symlink():
                text = la.read_bytes()
                fixed = re.sub(rb"(?m)^installed=yes$", b"installed=no", text)
                if fixed != text:
                    la.write_bytes(fixed)
            continue
        la.unlink(missing_ok=True)
    if kept_la:
        log.info("Kept %d libtool module file(s) (*.la outside the library dirs; libltdl loads "
                 "modules through them)", kept_la)

    log.info("Removed %d blacklisted library file(s)/symlink(s)", removed)
    return removed


def _is_plain_lib_dir(rel: str) -> bool:
    """True for `usr/lib`, `usr/lib64`, `lib`, `lib64` and their `<triplet>` subdirs."""
    parts = rel.split("/")
    if parts and parts[0] == "usr":
        parts = parts[1:]
    if not parts or parts[0] not in ("lib", "lib64", "lib32"):
        return False
    if len(parts) == 1:
        return True
    return len(parts) == 2 and parts[1].endswith(("-linux-gnu", "-linux-gnueabihf", "-linux-gnuabi64"))


def normalize_permissions(appdir: Path) -> None:
    """Ensure AppDir files/directories are world-readable/traversable (chmod -R a+rX).

    Some .debs ship 0700 dirs or 0600 files; SquashFS preserves modes, so without
    this an AppImage run by another user (or under a FUSE mount) could fail to read them.

    Also clears setuid/setgid bits on files. AppImages are mounted `nosuid`, so the bits
    never grant privileges, and appimagetool warns about every such file (and says the
    warning may become a build error). They arrive via dependency chains such as
    polkit -> PAM (`usr/sbin/unix_chkpwd`, `pam_extrausers_chkpwd`, seen in Kate).
    """
    cleared: List[str] = []
    for dirpath, _dirnames, filenames in os.walk(appdir):
        dp = Path(dirpath)
        try:
            mode = dp.stat().st_mode
            # Directories: readable and traversable by everyone.
            os.chmod(dp, mode | 0o555)
        except OSError:
            pass
        for fname in filenames:
            fp = dp / fname
            if fp.is_symlink():
                continue
            try:
                mode = fp.stat().st_mode
                # Files: readable by everyone, executable by everyone if executable by anyone;
                # setuid/setgid dropped.
                extra = 0o444 | (0o111 if (mode & 0o111) else 0)
                new_mode = (mode | extra) & ~(stat.S_ISUID | stat.S_ISGID)
                if mode & (stat.S_ISUID | stat.S_ISGID):
                    cleared.append(fp.relative_to(appdir).as_posix())
                os.chmod(fp, new_mode)
            except OSError:
                pass
    if cleared:
        log.info("Cleared setuid/setgid bits (AppImages mount nosuid): %s", ", ".join(sorted(cleared)))


# --- Absolute links to bundled files (v1.1.3) ---------------------------------------------

def bypass_qtchooser(appdir: Path) -> List[str]:
    """Point `usr/bin/<tool>` links to qtchooser at the real Qt tool the AppDir ships.

    qtchooser picks the Qt version from `/usr/lib/<triplet>/qtchooser/*.conf`, which names
    /usr paths, so in an AppImage it fails ("could not open config file .../default.conf",
    v1.1.22: lomiri-tfamanager-app runs `qmlscene`). Each link is replaced by a relative
    one to `usr/lib/qt5/bin/<tool>` (or qt6, qt4), when that exists. Returns the tools.
    """
    usr_bin = appdir / "usr/bin"
    if not usr_bin.is_dir():
        return []
    made: List[str] = []
    for link in sorted(usr_bin.iterdir()):
        if not link.is_symlink() or os.path.basename(os.readlink(link)) != "qtchooser":
            continue
        for qt in ("qt5", "qt6", "qt4"):
            real = appdir / "usr/lib" / qt / "bin" / link.name
            if real.is_file() and not real.is_symlink():
                link.unlink()
                link.symlink_to(os.path.relpath(real, usr_bin))
                made.append(link.name)
                break
    if made:
        log.info("usr/bin %s: linked to the real Qt tool(s), not qtchooser (it reads /usr config files)",
                 ", ".join(made))
    return made


def relativize_bundled_links(appdir: Path, host_root: Path = Path("/")) -> List[str]:
    """Make symlinks whose absolute `/usr/...` target is bundled point at the bundled copy.

    Debian packages link shared files by their installed path: wesnoth-data's
    `usr/share/games/wesnoth/1.18/fonts/Lato-Black.ttf -> /usr/share/fonts/truetype/lato/
    Lato-Black.ttf`. In an AppImage such a link resolves on the host, which may not have
    the font; the AppDir has it (fonts-lato is bundled). Only `/usr` targets are changed:
    the `usr/lib/ssl -> /etc/ssl` links point at the host on purpose. Returns the
    AppDir-relative links changed.

    v1.1.21: a link to an `/etc` file the AppDir has and the build host lacks also
    points at the bundled copy. Filius reads `usr/share/filius/config/filius.ini ->
    /etc/filius.ini` through its class path; on a host without Filius it stopped with
    a NullPointerException. Directories and files the host has (/etc/ssl) stay.
    """
    changed: List[str] = []
    root = appdir.resolve()
    for path in sorted(appdir.rglob("*")):
        if not path.is_symlink():
            continue
        try:
            target = os.readlink(path)
        except OSError:
            continue
        if target.startswith("/etc/"):
            inside = appdir / target.lstrip("/")
            if (not inside.is_file() or inside.is_symlink()
                    or (host_root / target.lstrip("/")).exists()):
                continue
        elif not target.startswith("/usr/"):
            continue
        inside = appdir / target.lstrip("/")
        if not (inside.exists() or inside.is_symlink()):
            continue
        try:
            inside.resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        new_target = os.path.relpath(inside, path.parent)
        path.unlink()
        path.symlink_to(new_target)
        changed.append(path.relative_to(appdir).as_posix())
    if changed:
        shown = changed[:6] + (["..."] if len(changed) > 6 else [])
        log.info("%d absolute link(s) to bundled files now point inside the AppImage: %s",
                 len(changed), ", ".join(shown))
    return changed


# --- Programs that must run as root (v1.1.3) ----------------------------------------------

ROOT_LAUNCHER_NAME = "pydeb2ai-run-as-root"


def render_root_launcher(program: str) -> str:
    """POSIX sh launcher that starts AppDir-relative `program` as root.

    GParted's and GSmartControl's own launchers run `pkexec /usr/sbin/<app>`, the host's
    path, so the bundled program never ran. Root cannot enter the user's FUSE mount of
    the AppImage, so pkexec starts the AppImage file itself with
    `--appimage-extract-and-run` (or the AppDir's AppRun when run unpacked), and the
    launcher, now root, runs the program with AppRun's environment.
    """
    prog = program.strip().lstrip("/")
    return (
        "#!/bin/sh\n"
        f"# pydeb2ai root launcher (recipe root_launcher: {prog}, v1.1.3).\n"
        "# As root: run the program. Otherwise ask pkexec to start the AppImage as root.\n"
        "# PYDEB2AI_ROOT_LAUNCHER_AS_USER=1 runs it as the user (the build's smoke test).\n"
        'HERE="$(dirname "$(readlink -f "$0")")/../.."\n'
        f'PROG="$HERE/{prog}"\n'
        'if [ "$(id -u)" = 0 ] || [ -n "${PYDEB2AI_ROOT_LAUNCHER_AS_USER:-}" ]; then exec "$PROG" "$@"; fi\n'
        "if ! command -v pkexec >/dev/null 2>&1; then\n"
        '  echo "pkexec not found: start this AppImage as root (sudo -E) to use all of it" >&2\n'
        '  exec "$PROG" "$@"\n'
        "fi\n"
        'if [ -n "${APPIMAGE:-}" ]; then\n'
        '  set -- "$APPIMAGE" --appimage-extract-and-run "$@"\n'
        "else\n"
        '  set -- "$HERE/AppRun" "$@"\n'
        "fi\n"
        'exec pkexec --disable-internal-agent env DISPLAY="${DISPLAY:-}" '
        'XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}" LANG="${LANG:-C.UTF-8}" "$@"\n'
    )


def install_root_launcher(appdir: Path, desktop: Path, program: str) -> bool:
    """Write usr/bin/pydeb2ai-run-as-root for `program` and start it from every `Exec=`
    of the root .desktop file (field codes and arguments are kept). Returns True when
    installed; a program missing from the AppDir is an error (recipe typo)."""
    prog = program.strip().lstrip("/")
    if not prog:
        return False
    target = appdir / prog
    if not target.is_file():
        raise RuntimeError(f"root_launcher: {prog} is not a file in the AppDir")
    launcher = appdir / "usr/bin" / ROOT_LAUNCHER_NAME
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(render_root_launcher(prog), encoding="utf-8")
    launcher.chmod(0o755)
    lines = desktop.read_text(encoding="utf-8", errors="replace").splitlines()
    out: List[str] = []
    for line in lines:
        if line.startswith("Exec="):
            _prog, rest = _exec_first_word(line[5:])
            line = f"Exec={ROOT_LAUNCHER_NAME} {rest}".rstrip()
        out.append(line)
    desktop.write_text("\n".join(out) + "\n", encoding="utf-8")
    log.info("root_launcher: %s starts %s as root (pkexec asks for the password)",
             desktop.name, prog)
    return True
