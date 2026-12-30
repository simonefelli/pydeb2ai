"""Version/glibc detection and Type 2 AppImage packaging.

Two backends share the same pre/post steps (glibc scan + `.glibcX.Y` version tag,
TTY progress streaming, output placement):
  - `appimagetool`: SquashFS + AppImage/type2-runtime (default)
  - `uruntime`: DwarFS via VHSgunzo/uruntime (`--runtime uruntime` / `--dwarfs`)
"""

import errno
import logging
import mmap
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple

# PTY support (live progress bars) is POSIX-only; without these modules the packaging tools
# simply run with captured output.
try:
    import fcntl
    import pty
    import struct
    import termios
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]
    pty = None  # type: ignore[assignment]
    struct = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]

from .tools import appimagetool_name, fetch_pinned_tool, runtime_name, uruntime_name
from .debver import version_sort_key

log = logging.getLogger("pydeb2ai.packager")

# Versioned glibc symbol references embedded in ELF `.gnu.version_r` string tables.
_GLIBC_RE = re.compile(rb"GLIBC_(2\.[0-9]+(?:\.[0-9]+)?)")
# The glibc version in the first line of `ldd --version` ('ldd (Debian GLIBC 2.41-12) 2.41').
_HOST_GLIBC_RE = re.compile(r"\b(2\.[0-9]+(?:\.[0-9]+)?)\b")
# A shared-library file name: '.so' at the end or followed by a version ('libfoo.so.1.2').
_SO_RE = re.compile(r"\.so(?:\.|$)")
# ANSI escape sequences: CSI (ESC [ ... final byte) and OSC (ESC ] ... BEL) as written by
# progress bars and terminal titles.
_ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^]*)")
# Progress lines of mksquashfs ('[====/   ] 120/450  26%'), mkdwarfs and appimagetool, shown
# live on a terminal as one fixed-width bar.
_PROGRESS_RE = re.compile(r"(?:\[=+[-\\|/]\s*\]\s*\d+/\d+\s+\d+%|\b\d+%\s*\[|creating filesystem|\[#[+-= ]*\]\s*\d+%|^=+[= ]*=?\s*\d+%\s*[-\\|/]?$)")


def extract_version_from_deb_name(deb_name: str) -> str:
    """Extract clean AppImage version string from a .deb filename.

    `qgis_1%3a3.44.16+18trixie-1_amd64.deb` -> `3.44.16+18trixie`: drops the
    URL-encoded epoch, the Debian revision, `~` pre-release/backport suffixes
    and `+dfsg`/`.dfsg` repack markers.
    """
    # <package>_<version>_<arch>.deb: the version is the second field.
    parts = deb_name.split("_")
    ver = parts[1] if len(parts) >= 2 else deb_name
    # Debian's `X~reallyY` / `X+reallyY` convention means "this package is
    # really upstream Y, numbered X only so it sorts above a version that
    # must be replaced" (e.g. Ubuntu's `foliate_4.~really3.3.0-1build1`).
    # Use the real version; cutting at `~` alone would leave a bare `4.`.
    really = re.search(r"[~+]really", ver)
    if really:
        ver = ver[really.end():]
    # Drop pre-release/backport suffixes (~rc1, ~bpo13+1), the Debian revision (-1ubuntu2), a
    # URL-encoded epoch (1%3a) and Debian repack markers.
    ver = ver.split("~", 1)[0]
    ver = ver.split("-", 1)[0]
    ver = re.sub(r"^[0-9]+%3a", "", ver)
    # A repack marker can carry a number (gnuplot 6.0.2+dfsg1, Shotcut 26.1.30+ds): before
    # v1.1.2 only the letters went, so gnuplot became "6.0.21".
    ver = re.sub(r"[.+](?:dfsg|ds|repack)[0-9]*(?![A-Za-z])", "", ver)
    return ver


