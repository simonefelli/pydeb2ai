"""Post-build smoke test: start the new app for a few seconds and report what went wrong.

The idea comes from Anylinux-AppImages' `--test` (v1.0.55). After packaging, the build
starts the AppDir's `AppRun` (the same files the AppImage holds, without needing FUSE)
on a private Xvfb display and lets it run for `seconds` (10 by default). Then it stops
every process it started and reports:

  * an early quit: WARNING when the exit code is not 0 or a signal killed the app, INFO
    when it quit with 0 (a command-line tool does that, a GUI app normally keeps running);
  * loader errors in the app's output ("error while loading shared libraries", "symbol
    lookup error", "undefined symbol", "version `X' not found"): WARNING, even when the
    app kept running, because a helper or plugin process failed;
  * softer signs in the output (a module or Qt platform plugin that did not load, a Python
    traceback, a crash message): INFO;
  * a library that the AppImage leaves to the host and this machine lacks, named in a
    "cannot open shared object file" line (v1.0.62): WARNING. The plugin that needed it
    is gone on every host without it (Shotcut's and Kdenlive's MLT lose FFmpeg import
    and export, libmltavformat.so, on a host without libjack.so.0);
  * libraries the app's processes loaded from the host although the bundle has no copy and
    the exclude lists do not leave them to the host: WARNING. These are usually `dlopen()`
    gaps that the build's `DT_NEEDED` reports cannot see. They work on this machine and
    fail on hosts without the library. The study suggested `LD_DEBUG=libs`; reading
    `/proc/<pid>/maps` of the running processes gives the same answer (every file each
    process has mapped) without slowing the app or mixing loader output into its own.

Since v1.0.63 the test also asks the test display which windows the app opened (a small
X11 client in `x11.py`, standard library only):

  * a running app that never showed a window: WARNING (a GUI app that hangs before its
    window, or one that needs more than `--smoke-test-seconds` to start);
  * window and icon matching: docks and task bars match a window to its `.desktop` file
    by the window's `WM_CLASS` and the file's `StartupWMClass=` (or, without that key, by
    the file name). AppImage integrators (AppImageLauncher, appimaged) install the file
    under a new name, so without a matching `StartupWMClass=` the window shows a generic
    icon and is not grouped with its launcher. A window that matches no `StartupWMClass=`
    is a WARNING with the `startup_wm_class:` recipe line that fixes it; a window that
    matches only by file name is an INFO line with the same suggestion;
  * a screenshot of the display at the end, `<work_dir>/smoke-test-screenshot.png`, to
    see what the app showed (an error dialog, a half-drawn window).

The app runs with a throw-away `HOME` and XDG dirs, its own D-Bus session bus when
`dbus-run-session` exists, and no Wayland display, so it cannot touch the user's files or
hand its start-up to an instance already running on the desktop. The test never changes
the AppImage and never fails the build; it only logs. Without `Xvfb` (Debian package
`xvfb`) it is skipped with an INFO line.
"""
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from struct import error as struct_error
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from .hostcheck import HOST_ONLY_SONAMES
from .report import _GLIBC_SONAME_RE, read_elf_info, soname_package
from .x11 import WindowInfo, X11Connection, X11Error

log = logging.getLogger(__name__)

DEFAULT_SECONDS = 10
# How long nothing of the app must run after the launcher quit before the test calls it
# a quit (v1.1.0): covers a daemon caught between `setsid`'s fork and its exec.
QUIT_GRACE_SECONDS = 0.5

# Lines that mean a program could not start or died in the dynamic loader. A process that
# prints one of these is gone, even when the main window stays up.
_FATAL_RE = re.compile(
    r"error while loading shared libraries|symbol lookup error|undefined symbol|"
    r"version `[^']+' not found|cannot execute binary file|No such file or directory.*ld-linux",
    re.IGNORECASE,
)
# Lines worth a look that do not stop the app by themselves: a module or plugin that did not
# load, a Python exception, a crash of some process.
_SOFT_RE = re.compile(
    r"cannot open shared object file|Could not load the Qt platform plugin|"
    r"ModuleNotFoundError|ImportError|Traceback \(most recent call last\)|"
    r"Namespace \S+ not available|Segmentation fault|core dumped|Aborted|"
    r"Failed to load module|failed to load (?:module|plugin)",
    re.IGNORECASE,
)
# QML that failed to load (v1.1.10, KTouch: "qrc:/ktouch/qml/main.qml:38:5: QtObject is not
# a type"; the app showed only its "has encountered a runtime error" dialog).
_QML_ERROR_RE = re.compile(
    r"(?:qrc|file):/\S+?:\d+(?::\d+)?: (?:.* is not a type|module \"[^\"]+\"(?: version [0-9.]+)? is not installed|"
    r"Type \S+ unavailable)|QQmlApplicationEngine failed to load component"
)
# Window titles that say the app is showing an error (v1.1.10). An error dialog is a
# window too, so before v1.1.10 the test saw "a window" and was satisfied (Fritzing,
# Srain, KTouch, PrusaSlicer's locale dialog).
_ERROR_TITLE_RE = re.compile(
    r"\b(?:error|errors|failed|failure|fatal|crash(?:ed)?|could ?not|cannot|can't|unable|"
    r"missing|not found|problem)\b", re.IGNORECASE)