def detect_version(work_dir: Path, lowerapp: str, active_debs: Sequence[str]) -> str:
    """Determine application version from VERSION file, active_debs, or cached .debs.

    Priority: `<work_dir>/VERSION` (written by recipe scripts) > the last active
    `<lowerapp>_*.deb` of this build > the highest-versioned cached `<lowerapp>_*.deb`.
    """
    ver_file = work_dir / "VERSION"
    if ver_file.is_file():
        return ver_file.read_text(encoding="utf-8", errors="replace").strip()

    chosen: Optional[str] = None
    prefix = f"{lowerapp}_"
    # The last matching .deb of this build wins; active_debs is in download order.
    for deb in active_debs:
        if deb.startswith(prefix):
            chosen = deb

    # No active .deb (e.g. a rerun that reuses cached files): take the highest version among the
    # cached ones.
    if not chosen:
        matches = [p.name for p in work_dir.glob(f"{prefix}*.deb") if p.is_file()]
        if matches:
            chosen = max(matches, key=lambda n: version_sort_key(extract_version_from_deb_name(n)))

    if not chosen:
        log.warning("Version could not be determined from .deb; defaulting to '0.0'")
        return "0.0"

    ver = extract_version_from_deb_name(chosen)
    log.info("Detected version: %s (from %s)", ver, chosen)
    return ver


def detect_glibc_needed(appdir: Path) -> str:
    """Scan ELF libraries and executables in AppDir for highest required GLIBC_2.x symbol.

    Files are memory-mapped instead of read into RAM: AppDirs routinely contain
    100+ MB libraries (QtWebEngine, LLVM), and mmap lets the regex scan pages
    lazily without copying them into the Python heap.
    """
    versions = set()
    for p in appdir.rglob("*"):
        if not p.is_file() or p.is_symlink():
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        # Only libraries and executables can carry glibc version references; data files are
        # skipped without being opened.
        is_so = bool(_SO_RE.search(p.name))
        is_exec = bool(st.st_mode & 0o111)
        if not (is_so or is_exec) or st.st_size < 4:
            continue
        try:
            with open(p, "rb") as f:
                if f.read(4) != b"\x7fELF":
                    continue
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    # A plain byte search finds the version names in .gnu.version_r without
                    # parsing the ELF structure; it may also match string literals, which only
                    # errs on the side of a higher label.
                    for m in _GLIBC_RE.finditer(data):
                        versions.add(m.group(1).decode("ascii"))
        except (OSError, ValueError):
            continue

    if not versions:
        return ""
    return max(versions, key=version_sort_key)


def parse_host_glibc_version(ldd_first_line: str) -> str:
    """Extract numeric glibc version (e.g. '2.41') from `ldd --version` output."""
    if not ldd_first_line:
        return ""
    matches = _HOST_GLIBC_RE.findall(ldd_first_line)
    # The last number on the line is the version itself (the first may be part of the Debian
    # package version).
    return matches[-1] if matches else ""


def warn_if_glibc_mismatch(
    glibc_needed: str,
    host_glibc: str,
    bundle_libc: bool,
) -> bool:
    """Emit a build-time warning if AppDir needs a newer glibc than host without bundle_libc."""
    if bundle_libc or not glibc_needed:
        return False
    host_ver = parse_host_glibc_version(host_glibc)
    if not host_ver:
        return False
    # Debian ordering compares 2.9 < 2.10 correctly, which a plain string comparison would not.
    if version_sort_key(glibc_needed) > version_sort_key(host_ver):
        log.warning(
            "AppDir requires GLIBC_%s, which is newer than host glibc %s. "
            "Add 'bundle_libc: true' to your recipe (or pass --bundle-libc) so the AppImage can run on this host.",
            glibc_needed,
            host_ver,
        )
        return True
    return False


def _versioned_label(
    appdir: Path, version: str, host_glibc: str, bundle_libc: bool, env: Dict[str, str]
) -> str:
    """Scan the AppDir's glibc needs, warn on host mismatch, and return the version label.

    The label is `<version>.glibc<X.Y>` (pkg2appimage convention, so users can tell
    which hosts can run the AppImage) unless `NO_GLIBC_VERSION` is set in the env.
    """
    glibc_ver = detect_glibc_needed(appdir)
    warn_if_glibc_mismatch(glibc_ver, host_glibc, bundle_libc)
    if "NO_GLIBC_VERSION" in env or not glibc_ver:
        return version
    return f"{version}.glibc{glibc_ver}"


# How many of the tool's last output lines a failure shows on the console (v1.1.1).
_TOOL_FAILURE_TAIL = 6


def _raise_tool_failure(tag: str, rc: int, raw_output: str) -> None:
    """Log the packaging tool's output and raise with its last lines in the message.

    The full, unfiltered output goes to the debug log. Only the last lines (where
    appimagetool and uruntime say what went wrong) are ERROR lines: before v1.1.1 every
    line was, so the Links2 failure showed 153 "warnings" (one per architecture-check
    line) and the recap's first eight lines said nothing about the missing icon.
    """
    lines = [line.rstrip() for line in raw_output.replace("\r\n", "\n").splitlines() if line.strip()]
    for line in lines:
        log.debug("[%s] %s", tag, line)
    tail = lines[-_TOOL_FAILURE_TAIL:]
    if len(lines) > len(tail):
        log.error("[%s] last %d of %d output lines (all of them are in the debug log):",
                  tag, len(tail), len(lines))
    for line in tail:
        log.error("[%s] %s", tag, line)
    reason = f": {tail[-1]}" if tail else ""
    for line in reversed(tail):
        # appimagetool ends with advice ("For example, you could put ..."); name the error.
        low = line.lower()
        if any(word in low for word in ("not found", "error", "failed", "cannot", "missing")):
            reason = f": {line}"
            break
    raise RuntimeError(f"{tag} failed with exit code {rc}{reason}")


def _log_tool_output(tag: str, raw_output: str) -> None:
    """Log successful packaging output at DEBUG level with progress/TUI noise removed."""
    for line in _filter_appimagetool_debug_lines(raw_output):
        log.debug("[%s] %s", tag, line)


def ensure_appimagetool(work_dir: Path, system_arch: str, cache_dir: Path) -> Path:
    """Return path to executable appimagetool (PATH -> work_dir -> pinned, verified download)."""
    # Look-up order: an appimagetool on PATH, one next to the recipe (work_dir), then the
    # pinned release (cached in ~/.cache/pydeb2ai, SHA256-checked on every use).
    in_path = shutil.which("appimagetool")
    if in_path:
        return Path(in_path)

    local_tool = work_dir / "appimagetool"
    if local_tool.is_file() and os.access(local_tool, os.X_OK):
        return local_tool.resolve()

    # Pinned release, SHA256-checked on download and on every cached use (tools.py).
    return fetch_pinned_tool(appimagetool_name(system_arch), cache_dir)


def ensure_runtime_file(system_arch: str, cache_dir: Path) -> Path:
    """Return the AppImage type2 runtime that `appimagetool` puts at the head of the AppImage.

    Without `--runtime-file`, appimagetool downloads the runtime from the moving
    "continuous" release on every build, unchecked, so the same recipe could get a
    different runtime from one day to the next (v1.0.63). PYDEB2AI_RUNTIME_FILE names
    another runtime file to use instead (the user's choice, not checked).
    """
    own = os.environ.get("PYDEB2AI_RUNTIME_FILE", "").strip()
    if own:
        path = Path(own).expanduser()
        if not path.is_file():
            raise RuntimeError(f"PYDEB2AI_RUNTIME_FILE={own} is not a file")
        log.info("Using the AppImage runtime from PYDEB2AI_RUNTIME_FILE: %s", path)
        return path.resolve()
    return fetch_pinned_tool(runtime_name(system_arch), cache_dir)


def _in_docker() -> bool:
    """Return True when running inside a Docker/Podman container (usually without FUSE).

    appimagetool is itself an AppImage, so it needs FUSE unless told to extract
    itself first (`APPIMAGE_EXTRACT_AND_RUN=1`).
    """
    # Docker creates /.dockerenv, Podman /run/.containerenv; older Docker versions only show up
    # in PID 1's cgroup path.
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    cg = Path("/proc/1/cgroup")
    if cg.is_file():
        try:
            return "docker" in cg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return False


def _human_size(num_bytes: int) -> str:
    """Format a byte count as a compact human-readable size (e.g. 94.4M)."""
    val = float(num_bytes)
    for unit in ("B", "K", "M", "G"):
        if val < 1024.0 or unit == "G":
            return f"{val:.1f}{unit}" if unit != "B" else f"{int(val)}B"
        val /= 1024.0
    return f"{num_bytes}B"


def _strip_ansi(text: str) -> str:
    """Remove ANSI CSI/OSC escape sequences and terminal clear-line codes."""
    return _ANSI_RE.sub("", text)