# Below this height the biggest window the app showed is a message box, not a main window.
SMALL_WINDOW_HEIGHT = 150

# Host files that are the host's job by design: graphics and video drivers, Vulkan layers
# and ICDs, glibc's charset converters.
_HOST_DRIVER_RE = re.compile(
    r"/(?:dri|gbm|vdpau|gconv|libva-drivers)/|"
    r"/lib(?:GLX|EGL|GLESv[12])_[^/]*\.so|/libvulkan_[^/]*\.so|/libVkLayer[^/]*\.so|"
    r"/libnvidia-[^/]*\.so|/libgallium[^/]*\.so|/libdrm_[^/]*\.so|/libxatracker\.so"
)
# Libraries that a host library loads with dlopen() (so no DT_NEEDED shows it): expected
# when that library itself came from the host. libX11 loads libXcursor for cursor themes.
_DLOPENED_BY = {"libXcursor.so.1": "libX11.so.6"}
# "<file>: <soname>: cannot open shared object file" (glibc's dlerror() text, which MLT,
# GLib and Qt print as it is); group 1 is the library that was not found.
_MISSING_SO_RE = re.compile(r"([A-Za-z0-9_.+-]+\.so(?:\.[0-9]+)*): cannot open shared object file")
# The host's plain library dirs (not their plugin subdirectories).
_LIB_DIR_RE = re.compile(r"^(?:/usr(?:/local)?)?/lib(?:64|32)?(?:/[a-z0-9_]+-linux-gnu[a-z0-9_]*)?$")
# A shared library's file name (`libz.so.1.3.1`, `radeonsi_dri.so`; not `ld.so.cache`).
_SO_NAME_RE = re.compile(r"\.so(?:\.[0-9][0-9.]*)?$")


@dataclass
class SmokeResult:
    """What one smoke-test run saw."""

    skipped: str = ""                 # reason the test did not run ("" when it ran)
    seconds: float = 0.0              # how long the app ran (or the test waited)
    timeout: int = DEFAULT_SECONDS
    still_running: bool = False       # some process of the app was alive at the end
    exit_code: Optional[int] = None   # main process exit code; negative = killed by signal
    fatal_lines: List[str] = field(default_factory=list)
    soft_lines: List[str] = field(default_factory=list)
    # soname left to the host but missing here -> first output line naming it (v1.0.62)
    missing_host_libs: Dict[str, str] = field(default_factory=dict)
    host_libs: Dict[str, str] = field(default_factory=dict)        # soname -> path, unexpected
    expected_host_libs: Dict[str, str] = field(default_factory=dict)  # soname -> path
    output_file: Optional[Path] = None
    as_root: bool = False
    # Window check (v1.0.63): every viewable top-level window seen while the app ran,
    # keyed by (WM_CLASS, title); when the first one appeared; why the display could not
    # be asked ("" when it could); the screenshot taken at the end.
    windows: Dict[Tuple[Tuple[str, str], str], WindowInfo] = field(default_factory=dict)
    first_window_after: Optional[float] = None
    window_check_error: str = ""
    window_checked: bool = False      # the display answered at least once
    screenshot: Optional[Path] = None
    # The root .desktop file's id (file name without .desktop) and StartupWMClass= value.
    desktop_id: str = ""
    startup_wm_class: str = ""
    terminal_app: bool = False        # root .desktop has Terminal=true (v1.1.6)
    # The exception line that ends the last Python traceback in the output, "" when none
    # (v1.1.8: Lollypop and Secrets printed one and quit with exit code 0).
    python_error: str = ""
    qml_errors: List[str] = field(default_factory=list)  # QML load errors in the output (v1.1.10)


def find_xvfb() -> Optional[str]:
    """Return the path of the `Xvfb` binary, or None when it is not installed."""
    return shutil.which("Xvfb")


def scan_output(text: str, limit: int = 10) -> Tuple[List[str], List[str]]:
    """Split the app's output into loader errors and softer problems (deduplicated, capped).

    Leading process ids and timestamps vary between lines that say the same thing, so lines
    are compared after stripping digits; the first one of each kind is kept as printed.
    """
    fatal: List[str] = []
    soft: List[str] = []
    seen: Set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        key = re.sub(r"[0-9]+", "#", line)
        if key in seen:
            continue
        if _FATAL_RE.search(line):
            seen.add(key)
            if len(fatal) < limit:
                fatal.append(line[:300])
        elif _SOFT_RE.search(line):
            seen.add(key)
            if len(soft) < limit:
                soft.append(line[:300])
    return fatal, soft