def _filter_appimagetool_debug_lines(raw_output: str) -> List[str]:
    """Collapse \r/ANSI progress frames and drop verbose curl TLS or mkdwarfs TUI noise."""
    cleaned: List[str] = []
    last_dwarfs_milestone = ""
    for raw_line in raw_output.replace("\r\n", "\n").split("\n"):
        # A carriage return redraws the same terminal line, so only the text after the last one
        # is what the user finally saw.
        seg = raw_line.rsplit("\r", 1)[-1]
        line = _strip_ansi(seg).strip()
        if not line:
            continue
        # curl's verbose connection and header lines (appimagetool fetching its runtime).
        if line.startswith(("* ", "> ", "< ", "libcurl's default CA", "Using CA bundle file")):
            continue
        # Filter noisy mkdwarfs full-screen TUI box frames while keeping milestone lines
        if (
            line.startswith(
                (
                    "---",
                    "original size:",
                    "scanned:",
                    "saved by deduplication:",
                    "filesystem:",
                    "compressed filesystem:",
                    "[scanning]",
                    "[compressing]",
                    "scanning:",
                    "writing:",
                    "waiting for block compression",
                )
            )
            or re.match(r"^\d+\s+dirs,", line)
            or re.match(r"^=+[= ]*=?\s*\d+%\s*[-\\|/]?$", line)
            or re.search(r"=+\s*=\d+(?:\.\d+)?\s*(?:B|KiB|MiB|GiB)/s$", line)
        ):
            continue
        # mkdwarfs log lines ('I 12:34:56.789 ...'): keep each distinct one once.
        if re.match(r"^[IWE]\s+\d{2}:\d{2}:\d{2}\.\d+\s+", line):
            if line != last_dwarfs_milestone:
                cleaned.append(line)
                last_dwarfs_milestone = line
            continue
        # Collapse consecutive duplicates (repeated progress frames).
        if not cleaned or cleaned[-1] != line:
            cleaned.append(line)
    return cleaned


_PERCENT_RE = re.compile(r"(\d{1,3})%")


def _format_fixed_progress_bar(raw_line: str, width: int = 70) -> str:
    """Render a uniform, fixed-width progress bar (default 70 chars) from a tool progress line.

    Extracts the integer percentage (0..100) from either mksquashfs or mkdwarfs
    output and formats `[===...   ] 100%` to exactly `width` characters so the
    bar never wraps or shifts regardless of terminal width.
    """
    m = _PERCENT_RE.search(raw_line)
    if not m:
        return raw_line[:width].ljust(width)
    pct = max(0, min(100, int(m.group(1))))
    suffix = f"] {pct:3d}%"
    inner_width = max(1, width - 1 - len(suffix))  # 1 for leading "["
    filled = int(round(inner_width * pct / 100.0))
    return "[" + ("=" * filled) + (" " * (inner_width - filled)) + suffix


def _run_appimagetool(
    cmd: Sequence[str],
    cwd: Path,
    env: Dict[str, str],
) -> Tuple[int, str]:
    """Run appimagetool, streaming live mksquashfs progress bars on TTY while capturing full output."""
    # No terminal (log redirected, CI) or no PTY support: run normally and capture everything.
    if pty is None or not sys.stdout.isatty():
        res = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        combined = "\n".join(s.strip() for s in (res.stdout, res.stderr) if s and s.strip())
        return res.returncode, combined

    # Allocate a pseudo-terminal (PTY) so mksquashfs and mkdwarfs detect an
    # interactive TTY and emit live progress updates instead of buffering silently.
    master_fd, slave_fd = pty.openpty()
    try:
        # Set a standard 80x24 PTY window size (pty.openpty() defaults to 0x0,
        # which causes mksquashfs to suppress its progress bar completely).
        winsize = struct.pack("HHHH", 24, 80, 0, 0)
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, winsize)
    except OSError:
        pass
    # chunks keeps the raw output for the log; pending holds a partial line until its \r or \n
    # arrives.
    chunks: List[bytes] = []
    saw_progress = False
    pending = ""
    try:
        proc = subprocess.Popen(
            list(cmd),
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
        )
        # Close the slave end in the parent so reading master_fd sees EOF/EIO on exit.
        os.close(slave_fd)
        slave_fd = -1

        while True:
            try:
                data = os.read(master_fd, 4096)
            except OSError as exc:
                # Linux PTYs raise EIO when the child closes the slave end.
                if exc.errno == errno.EIO:
                    break
                raise
            if not data:
                break
            chunks.append(data)
            text = pending + data.decode("utf-8", errors="replace")
            # Progress frames end with \r, normal lines with \n: split on both and redraw the
            # bar for every progress frame seen.
            parts = re.split(r"[\r\n]", text)
            pending = parts[-1]
            for seg in parts[:-1]:
                clean_seg = _strip_ansi(seg).strip()
                if _PROGRESS_RE.search(clean_seg):
                    bar = _format_fixed_progress_bar(clean_seg, width=70)
                    sys.stdout.write(f"\r{bar}")
                    sys.stdout.flush()
                    saw_progress = True
            # A progress frame may still be waiting for its \r; show it now so the bar moves
            # smoothly.
            clean_pending = _strip_ansi(pending).strip()
            if _PROGRESS_RE.search(clean_pending):
                bar = _format_fixed_progress_bar(clean_pending, width=70)
                sys.stdout.write(f"\r{bar}")
                sys.stdout.flush()
                saw_progress = True

        rc = proc.wait()
    finally:
        if slave_fd >= 0:
            os.close(slave_fd)
        os.close(master_fd)
        # End the progress bar line so the next log line starts on a fresh line.
        if saw_progress:
            sys.stdout.write("\n")
            sys.stdout.flush()

    raw_output = b"".join(chunks).decode("utf-8", errors="replace")
    return rc, raw_output