_PY_EXCEPTION_RE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*\.)*[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception|Exit|Interrupt)\b")


def last_python_error(text: str) -> str:
    """The `SomeError: message` line ending the last Python traceback in `text`, or ""."""
    lines = text.splitlines()
    start = max((i for i, line in enumerate(lines) if "Traceback (most recent call last)" in line),
                default=-1)
    if start < 0:
        return ""
    for line in lines[start + 1:]:
        stripped = line.strip()
        if not line[:1].isspace() and _PY_EXCEPTION_RE.match(stripped):
            return stripped[:300]
    return "Traceback (most recent call last)"


def missing_host_libraries(text: str, left_to_host: Callable[[str], bool]) -> Dict[str, str]:
    """Libraries the app's output says it could not open and that the host should provide.

    Returns soname -> the first line naming it, for sonames `left_to_host` accepts
    (the exclude lists leave them to the host, so the bundle never carries them). A
    library that is neither bundled nor left to the host (DeckLink's proprietary
    `libDeckLinkAPI.so`) is the soft INFO line's business.
    """
    found: Dict[str, str] = {}
    for raw in text.splitlines():
        for m in _MISSING_SO_RE.finditer(raw):
            name = m.group(1)
            if name not in found and left_to_host(name):
                found[name] = raw.strip()[:300]
    return found


def left_to_host_check(
    appdir: Path,
    excluded_libs: Set[str],
    excluded_debs: Set[str],
    package_names: Optional[Set[str]],
) -> Callable[[str], bool]:
    """Return a test for "the AppImage leaves this soname to the host".

    True for a soname the bundle has no file of and that `data/excludelist`, the host
    check's host-only set or a package in the exclude lists leaves to the host (the same
    rules `classify_host_libs` uses for expected host libraries).
    """
    bundled: Set[str] = set()
    scanned = False

    def check(soname: str) -> bool:
        """True when `soname` is not bundled and the exclude lists leave it to the host."""
        nonlocal scanned
        if not scanned:
            bundled.update(p.name for p in appdir.rglob("*.so*"))
            scanned = True
        if soname in bundled:
            return False
        pkg = soname_package(package_names or set(), soname)
        return soname in excluded_libs or soname in HOST_ONLY_SONAMES or bool(pkg and pkg in excluded_debs)

    return check


def _read_stat_session(pid: int) -> Optional[int]:
    """Return the session id of `pid` from `/proc/<pid>/stat`, or None if it is gone or a zombie."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text(errors="replace")
    except OSError:
        return None
    # The command name (field 2) is in parentheses and may contain spaces or ')', so the
    # fields are counted from the last ')': state, ppid, pgrp, session, ...
    rest = data[data.rfind(")") + 2:].split()
    # A zombie has finished; it lingers only until its parent (or init) reaps it.
    if rest[:1] == ["Z"]:
        return None
    try:
        return int(rest[3])
    except (IndexError, ValueError):
        return None


def _all_pids() -> List[int]:
    """Return the ids of every process visible in /proc."""
    return [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]


def session_pids(sid: int) -> List[int]:
    """Return the processes of session `sid` (everything the test started, by default)."""
    return [pid for pid in _all_pids() if _read_stat_session(pid) == sid]


def _exe_of(pid: int) -> str:
    """Return the resolved executable of `pid` ("" when unreadable or gone)."""
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def appdir_pids(appdir_prefix: str) -> List[int]:
    """Return processes whose executable is inside the AppDir, in any session.

    This finds the app's processes that left the test's session (daemons that called
    `setsid()`), so they can be stopped too.
    """
    return [pid for pid in _all_pids() if _exe_of(pid).startswith(appdir_prefix)]


def mapped_libraries(pid: int) -> Set[str]:
    """Return the paths of the shared libraries process `pid` has mapped."""
    out: Set[str] = set()
    try:
        text = Path(f"/proc/{pid}/maps").read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        # address perms offset dev inode path: the path is the sixth column and may
        # contain spaces, so split at most five times.
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        path = parts[5].strip()
        if not path.startswith("/") or path.endswith(" (deleted)"):
            continue
        if _SO_NAME_RE.search(os.path.basename(path)):
            out.add(path)
    return out


def classify_host_libs(
    paths: Iterable[str],
    appdir_prefix: str,
    excluded_libs: Set[str],
    excluded_debs: Set[str],
    package_names: Optional[Set[str]],
    bundle_libc: bool,
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Split libraries loaded from outside the AppDir into (unexpected, expected).

    Each file is named by its `DT_SONAME` (`/proc/<pid>/maps` shows the real file,
    `libX11.so.6.4.0`). Expected: drivers and charset modules, glibc's NSS modules, glibc
    itself unless the bundle carries its own, sonames in `data/excludelist` or the host
    check's host-only set, libraries of packages the exclude lists leave to the host, and
    everything those host libraries need or are known to `dlopen()` in turn (a host Mesa
    driver brings libLLVM, libsensors, ...; the host's libX11 opens libXcursor), and what
    host plugins and modules found in the host's module dirs need (v1.0.58). Host
    programs among `paths` (the host's python3 running a native recipe's script) count as
    expected, so their own libraries do too. What is left are host copies of libraries the bundle neither has
    nor leaves to the host on purpose: usually `dlopen()` gaps.
    """
    infos: Dict[str, Tuple[str, List[str], bool]] = {}  # path -> (soname, needed, program)
    for path in sorted(set(paths)):
        if path.startswith(appdir_prefix):
            continue
        info = read_elf_info(Path(path))
        name = (info.soname if info and info.soname else "") or os.path.basename(path)
        is_program = bool(info and info.has_interp and not info.soname)
        infos[path] = (name, list(info.needed) if info else [], is_program)

    expected: Dict[str, str] = {}
    pending: Dict[str, str] = {}
    for path, (name, _needed, is_program) in infos.items():
        pkg = soname_package(package_names or set(), name)
        if is_program or _HOST_DRIVER_RE.search(path) or name.startswith("libnss_"):
            expected.setdefault(name, path)
        elif _GLIBC_SONAME_RE.match(name):
            # A bundled glibc must never be mixed with the host's: that is a real problem.
            if bundle_libc:
                pending.setdefault(name, path)
            else:
                expected.setdefault(name, path)
        elif name in excluded_libs or name in HOST_ONLY_SONAMES or (pkg and pkg in excluded_debs):
            expected.setdefault(name, path)
        else:
            pending.setdefault(name, path)

    # Host plugins and modules (files in a subdirectory of a library dir, such as GTK's
    # input-method modules or GIO modules) are found by the bundled code the intended way.
    # They stay on the INFO line, but what they need comes from the host as a matter of
    # course: fcitx5's GTK 4 module brings libFcitx5GClient, ibus's brings libibus (v1.0.58).
    host_modules = {name for path, (name, _needed, _program) in infos.items()
                    if name in pending and not _LIB_DIR_RE.match(os.path.dirname(path))}

    # Libraries that expected host libraries or host modules need are expected too, repeated
    # until nothing changes. glibc stays a problem under bundle_libc whoever needs it.
    changed = True
    while changed and pending:
        changed = False
        needed_by_expected: Set[str] = set()
        for _path, (name, needed, _program) in infos.items():
            if name in expected or name in host_modules:
                needed_by_expected.update(needed)
        for name in list(pending):
            opener = _DLOPENED_BY.get(name, "")
            if name in host_modules:
                continue  # a module stays on its own INFO line, even if another needs it
            if ((name in needed_by_expected or opener in expected)
                    and not (bundle_libc and _GLIBC_SONAME_RE.match(name))):
                expected[name] = pending.pop(name)
                changed = True
    return pending, expected


def read_desktop_keys(appdir: Path) -> Tuple[str, str]:
    """Return (desktop id, StartupWMClass value) of the AppDir's root .desktop file.

    The desktop id is the file name without `.desktop` (what Wayland compositors and,
    without `StartupWMClass=`, X11 docks compare with the window). Only the
    `[Desktop Entry]` group counts; ("", "") when there is no root .desktop file.
    """
    desktops = sorted(p for p in appdir.glob("*.desktop") if p.is_file())
    if not desktops:
        return "", ""
    desktop = desktops[0]
    wm_class = ""
    in_entry = False
    for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
        elif in_entry and line.startswith("StartupWMClass="):
            wm_class = line.split("=", 1)[1].strip()
    return desktop.name[:-len(".desktop")], wm_class


def desktop_is_terminal_app(appdir: Path) -> bool:
    """True when the AppDir's root .desktop file says `Terminal=true` (a terminal program)."""
    desktops = sorted(p for p in appdir.glob("*.desktop") if p.is_file())
    if not desktops:
        return False
    in_entry = False
    for line in desktops[0].read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("["):
            in_entry = line == "[Desktop Entry]"
        elif in_entry and line.startswith("Terminal="):
            return line.split("=", 1)[1].strip().lower() == "true"
    return False