def resolve_output_target(
    output_override: Optional[str],
    default_out_dir: Path,
    start_dir: Path,
) -> Tuple[Path, Optional[Path]]:
    """Resolve output override into (out_dir, explicit_file_path)."""
    if not output_override or not output_override.strip():
        return default_out_dir, None
    raw = output_override.strip()
    # A trailing slash, or an existing directory, means 'put the AppImage in here under its
    # default name'; anything else is the full output file path. Relative paths are taken from
    # where pydeb2ai was started.
    is_dir_hint = raw.endswith("/") or (os.sep != "/" and raw.endswith(os.sep))
    p = Path(raw).expanduser()
    resolved = p if p.is_absolute() else (start_dir / p)
    if is_dir_hint or resolved.is_dir():
        return resolved, None
    return resolved.parent, resolved



def ensure_uruntime_tools(
    work_dir: Path, system_arch: str, cache_dir: Path
) -> Tuple[Path, Path]:
    """Return (builder_path, lite_header_path) for VHSgunzo/uruntime DwarFS packaging."""
    def _ensure_bin(filename: str, pinned_name: str) -> Path:
        """Find one uruntime release file: PATH, work_dir, then the pinned, checked release."""
        in_path = shutil.which(filename)
        if in_path:
            return Path(in_path)
        local_bin = work_dir / filename
        if local_bin.is_file() and os.access(local_bin, os.X_OK):
            return local_bin.resolve()
        # Pinned release, SHA256-checked on download and on every cached use (tools.py).
        return fetch_pinned_tool(pinned_name, cache_dir)

    # The full uruntime builds the image; the 'lite' runtime (no built-in tools) is the header
    # placed in front of the DwarFS image of the final AppImage.
    builder = _ensure_bin(f"uruntime-appimage-dwarfs-{system_arch}", uruntime_name("dwarfs", system_arch))
    lite_header = _ensure_bin(f"uruntime-appimage-dwarfs-lite-{system_arch}",
                              uruntime_name("dwarfs-lite", system_arch))
    return builder, lite_header


def safe_file_name(name: str) -> str:
    """`name` with only portable file-name characters (v1.1.11).

    appimagetool names the AppImage after the .desktop Name=, so MAME's became
    `MAME™_Arcade_Emulator-...AppImage`. Accented letters lose their accent (NFKD), `™`
    and other symbols go, spaces become `_`; ASCII letters, digits and `._+-` stay.
    """
    import unicodedata
    text = unicodedata.normalize("NFKD", re.sub("[\u2122\u00ae\u00a9\u2120]", "", name))
    text = re.sub(r"\s+", "_", text)
    text = "".join(c for c in text if c.isascii() and (c.isalnum() or c in "._+-"))
    text = re.sub(r"_{2,}", "_", text).strip("_")
    if not text or text.startswith("-"):
        text = "App" + text
    return text


def _desktop_name_value(appdir: Path) -> str:
    """The root .desktop file's Name= value, unchanged ("" without one)."""
    for desktop in sorted(appdir.glob("*.desktop")):
        if not desktop.is_file():
            continue
        try:
            for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Name=") and line.split("=", 1)[1].strip():
                    return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return ""