def window_match(windows: Iterable[WindowInfo], desktop_id: str, startup_wm_class: str) -> Tuple[str, str]:
    """Decide how docks will match the app's windows to its .desktop file.

    Returns (status, suggested class):
      * "wmclass": a window's WM_CLASS (instance or class) equals StartupWMClass=;
      * "name": no StartupWMClass=, but a window's WM_CLASS equals the desktop id (this
        breaks once an integrator renames the file);
      * "none": nothing matches;
      * "nowindow": no window had a WM_CLASS to compare.
    Comparisons ignore case, as KDE's task manager and GNOME's lowercase fallback do. The
    suggestion is the class of the biggest window (a splash screen is smaller than the
    main window), "" when there is none.
    """
    classed = [w for w in windows if w.wm_class[0] or w.wm_class[1]]
    if not classed:
        return "nowindow", ""
    main = max(classed, key=lambda w: w.width * w.height)
    suggestion = main.wm_class[1] or main.wm_class[0]
    names = {n.lower() for w in classed for n in w.wm_class if n}
    if startup_wm_class:
        return ("wmclass" if startup_wm_class.lower() in names else "none"), suggestion
    if desktop_id and desktop_id.lower() in names:
        return "name", suggestion
    return "none", suggestion


def _start_xvfb(xvfb: str) -> Tuple[subprocess.Popen, str]:
    """Start Xvfb on a free display number and return (process, ":N").

    `-displayfd` makes Xvfb pick the number itself and write it to a pipe once the
    server is ready, so there is no race with other X servers or a fixed sleep.
    """
    rfd, wfd = os.pipe()
    proc = subprocess.Popen(
        [xvfb, "-displayfd", str(wfd), "-nolisten", "tcp", "-screen", "0", "1280x800x24"],
        pass_fds=(wfd,),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    os.close(wfd)
    number = b""
    deadline = time.monotonic() + 15
    try:
        os.set_blocking(rfd, False)
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                chunk = os.read(rfd, 32)
            except BlockingIOError:
                chunk = None
            if chunk:
                number += chunk
                if b"\n" in number:
                    break
            elif chunk == b"":
                break
            time.sleep(0.05)
    finally:
        os.close(rfd)
    number = number.strip()
    if not number.isdigit():
        _stop(proc)
        raise RuntimeError("Xvfb did not start")
    return proc, f":{number.decode()}"


def _stop(proc: subprocess.Popen) -> None:
    """Terminate a helper process (Xvfb), killing it if it does not stop in time."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def _signal_all(pids: Iterable[int], sig: int) -> None:
    """Send `sig` to each process, ignoring the ones that are already gone."""
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def _stop_app(main: subprocess.Popen, sid: int, appdir_prefix: str) -> None:
    """Stop every process of the test: its session, plus AppDir programs that left it."""
    targets = set(session_pids(sid)) | set(appdir_pids(appdir_prefix))
    _signal_all(targets, signal.SIGTERM)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        main.poll()
        alive = set(session_pids(sid)) | set(appdir_pids(appdir_prefix))
        if not alive:
            break
        time.sleep(0.1)
    _signal_all(set(session_pids(sid)) | set(appdir_pids(appdir_prefix)), signal.SIGKILL)
    try:
        main.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def smoke_env(base: Dict[str, str], appdir: Path, display: str, home: Path,
              appimage: Optional[Path], as_root: bool) -> Dict[str, str]:
    """Build the environment the app runs with: private display, HOME and XDG dirs."""
    env = dict(base)
    # The user's desktop session must stay out of it: no Wayland, no session bus, no
    # running instance to hand over to, no settings written to the real home.
    for name in ("WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE",
                 "SESSION_MANAGER", "XAUTHORITY", "PYDEB2AI_KEEP_ENV"):
        env.pop(name, None)
    # Values an earlier AppRun saved would make the app's own AppRun think it runs
    # inside another AppImage.
    for name in [n for n in env if n.startswith("PYDEB2AI_HOST_")]:
        env.pop(name)
    env.update({
        "DISPLAY": display,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        "XDG_RUNTIME_DIR": str(home / "runtime"),
        # What the AppImage runtime sets; AppRun and some apps read them.
        "APPDIR": str(appdir),
        "ARGV0": appimage.name if appimage else "AppRun",
    })
    if appimage:
        env["APPIMAGE"] = str(appimage)
    # A root_launcher: app runs as this user instead of asking pkexec for a password
    # (v1.1.3); GParted then shows its "root privileges are required" window.
    env["PYDEB2AI_ROOT_LAUNCHER_AS_USER"] = "1"
    if as_root:
        # Chromium-based views (QtWebEngine) refuse to start as root with their sandbox.
        flags = env.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        if "--no-sandbox" not in flags:
            env["QTWEBENGINE_CHROMIUM_FLAGS"] = (flags + " --no-sandbox").strip()
    return env


def run_smoke_test(
    appdir: Path,
    work_dir: Path,
    seconds: int = DEFAULT_SECONDS,
    appimage: Optional[Path] = None,
    classify: Optional[Callable[[Set[str], str], Tuple[Dict[str, str], Dict[str, str]]]] = None,
    xvfb: Optional[str] = None,
    left_to_host: Optional[Callable[[str], bool]] = None,
) -> SmokeResult:
    """Start `appdir/AppRun` under Xvfb for `seconds` and collect what went wrong.

    `classify(paths, appdir_prefix)` splits host libraries into unexpected and expected
    ones (see `classify_host_libs`); without it every host library counts as expected.
    `left_to_host(soname)` says whether the AppImage leaves a library to the host; with
    it, such libraries that the app could not open are reported (`missing_host_libs`).
    The app's output goes to `<work_dir>/smoke-test-<app>.log` (v1.1.14; named after
    the AppDir, `<app>.AppDir`).
    """
    result = SmokeResult(timeout=seconds, as_root=(os.geteuid() == 0))
    apprun = appdir / "AppRun"
    if not os.access(apprun, os.X_OK):
        result.skipped = "the AppDir has no executable AppRun"
        return result
    xvfb = xvfb or find_xvfb()
    if not xvfb:
        result.skipped = "Xvfb is not installed (Debian package xvfb)"
        return result

    appdir = appdir.resolve()
    appdir_prefix = str(appdir) + "/"
    app_name = appdir.name[:-len(".AppDir")] if appdir.name.endswith(".AppDir") else appdir.name
    output_file = work_dir / f"smoke-test-{app_name or 'app'}.log"
    result.output_file = output_file
    home = Path(tempfile.mkdtemp(prefix="pydeb2ai-smoke-"))
    for sub in (".config", ".local/share", ".cache", ".local/state", "runtime"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    (home / "runtime").chmod(0o700)

    try:
        xproc, display = _start_xvfb(xvfb)
    except (OSError, RuntimeError) as exc:
        shutil.rmtree(home, ignore_errors=True)
        result.skipped = f"Xvfb could not start ({exc})"
        return result

    env = smoke_env(dict(os.environ), appdir, display, home, appimage, result.as_root)
    cmd = [str(apprun)]
    # A private session bus: the app neither finds a running copy of itself on the
    # desktop's bus nor leaves D-Bus services running after the test.
    dbus_run = shutil.which("dbus-run-session")
    if dbus_run:
        cmd = [dbus_run, "--"] + cmd
    log.info("Smoke test: starting %s on a private Xvfb display for %d s%s",
             apprun, seconds, "" if dbus_run else " (no dbus-run-session: no session bus)")
    log.debug("Smoke test command: %s (DISPLAY=%s HOME=%s)", " ".join(cmd), display, home)

    result.desktop_id, result.startup_wm_class = read_desktop_keys(appdir)
    result.terminal_app = desktop_is_terminal_app(appdir)
    xconn: Optional[X11Connection] = None

    def look_at_windows() -> List[WindowInfo]:
        """Ask the display for the app's windows; remember them (v1.0.63)."""
        nonlocal xconn
        if result.window_check_error:
            return []
        try:
            if xconn is None:
                xconn = X11Connection(display)
            found = xconn.top_windows()
            result.window_checked = True
        except (X11Error, OSError, struct_error) as exc:
            result.window_check_error = str(exc) or exc.__class__.__name__
            return []
        for win in found:
            result.windows[(win.wm_class, win.title)] = win
        if found and result.first_window_after is None:
            result.first_window_after = time.monotonic() - start
        return found

    host_paths: Set[str] = set()
    quit_seen: Optional[float] = None
    start = time.monotonic()
    try:
        with open(output_file, "wb") as out:
            main = subprocess.Popen(
                cmd, env=env, cwd=str(home), stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
            )
            sid = main.pid
            try:
                while True:
                    # The app's processes are found by session (everything the test
                    # started) and by executable (programs that left the session).
                    pids = set(session_pids(sid)) | set(appdir_pids(appdir_prefix))
                    app_alive = False
                    for pid in pids:
                        # An app process runs a program from the AppDir or, like a
                        # script under the host's python3 in a native recipe, has
                        # libraries from the AppDir mapped. Host helpers (dbus-daemon,
                        # at-spi) have neither and are left out.
                        mapped = mapped_libraries(pid)
                        if (_exe_of(pid).startswith(appdir_prefix)
                                or any(p.startswith(appdir_prefix) for p in mapped)):
                            app_alive = True
                            host_paths |= {p for p in mapped if not p.startswith(appdir_prefix)}
                            # A host program (python3) is the host's job, and so are its needs.
                            exe = _exe_of(pid)
                            if exe and not exe.startswith(appdir_prefix):
                                host_paths.add(exe)
                    visible = look_at_windows()
                    elapsed = time.monotonic() - start
                    if main.poll() is not None and not app_alive:
                        # v1.1.0: a launcher that starts a daemon (`setsid prog &`) and
                        # exits can be seen between the daemon's fork and its exec, when
                        # the new process still runs the host's `setsid` in its own
                        # session. Look again for a short while before calling it a quit.
                        if quit_seen is None:
                            quit_seen = time.monotonic()
                        if time.monotonic() - quit_seen >= QUIT_GRACE_SECONDS:
                            break
                    else:
                        quit_seen = None
                    if elapsed >= seconds:
                        result.still_running = app_alive or main.poll() is None
                        # What the display shows now, while the app still runs.
                        if visible and xconn is not None:
                            shot = work_dir / "smoke-test-screenshot.png"
                            try:
                                xconn.screenshot_png(shot)
                                result.screenshot = shot
                            except (X11Error, OSError) as exc:
                                log.debug("Smoke test: no screenshot: %s", exc)
                        break
                    time.sleep(0.5)
                # An early quit is timed from when it was first seen, not after the grace.
                result.seconds = (quit_seen if quit_seen is not None else time.monotonic()) - start
                if main.poll() is not None:
                    result.exit_code = main.returncode
                    # dbus-run-session reports a signal death of the app as 128 + signal.
                    if dbus_run and 128 < result.exit_code <= 128 + 64:
                        result.exit_code = -(result.exit_code - 128)
            finally:
                if xconn is not None:
                    xconn.close()
                _stop_app(main, sid, appdir_prefix)
    finally:
        _stop(xproc)
        shutil.rmtree(home, ignore_errors=True)

    try:
        text = output_file.read_text(errors="replace")
    except OSError:
        text = ""
    result.fatal_lines, result.soft_lines = scan_output(text)
    result.python_error = last_python_error(text)
    result.qml_errors = list(dict.fromkeys(
        line.strip() for line in text.splitlines() if _QML_ERROR_RE.search(line)))[:5]
    if left_to_host is not None:
        result.missing_host_libs = missing_host_libraries(text, left_to_host)
    if classify is not None:
        result.host_libs, result.expected_host_libs = classify(host_paths, appdir_prefix)
    tail = text.splitlines()[-40:]
    if tail:
        log.debug("Smoke test output (last %d lines of %s):\n%s", len(tail), output_file, "\n".join(tail))
    return result


def error_dialog_warnings(result: SmokeResult) -> List[str]:
    """Windows whose title reads like an error, as reasons for a WARNING (v1.1.10).

    "PrusaSlicer - Switching language failed" was the app's only window. Terminal
    programs show no window of their own and are skipped.
    """
    if not result.windows or result.terminal_app:
        return []
    return [f"a window is titled \"{win.title}\""
            for win in sorted(result.windows.values(), key=lambda w: w.title)
            if win.title and _ERROR_TITLE_RE.search(win.title)]


def small_window_note(result: SmokeResult) -> str:
    """A note when the biggest window is message-box sized, or "" (v1.1.10).

    KTouch showed only a 500x87 "has encountered a runtime error" box. A first-start
    question is that size too (LMMS's 500x101 "Working directory"), so this is an INFO
    line, not a WARNING.
    """
    if not result.windows or result.terminal_app or not result.still_running:
        return ""
    biggest = max(result.windows.values(), key=lambda w: w.width * w.height)
    if biggest.height >= SMALL_WINDOW_HEIGHT:
        return ""
    return (f"the biggest window the app showed is only {biggest.width}x{biggest.height}, the "
            f"size of a message box (a first-start question, or an error)")


def quit_early_warning(result: SmokeResult) -> str:
    """Why an exit-code-0 quit of a GUI app is a problem, or "" when it is not (v1.1.8).

    A GUI app (no `Terminal=true`) that quit by itself is suspect when it printed a Python
    traceback, or when the window check ran and saw no window at all.
    """
    if result.still_running or result.exit_code != 0 or result.terminal_app:
        return ""
    if result.python_error:
        return f"after a Python error ({result.python_error})"
    if result.window_checked and not result.windows and result.desktop_id:
        return "without showing a window"
    return ""