def _extract_desktop_app_name(appdir: Path) -> str:
    """Extract AppImage base name from root .desktop Name= (spaces -> '_')."""
    # appimagetool names its output after the desktop file's Name=; do the same so both backends
    # give the same file name.
    for desktop in sorted(appdir.glob("*.desktop")):
        if not desktop.is_file():
            continue
        try:
            for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Name="):
                    val = line.split("=", 1)[1].strip()
                    if val:
                        return safe_file_name(val)
        except OSError:
            continue
    base = appdir.name
    if base.endswith(".AppDir"):
        base = base[: -len(".AppDir")]
    return re.sub(r"\s+", "_", base or "App")


def build_uruntime_dwarfs_appimage(
    appdir: Path,
    work_dir: Path,
    out_dir: Path,
    version: str,
    system_arch: str,
    cache_dir: Path,
    updateinformation: str = "",
    output_file: Optional[Path] = None,
    bundle_libc: bool = False,
    host_glibc: str = "",
) -> List[Path]:
    """Package appdir into a DwarFS AppImage using VHSgunzo/uruntime."""
    builder, lite_header = ensure_uruntime_tools(work_dir, system_arch, cache_dir)
    env = os.environ.copy()
    version_expanded = _versioned_label(appdir, version, host_glibc, bundle_libc, env)

    app_name = _extract_desktop_app_name(appdir)
    default_name = f"{app_name}-{version_expanded}-{system_arch}.AppImage"
    tmp_artifact = work_dir / default_name

    log.info("Packaging DwarFS AppImage via uruntime (VERSION=%s)...", version_expanded)
    cmd = [
        str(builder),
        "--appimage-mkdwarfs",
        "-f",
        "--set-owner",
        "0",
        "--set-group",
        "0",
        "--no-history",
        "--no-create-timestamp",
        "--header",
        str(lite_header),
        "-i",
        str(appdir),
        "-o",
        str(tmp_artifact),
        "--compression",
        "zstd:level=19",
        "-S20",
        "-B9",
    ]
    # `--appimage-mkdwarfs` arguments: deterministic owner/group/timestamps for
    # reproducible images, the lightweight runtime header, and zstd level 19 with
    # 1 MiB blocks (-S20); -B9 lets segment matching look back over the previous
    # 9 blocks, so duplicated data across neighbouring files compresses away.
    rc, raw_output = _run_appimagetool(cmd, cwd=work_dir, env=env)
    if rc != 0:
        _raise_tool_failure("uruntime --appimage-mkdwarfs", rc, raw_output)
    _log_tool_output("uruntime", raw_output)

    os.chmod(tmp_artifact, 0o755)

    if updateinformation:
        upd_env = env.copy()
        # uruntime embeds update information (for AppImageUpdate) into the finished file named
        # by TARGET_APPIMAGE.
        upd_env["TARGET_APPIMAGE"] = str(tmp_artifact)
        res = subprocess.run(
            [str(builder), "--appimage-addupdinfo", updateinformation],
            cwd=str(work_dir),
            env=upd_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            log.warning(
                "uruntime --appimage-addupdinfo failed (exit code %d): %s",
                res.returncode,
                (res.stderr or res.stdout).strip(),
            )
        else:
            log.debug("Embedded updateinformation into uruntime DwarFS AppImage")

    target_dir = output_file.parent if output_file is not None else out_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = output_file if output_file is not None else (target_dir / default_name)
    shutil.move(str(tmp_artifact), str(dest))
    log.info("Output: %s (%s)", dest, _human_size(dest.stat().st_size))
    return [dest]


def _artifact_stamp(path: Path) -> Tuple[int, int]:
    """Return a (mtime_ns, size) fingerprint used to tell fresh artifacts from stale ones."""
    st = path.stat()
    return st.st_mtime_ns, st.st_size


def _artifact_snapshot(work_dir: Path) -> Dict[str, Tuple[int, int]]:
    """Fingerprint every `*.AppImage*` file currently in `work_dir`."""
    if not work_dir.is_dir():
        return {}
    return {p.name: _artifact_stamp(p) for p in work_dir.glob("*.AppImage*") if p.is_file()}


def build_type2_appimage(
    appdir: Path,
    work_dir: Path,
    out_dir: Path,
    version: str,
    system_arch: str,
    cache_dir: Path,
    updateinformation: str = "",
    output_file: Optional[Path] = None,
    bundle_libc: bool = False,
    host_glibc: str = "",
    runtime: str = "appimagetool",
) -> List[Path]:
    """Package appdir into a Type 2 AppImage (appimagetool SquashFS or uruntime DwarFS)."""
    if runtime == "uruntime":
        return build_uruntime_dwarfs_appimage(
            appdir=appdir,
            work_dir=work_dir,
            out_dir=out_dir,
            version=version,
            system_arch=system_arch,
            cache_dir=cache_dir,
            updateinformation=updateinformation,
            output_file=output_file,
            bundle_libc=bundle_libc,
            host_glibc=host_glibc,
        )
    tool = ensure_appimagetool(work_dir, system_arch, cache_dir)
    env = os.environ.copy()
    # appimagetool is itself an AppImage: without FUSE it must extract itself to run.
    if _in_docker() or not Path("/dev/fuse").exists():
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"

    version_expanded = _versioned_label(appdir, version, host_glibc, bundle_libc, env)

    # appimagetool reads VERSION from the environment to build the output file name.
    env["VERSION"] = version_expanded
    # OWD ("original working directory", normally set by the AppImage runtime) makes the
    # extracted appimagetool resolve paths and write its output in work_dir.
    env["OWD"] = str(work_dir)
    # appimagetool guesses the architecture from the ELF files it finds; an AppDir of only
    # scripts, jars and data (v1.1.22, pixelmed-webstart-apps) has none ("A valid
    # architecture with the ARCH environmental variable should be provided").
    env.setdefault("ARCH", system_arch)
    log.info("Packaging AppImage (VERSION=%s)...", version_expanded)

    # -u embeds update information for AppImageUpdate (and makes appimagetool write a .zsync).
    cmd = [str(tool), "--runtime-file", str(ensure_runtime_file(system_arch, cache_dir))]
    if updateinformation:
        cmd.extend(["-u", updateinformation])
    # -n (--no-appstream): skip AppStream metadata validation; -v: verbose (the output goes
    # to the DEBUG log).
    cmd.extend(["-n", "-v", str(appdir)])
    # appimagetool names its output after the .desktop Name=; a "/" in it (HelpMan's
    # "Manuals / Guides / Tutorials", v1.1.20) made that a path into missing dirs
    # ("Could not create destination file"). Such a name gets an explicit file name.
    raw_name = _desktop_name_value(appdir)
    if "/" in raw_name and not updateinformation:
        dest_name = f"{safe_file_name(raw_name.replace('/', ' '))}-{version_expanded}-{system_arch}.AppImage"
        cmd.append(str(work_dir / dest_name))

    # Snapshot pre-existing artifacts so leftovers from an earlier (possibly failed)
    # build in work_dir are never moved to the output as if this run produced them.
    before = _artifact_snapshot(work_dir)
    rc, raw_output = _run_appimagetool(cmd, cwd=work_dir, env=env)
    if rc != 0:
        _raise_tool_failure("appimagetool", rc, raw_output)
    _log_tool_output("appimagetool", raw_output)

    target_dir = output_file.parent if output_file is not None else out_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    moved: List[Path] = []
    for artifact in sorted(work_dir.glob("*.AppImage*")):
        if not artifact.is_file():
            continue
        if before.get(artifact.name) == _artifact_stamp(artifact):
            log.debug("Ignoring stale artifact not produced by this build: %s", artifact.name)
            continue
        # An explicit output file renames the AppImage; its .zsync sidecar (written when update
        # information is set) follows it.
        if output_file is not None:
            if artifact.name.endswith(".zsync"):
                dest = output_file.parent / f"{output_file.name}.zsync"
            else:
                dest = output_file
        else:
            # Portable characters only (v1.1.11); not with a .zsync, which names the file.
            stem, dot, ext = artifact.name.partition(".AppImage")
            has_zsync = any(p.name.endswith(".zsync") for p in work_dir.glob("*.AppImage*"))
            name = artifact.name if has_zsync else safe_file_name(stem) + dot + ext
            if name != artifact.name:
                log.info("AppImage file name without non-portable characters: %s (was %s)",
                         name, artifact.name)
            dest = target_dir / name
        shutil.move(str(artifact), str(dest))
        log.info("Output: %s (%s)", dest, _human_size(dest.stat().st_size))
        moved.append(dest)
    return moved