def log_smoke_result(result: SmokeResult) -> None:
    """Log the smoke test: INFO when all went well, WARNING for each kind of problem."""
    if result.skipped:
        log.info("Smoke test skipped: %s", result.skipped)
        return
    where = f" (app output: {result.output_file})" if result.output_file else ""
    if result.still_running:
        log.info("Smoke test: the app was still running after %d s%s", result.timeout, where)
    elif result.exit_code is not None and result.exit_code < 0:
        log.warning("Smoke test: the app was killed by signal %d after %.1f s%s",
                    -result.exit_code, result.seconds, where)
    elif result.exit_code:
        log.warning("Smoke test: the app quit after %.1f s with exit code %d%s",
                    result.seconds, result.exit_code, where)
    elif quit_early_warning(result):
        # v1.1.8: Lollypop and Secrets died of a Python exception, exit code 0, in under
        # 2 s, and this was only an INFO line.
        log.warning("Smoke test: the app quit by itself (exit code 0) after %.1f s %s; its "
                    ".desktop file does not say Terminal=true, so this is a GUI app that "
                    "stopped%s", result.seconds, quit_early_warning(result), where)
    else:
        log.info("Smoke test: the app quit by itself (exit code 0) after %.1f s; fine for a "
                 "command-line tool, a GUI app normally keeps running%s", result.seconds, where)
    if not result.still_running and result.exit_code and result.as_root:
        log.info("Smoke test ran as root: some apps (VLC, HexChat) refuse to start as root, "
                 "so this quit may not be a bundle problem")
    log_window_check(result)
    for reason in error_dialog_warnings(result):
        log.warning("Smoke test: the app may be showing an error dialog instead of its window: "
                    "%s; look at the screenshot", reason)
    note = small_window_note(result)
    if note:
        log.info("Smoke test: %s; look at the screenshot", note)
    for line in result.qml_errors:
        log.warning("Smoke test: QML error in the app's output (a QML module is probably not "
                    "bundled or not found): %s", line)
    for line in result.fatal_lines:
        log.warning("Smoke test: loader error in the app's output: %s", line)
    for line in result.soft_lines:
        log.info("Smoke test: the app printed: %s", line)
    for name, line in sorted(result.missing_host_libs.items()):
        log.warning("Smoke test: %s is left to the host (exclude lists) but this machine lacks it, "
                    "so what needs it did not load; hosts without it lose that part too: %s",
                    name, line)
    # Files in the host's plain library dirs are libraries the bundle lacks; files in
    # subdirectories are plugins and modules the bundled code found in the host's module
    # dirs (GIO modules, gvfs), which is how they are meant to be found.
    libs = {n: p for n, p in result.host_libs.items() if _LIB_DIR_RE.match(os.path.dirname(p))}
    plugins = {n: p for n, p in result.host_libs.items() if n not in libs}
    if plugins:
        items = [f"{name} ({path})" for name, path in sorted(plugins.items())]
        log.info("Smoke test: host plugins/modules loaded into the app: %s", ", ".join(items))
    if libs:
        items = [f"{name} ({path})" for name, path in sorted(libs.items())]
        log.warning("Smoke test: loaded from the host but neither bundled nor left to the host by "
                    "the exclude lists (probably dlopen(); hosts without them lose the feature or "
                    "fail): %s", ", ".join(items))
    if result.expected_host_libs:
        log.debug("Smoke test: host libraries loaded as expected: %s",
                  ", ".join(sorted(result.expected_host_libs)))


def log_window_check(result: SmokeResult) -> None:
    """Log what the window check saw: windows, the .desktop match, the screenshot (v1.0.63)."""
    if result.window_check_error:
        log.info("Smoke test: could not ask the test display for windows (%s)", result.window_check_error)
        return
    if not result.window_checked:
        return
    wins = sorted(result.windows.values(), key=lambda w: -w.width * w.height)
    if not wins:
        if result.still_running and result.terminal_app:
            # A terminal program (Neovim) runs in the terminal its launcher opens, so it shows
            # no window of its own on the test display (v1.1.6: this was a WARNING).
            log.info("Smoke test: a terminal program (Terminal=true) kept running for %d s; it shows "
                     "no window of its own", result.timeout)
        elif result.still_running:
            log.warning("Smoke test: the app kept running for %d s but showed no window (it may "
                        "hang before its window, or need longer: --smoke-test-seconds)", result.timeout)
        return
    described = ", ".join(
        f"\"{w.title or '(no title)'}\" {w.width}x{w.height} WM_CLASS={w.wm_class[0] or '-'}/{w.wm_class[1] or '-'}"
        f"{'' if w.has_icon else ' (no window icon)'}" for w in wins[:5])
    log.info("Smoke test: window(s) shown after %.1f s: %s", result.first_window_after or 0.0, described)
    status, suggestion = window_match(wins, result.desktop_id, result.startup_wm_class)
    desktop = f"{result.desktop_id}.desktop" if result.desktop_id else "the .desktop file"
    if status == "wmclass":
        log.info("Smoke test: the window matches %s (StartupWMClass=%s), so docks show its icon "
                 "and group it with its launcher", desktop, result.startup_wm_class)
    elif status == "name":
        log.info("Smoke test: the window matches %s only by file name; AppImage integrators rename "
                 "the file, so add `startup_wm_class: %s` to the recipe to keep the icon and "
                 "grouping after integration", desktop, suggestion)
    elif status == "none":
        icon_note = ("the window's own icon" if any(w.has_icon for w in wins)
                     else "a generic icon (the window sets none)")
        have = f"StartupWMClass={result.startup_wm_class}" if result.startup_wm_class else "no StartupWMClass="
        log.warning("Smoke test: no window matches %s (%s, window WM_CLASS %s), so docks show %s "
                    "and do not group it with its launcher; add `startup_wm_class: %s` to the recipe",
                    desktop, have, ", ".join(sorted({"/".join(w.wm_class) for w in wins})), icon_note,
                    suggestion)
    if result.screenshot:
        log.info("Smoke test: screenshot of the test display: %s", result.screenshot)
