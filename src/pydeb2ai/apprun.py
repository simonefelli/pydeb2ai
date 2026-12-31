"""POSIX /bin/sh AppRun generators for pydeb2ai.

Generates shell-validated, zero-Python-dependency AppRun scripts covering three modes:
  1. bundle_libc: true  -> loader-aware `ld-linux --library-path` AppRun
  2. union: true        -> legacy `libunionpreload.so` AppRun (with GI_TYPELIB_PATH + PYTHONPATH)
  3. native script       -> direct `LD_LIBRARY_PATH` POSIX /bin/sh AppRun, for every
                           other recipe (since v1.1.6; up to v1.1.5 a recipe with no
                           `env:`, relocation, private library dirs or typelibs got the
                           upstream `AppRun-<arch>` binary, which always changed into usr/)

The AppRun changes the working directory to `<AppDir>/usr` only when relocated files
need it (`binpatch:`, `binpatch_files:`, `chdir_usr:`); see `_sh_chdir_usr` for how
file arguments keep pointing at the caller's files then.

Every generated AppRun reads the program to start from the root `.desktop` file's
`Exec=` line at launch time, so a recipe's `script:` can still change it.

It also owns the single source of truth for the bundled-library search path
(`BUNDLED_LIB_DIRS`) and the `ld-linux --library-path` shim template reused by
`appdir.py` for `python3`, `QtWebEngineProcess`, glycin `bwrap`, `gst-plugin-scanner`,
`wrap_bins:` and the auto-wrapped helpers.

The shell text below is what ends up in the AppImage, so its comments are written for
someone reading AppRun inside a mounted AppImage; Python comments explain the choices.

All generated shell scripts are tested against `/bin/sh -n` in `tests/test_apprun.py`.
"""

import logging
import os
from pathlib import Path
import re
import shutil
from typing import Dict, List, Optional, Sequence, Set, Tuple


log = logging.getLogger("pydeb2ai.apprun")

# AppDir-relative library directories passed to the bundled `ld-linux --library-path`
# under `bundle_libc: true`, in priority order. Every loader-aware script (AppRun and
# all helper shims) and the build-time `gdk-pixbuf-query-loaders` call derive their
# search path from this one tuple so they can never drift apart.
BUNDLED_LIB_DIRS = (
    "lib",
    "lib64",
    "usr/lib",
    "usr/lib/x86_64-linux-gnu",
    "usr/lib/aarch64-linux-gnu",
    "usr/lib/i386-linux-gnu",
    "lib/x86_64-linux-gnu",
    "lib/aarch64-linux-gnu",
    "lib/i386-linux-gnu",
)

# Standard multiarch library bases scanned one level deep for package-private .so dirs.
_LIB_SEARCH_BASES = (
    "usr/lib",
    "usr/lib/x86_64-linux-gnu",
    "usr/lib/aarch64-linux-gnu",
    "usr/lib/i386-linux-gnu",
    "lib",
    "lib/x86_64-linux-gnu",
    "lib/aarch64-linux-gnu",
    "lib/i386-linux-gnu",
)

# Subdirectories under _LIB_SEARCH_BASES that contain loadable plugins, data, or
# toolchain assets rather than general runtime shared libraries. Adding these to
# LD_LIBRARY_PATH would either do nothing or cause plugin/symbol shadowing.
_NON_PRIVATE_LIB_DIRS = {
    "alsa-lib",
    "audit",
    "bfd-plugins",
    "cmake",
    "cups",
    "dconf",
    "dri",
    "enchant-2",
    "engines-3",
    "gcc",
    "gconv",
    "gdk-pixbuf-2.0",
    "gio",
    "girepository-1.0",
    "glycin-loaders",
    "gstreamer-1.0",
    "gtk-2.0",
    "gtk-3.0",
    "gtk-4.0",
    "gvfs",
    "ldscripts",
    "libheif",
    "mime",
    "ossl-modules",
    "perl",
    "perl5",
    "pipewire-0.3",
    "pkcs11",
    "pkgconfig",
    "python3",
    "qt4",
    "qt5",
    "qt6",
    "sane",
    "sasl2",
    "security",
    "spa-0.2",
    "systemd",
    "tc",
    "udev",
    "vdpau",
    "xtables",
}

# Matches versioned/unversioned ELF shared library names like `libfoo.so` or `libfoo.so.1.2`.
_PRIVATE_SO_RE = re.compile(r"^lib.+\.so(?:\.\d+)*$")


def detect_private_lib_dirs(appdir: Path) -> List[str]:
    """Detect package-private shared-library subdirectories inside AppDir.

    Returns sorted AppDir-relative POSIX paths (e.g. `usr/lib/x86_64-linux-gnu/pulseaudio`,
    `usr/lib/x86_64-linux-gnu/font-manager`) for immediate subdirectories of standard
    library bases that directly contain `lib*.so*` files, excluding known plugin dirs,
    and (v1.1.5) their versioned subdirectories that do (`usr/lib/<triplet>/octave/9.4.0`).
    """
    found: List[str] = []
    seen = set()
    for base_rel in _LIB_SEARCH_BASES:
        base_dir = appdir / base_rel
        if not base_dir.is_dir():
            continue
        for child in sorted(base_dir.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or child.is_symlink():
                continue
            name = child.name
            rel = f"{base_rel}/{name}"
            if (
                rel in _LIB_SEARCH_BASES
                or name in _NON_PRIVATE_LIB_DIRS
                or name.startswith("python3.")
                or "-linux-gnu" in name
            ):
                continue
            # A directory counts only when it directly holds a lib*.so* file; data-only dirs
            # named after the package are skipped.
            if _holds_private_so(child) and rel not in seen:
                seen.add(rel)
                found.append(rel)
            # A versioned subdir (v1.1.5): GNU Octave keeps liboctinterp and liboctgui in
            # usr/lib/<triplet>/octave/9.4.0 and finds them by its RUNPATH, which names /usr.
            try:
                subdirs = sorted(c for c in child.iterdir()
                                 if c.is_dir() and not c.is_symlink() and c.name[:1].isdigit())
            except OSError:
                continue
            for sub in subdirs:
                sub_rel = f"{rel}/{sub.name}"
                if _holds_private_so(sub) and sub_rel not in seen:
                    seen.add(sub_rel)
                    found.append(sub_rel)
    for rel in absolute_runpath_dirs(appdir):
        if rel not in seen:
            seen.add(rel)
            found.append(rel)
    return found


# Where the programs whose RUNPATH names their private library dir live.
_RUNPATH_PROGRAM_DIRS = ("usr/bin", "usr/sbin", "usr/games", "usr/libexec", "bin", "sbin")


def absolute_runpath_dirs(appdir: Path) -> List[str]:
    """Bundled dirs that a bundled program's RUNPATH/RPATH names by an absolute /usr path (v1.1.25).

    MusE's usr/bin/muse has `RUNPATH=/usr/lib/muse/modules:$ORIGIN`, and libmuse_core.so
    lives only there; the dir is two levels down, so the scan above missed it, and the
    bundled loader (which ignores a RUNPATH that names the host's /usr) stopped with
    "libmuse_core.so: cannot open shared object file". Each such dir the AppDir has and
    that holds a lib*.so* file is added to the library path. Returns AppDir-relative paths.
    """
    from .report import read_elf_info
    found: List[str] = []
    for sub in _RUNPATH_PROGRAM_DIRS:
        base = appdir / sub
        if not base.is_dir():
            continue
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.is_symlink() or not p.is_file():
                continue
            info = read_elf_info(p)
            if info is None:
                continue
            for entry in info.runpath:
                if not entry.startswith("/usr/") or "$" in entry:
                    continue
                rel = entry.strip("/").rstrip("/")
                d = appdir / rel
                if (rel not in found and d.is_dir() and not d.is_symlink() and _holds_private_so(d)
                        and not rel.endswith("-linux-gnu") and rel not in _LIB_SEARCH_BASES):
                    found.append(rel)
    return found


def _holds_private_so(directory: Path) -> bool:
    """True when `directory` directly holds a `lib*.so*` file or link."""
    try:
        for entry in directory.iterdir():
            if _PRIVATE_SO_RE.match(entry.name) and (entry.is_file() or entry.is_symlink()):
                return True
    except OSError:
        return False
    return False


def _format_extra_lib_suffix(extra_lib_dirs: Optional[Sequence[str]], var_ref: str = "$HERE") -> str:
    """Format detected private library directories as `:$HERE/...` shell path suffixes."""
    if not extra_lib_dirs:
        return ""
    return "".join(f":{var_ref}/{d.lstrip('/')}" for d in extra_lib_dirs)


def bundled_lib_path(var_ref: str = "$HERE", extra_lib_dirs: Optional[Sequence[str]] = None) -> str:
    """Return the colon-separated `--library-path` value for the bundled loader.

    `var_ref` is the shell expression for the AppDir root (`$HERE` in scripts). Pass
    an empty string to get AppDir-relative paths (used at build time with cwd=AppDir).
    """
    # BUNDLED_LIB_DIRS first, then the app's private dirs, so a private copy never shadows a
    # standard library.
    prefix = f"{var_ref}/" if var_ref else ""
    base = ":".join(f"{prefix}{d}" for d in BUNDLED_LIB_DIRS)
    if not extra_lib_dirs:
        return base
    return base + "".join(f":{prefix}{d.lstrip('/')}" for d in extra_lib_dirs)


# Directory, relative to the AppDir, that holds the copy of the bundled loader made by
# `loader_in_bin: true` (see `appdir.install_loader_in_bin`).
LOADER_BIN_DIR = "usr/bin"

# Shell snippet locating the bundled dynamic linker. A copy in usr/bin
# (`loader_in_bin: true`) wins: a program started as `ld-linux prog` sees the loader as
# its own executable (/proc/self/exe), so with the copy there it finds `<exe dir>/../share`
# and the other paths it builds from its executable's location. Otherwise `-maxdepth 4`
# covers `lib64/ld-linux-x86-64.so.2` and `usr/lib/<triplet>/ld-linux-*.so.*` without
# walking the whole (possibly very large) AppDir on every launch. The name must end
# in `.so.<digit>`: Audacity's recipe adds `ld-linux-x86-64.so.2-h`, a symlink to
# AppRun, and the old `ld-linux*.so.*` pattern could pick that as the loader.
# Since v1.1.0 the search takes a real file before a symlink: `find` lists entries in
# directory order, which differs between file systems, so a symlink to the loader
# (`lib64/`, or one in usr/bin) could win on one machine and not on another.
_SH_FIND_LOADER = (
    'LOADER=""\n'
    f'for _LDSO in "$HERE"/{LOADER_BIN_DIR}/ld-linux*.so.[0-9]; do\n'
    '  if [ -f "$_LDSO" ] && [ ! -L "$_LDSO" ]; then LOADER="$_LDSO"; break; fi\n'
    'done\n'
    'if [ -z "$LOADER" ]; then\n'
    '  LOADER="$(find "$HERE" -maxdepth 4 -type f -name \'ld-linux*.so.[0-9]\' 2>/dev/null | head -n 1)"\n'
    'fi\n'
    'if [ -z "$LOADER" ]; then\n'
    '  LOADER="$(find "$HERE" -maxdepth 4 -name \'ld-linux*.so.[0-9]\' 2>/dev/null | head -n 1)"\n'
    'fi\n'
)


# GNUstep apps (v1.1.25): NSBundle finds the main bundle (Info-gnustep.plist, its
# principal class, its images) from the folder of the program it runs as, which under
# bundle_libc is the loader's folder, not Gomoku.app/ (no window; SimpleAgenda: "Bad
# application class '(null)'"), and GNUstep names the app and its windows after that
# program (`ld-linux-x86-64.so.2`). The build puts a loader copy named after the app in
# `X.app/gnu-gnu-gnu/` (GNUstep strips its library-combo folder when it looks for the
# bundle) and AppRun runs the app's program through it. A wrap_bins shim in the .app
# uses the same copy by itself.
_SH_GNUSTEP_APP_LOADER = (
    '_GS_REAL="$(readlink -f "$TARGET_BIN" 2>/dev/null || true)"\n'
    'case "$_GS_REAL" in\n'
    '  */*.app/*)\n'
    '    _GS_LD="${_GS_REAL%/*}/gnu-gnu-gnu/${_GS_REAL##*/}"\n'
    '    if [ "$(head -c 2 "$_GS_REAL" 2>/dev/null)" != "#!" ] && [ -f "$_GS_LD" ] && [ ! -L "$_GS_LD" ]; then\n'
    '      LOADER="$_GS_LD"; TARGET_BIN="$_GS_REAL"\n'
    '    fi\n'
    '    unset _GS_LD\n'
    '    ;;\n'
    'esac\n'
    'unset _GS_REAL\n'
)


def sh_find_loader(indent: str = "") -> str:
    """Return the loader lookup snippet, each line prefixed with `indent`."""
    return "".join(indent + line + "\n" for line in _SH_FIND_LOADER.splitlines())


def render_ld_shim(
    here_expr: str,
    target_expr: str,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    argv0_expr: Optional[str] = None,
) -> str:
    """Render a POSIX `/bin/sh` shim that runs an ELF through the bundled `ld-linux`.

    Under `bundle_libc: true`, any ELF started directly by the kernel uses the HOST
    loader and glibc, which fails when the bundled libraries need a newer glibc. The
    shim re-executes the real binary through the bundled loader instead.

    Args:
        here_expr: Shell expression assigned to `HERE` (the AppDir root), evaluated
            after `SELF_DIR` (the shim's own resolved directory) is set.
        target_expr: Shell expression for the real ELF binary to run.
        extra_lib_dirs: Private library dirs appended to the search path.
        argv0_expr: Optional `--argv0` value so the program sees its public name
            (Python's `sys.executable`, multi-call binaries keyed on argv[0], etc.).
    """
    # ld-linux --argv0 (glibc 2.33+) sets the argv[0] the program sees; without it argv[0] would
    # be the path of the .bin file.
    argv0 = f' --argv0 "{argv0_expr}"' if argv0_expr else ""
    return (
        "#!/bin/sh\n"
        "# Generated by pydeb2ai: run the real binary via the AppDir's bundled ld-linux.\n"
        'SELF_DIR="$(dirname "$(readlink -f "$0")")"\n'
        f'HERE="{here_expr}"\n'
        + _SH_FIND_LOADER
        + 'if [ -z "$LOADER" ]; then\n'
        '  echo "ERROR: bundled ld-linux not found under $HERE" >&2\n'
        "  exit 127\n"
        "fi\n"
        f'LIB_PATH="{bundled_lib_path("$HERE", extra_lib_dirs)}"\n'
        f'exec "$LOADER" --library-path "$LIB_PATH"{argv0} "{target_expr}" "$@"\n'
    )


def _format_env_exports(env: Dict[str, str]) -> str:
    """Format recipe `env:` entries into POSIX `/bin/sh` `export` lines.

    Values are emitted inside double quotes on purpose so recipes can reference
    `$HERE`, `$APPDIR`, or host variables such as `$HOME`. Only embedded `"` is
    escaped; `$`, backticks and backslashes keep their normal shell meaning.
    Keys are validated as shell identifiers by `recipe.py`.
    """
    if not env:
        return ""
    lines = ["# Recipe custom environment variables"]
    for key, val in env.items():
        # Only the quote that would end the string is escaped (see the docstring).
        escaped = val.replace('"', '\\"')
        lines.append(f'export {key}="{escaped}"')
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Host environment for host programs (v1.0.52).
#
# AppRun points many variables at the AppDir (PYTHONHOME, GCONV_PATH, the GStreamer
# and Qt plugin paths, LD_LIBRARY_PATH in native mode, ...). Every process the app
# starts inherits them, including the HOST programs it opens: the browser for a help
# link, the file manager for "show in folder", a terminal. Those then load the
# AppImage's plugins, gconv modules or Python instead of their own, and can fail
# (a host Python with the bundled PYTHONHOME stops with "No module named
# 'encodings'"). Anylinux-AppImages fixes this with a preload library (anylinux.so);
# pydeb2ai stays shell-only:
#   * AppRun saves the host's value of every variable it may change in
#     `PYDEB2AI_HOST_<NAME>` (names listed in `PYDEB2AI_HOST_ENV_VARS`);
#   * `usr/lib/pydeb2ai/host-run PROG ARGS` puts those values back and runs PROG;
#   * `usr/bin/xdg-open` (first on PATH) runs the host's xdg-open through host-run;
#   * `usr/lib/pydeb2ai/gio-launch-desktop`, named in GIO_LAUNCH_DESKTOP, does the
#     same for every .desktop launch made by GLib (GTK apps), unless the program
#     launched is inside the AppDir.
# Programs that the app starts directly (KDE's KIO, fork+exec) still inherit the
# AppImage's environment. Recipes opt out with `restore_host_env: false`; at run
# time `PYDEB2AI_KEEP_ENV=1` keeps the AppImage's environment for host programs.
# ---------------------------------------------------------------------------

# AppDir-relative directory of the helper scripts above (outside the bin dirs, so the
# auto-wrapping and the build report never treat them as programs of the app).
HOST_ENV_HELPER_DIR = "usr/lib/pydeb2ai"

# Every variable a generated AppRun may set, besides the recipe's `env:` keys and the
# automatic defaults (GStreamer, MLT, GTK), which `write_apprun` adds.
HOST_ENV_BASE_VARS = (
    "PATH",
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "UNION_PRELOAD",
    "XDG_DATA_DIRS",
    "GSETTINGS_SCHEMA_DIR",
    "GCONV_PATH",
    "GDK_PIXBUF_MODULE_FILE",
    "GI_TYPELIB_PATH",
    "GIO_LAUNCH_DESKTOP",
    "GNUSTEP_CONFIG_FILE",
    "GUILE_LOAD_PATH",
    "GUILE_LOAD_COMPILED_PATH",
    "GUILE_SYSTEM_EXTENSIONS_PATH",
    "LIBHEIF_PLUGIN_PATH",
    "MATPLOTLIBRC",
    "PERLLIB",
    "PERL5LIB",
    "PERL5OPT",
    "PYDEB2AI_PERL",
    "PYTHONHOME",
    "PYTHONPATH",
    "PYTHONDONTWRITEBYTECODE",
    "QT_PLUGIN_PATH",
    "TCLLIBPATH",
    "XDG_CONFIG_DIRS",
    "ASPELL_CONF",
    "VIRTUAL_ENV",
    "VIRTUAL_ENV_PROMPT",
    "SDL_VIDEO_X11_WMCLASS",
    "SDL_VIDEO_WAYLAND_WMCLASS",
    "SDL_APP_ID",
)

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def host_env_var_names(env: Optional[Dict[str, str]] = None) -> List[str]:
    """The variables AppRun saves for host programs: the base list plus `env` keys."""
    names = list(HOST_ENV_BASE_VARS)
    for key in (env or {}):
        if _ENV_NAME_RE.match(key) and key not in names and not key.startswith("PYDEB2AI_"):
            names.append(key)
    return names


def sh_save_host_env(names: Sequence[str]) -> str:
    """AppRun snippet that saves the host's values of `names` before AppRun changes them.

    A name already listed in `PYDEB2AI_HOST_ENV_VARS` is skipped: when the app restarts
    itself through AppRun, or one pydeb2ai AppImage starts another, the current value
    is no longer the host's, and the saved one must survive. A variable that was not
    set is listed without a `PYDEB2AI_HOST_` copy, so host-run unsets it.
    `${NAME+x}` tells "unset" from "set but empty".
    """
    return (
        "# Save the host's values of the variables AppRun changes (see usr/lib/pydeb2ai/host-run).\n"
        f'for _HV in {" ".join(names)}; do\n'
        '  case " ${PYDEB2AI_HOST_ENV_VARS:-} " in *" $_HV "*) continue ;; esac\n'
        '  eval "_HV_SET=\\${$_HV+x}"\n'
        '  if [ -n "$_HV_SET" ]; then eval "export PYDEB2AI_HOST_$_HV=\\"\\$$_HV\\""; fi\n'
        '  PYDEB2AI_HOST_ENV_VARS="${PYDEB2AI_HOST_ENV_VARS:+$PYDEB2AI_HOST_ENV_VARS }$_HV"\n'
        "done\n"
        "export PYDEB2AI_HOST_ENV_VARS\n"
        "unset _HV _HV_SET\n"
    )


# AppRun snippet: let GLib start .desktop launches through pydeb2ai's gio-launch-desktop
# (GLib reads GIO_LAUNCH_DESKTOP before its compiled-in path), if the build installed it.
_SH_GIO_LAUNCH_DESKTOP = (
    f'if [ -x "$HERE/{HOST_ENV_HELPER_DIR}/gio-launch-desktop" ]; then\n'
    f'  export GIO_LAUNCH_DESKTOP="$HERE/{HOST_ENV_HELPER_DIR}/gio-launch-desktop"\n'
    "fi\n"
)


def render_host_run() -> str:
    """`usr/lib/pydeb2ai/host-run PROG ARGS`: run PROG with the host's environment."""
    return (
        "#!/bin/sh\n"
        "# Generated by pydeb2ai: run a HOST program with the environment the AppImage was\n"
        "# started with. AppRun saved the host's value of each variable it changes in\n"
        "# PYDEB2AI_HOST_<NAME> and listed the names in PYDEB2AI_HOST_ENV_VARS; a listed\n"
        "# name without a saved value was not set on the host and is unset here.\n"
        "# PYDEB2AI_KEEP_ENV=1 keeps the AppImage's environment instead.\n"
        'if [ -n "${PYDEB2AI_HOST_ENV_VARS:-}" ] && [ "${PYDEB2AI_KEEP_ENV:-}" != "1" ]; then\n'
        "  for _HV in $PYDEB2AI_HOST_ENV_VARS; do\n"
        "    # Only plain variable names reach eval.\n"
        '    case "$_HV" in ""|[0-9]*|*[!A-Za-z0-9_]*) continue ;; esac\n'
        '    eval "_HV_SET=\\${PYDEB2AI_HOST_$_HV+x}"\n'
        '    if [ -n "$_HV_SET" ]; then\n'
        '      eval "export $_HV=\\"\\$PYDEB2AI_HOST_$_HV\\""\n'
        '      unset "PYDEB2AI_HOST_$_HV"\n'
        "    else\n"
        '      unset "$_HV"\n'
        "    fi\n"
        "  done\n"
        "  unset _HV _HV_SET PYDEB2AI_HOST_ENV_VARS\n"
        "fi\n"
        'exec "$@"\n'
    )


def render_xdg_open_shim() -> str:
    """`usr/bin/xdg-open`: open files and URLs with the host's xdg-open and environment.

    The host's xdg-open is looked up in the host's PATH (as AppRun saved it), skipping
    directories inside the AppDir. Without one, a bundled xdg-open (moved to
    `usr/lib/pydeb2ai/xdg-open.bundled`) is used, as before.
    """
    return (
        "#!/bin/sh\n"
        "# Generated by pydeb2ai: open files and URLs with the HOST's xdg-open, which starts\n"
        "# the host's browser or file manager, with the host's environment (host-run).\n"
        'HERE="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"\n'
        f'_HELPERS="$HERE/{HOST_ENV_HELPER_DIR}"\n'
        '_REST="${PYDEB2AI_HOST_PATH-$PATH}:/usr/local/bin:/usr/bin:/bin:"\n'
        'while [ -n "$_REST" ]; do\n'
        '  _DIR="${_REST%%:*}"\n'
        '  _REST="${_REST#*:}"\n'
        '  case "$_DIR" in ""|"$HERE"|"$HERE"/*) continue ;; esac\n'
        '  if [ -f "$_DIR/xdg-open" ] && [ -x "$_DIR/xdg-open" ]; then\n'
        '    exec "$_HELPERS/host-run" "$_DIR/xdg-open" "$@"\n'
        "  fi\n"
        "done\n"
        'if [ -x "$_HELPERS/xdg-open.bundled" ]; then exec "$_HELPERS/xdg-open.bundled" "$@"; fi\n'
        'echo "xdg-open: not found on this system" >&2\n'
        "exit 127\n"
    )


def render_sensible_browser_shim() -> str:
    """`usr/bin/sensible-browser`: $BROWSER, else the desktop's default browser (v1.1.21).

    Debian's sensible-browser tries $BROWSER, then x-www-browser; a desktop with its
    browser installed by hand (Firefox in the home dir) has no x-www-browser, and Auto
    Multiple Choice's Help menu stopped with "x-www-browser: not found". This one runs
    $BROWSER with the host's environment, else the xdg-open shim, which asks the
    desktop for its default browser.
    """
    return (
        "#!/bin/sh\n"
        "# Generated by pydeb2ai: open a URL with $BROWSER, else the desktop's default\n"
        "# browser (xdg-open), with the host's environment.\n"
        'HERE="$(cd "$(dirname "$(readlink -f "$0")")/../.." && pwd)"\n'
        f'_HELPERS="$HERE/{HOST_ENV_HELPER_DIR}"\n'
        'if [ -n "${BROWSER:-}" ]; then\n'
        '  eval "\\"\\$_HELPERS/host-run\\" $BROWSER \\"\\$@\\""; _RC=$?\n'
        '  # 126/127: the command could not run; fall back like Debian does.\n'
        '  if [ "$_RC" -ne 126 ] && [ "$_RC" -ne 127 ]; then exit "$_RC"; fi\n'
        "fi\n"
        'exec "$HERE/usr/bin/xdg-open" "$@"\n'
    )


def render_gio_launch_desktop() -> str:
    """`usr/lib/pydeb2ai/gio-launch-desktop`: GLib's launch helper, host env for host programs.

    Does what GLib's own helper does (sets GIO_LAUNCHED_DESKTOP_FILE_PID to the pid of
    the program about to run, then execs it), but a program outside the AppDir runs
    through host-run. `exec` keeps the pid, so the pid stays right.
    """
    return (
        "#!/bin/sh\n"
        "# Generated by pydeb2ai: GLib starts each .desktop launch through this helper\n"
        "# (GIO_LAUNCH_DESKTOP, set by AppRun). Host programs get the host's environment.\n"
        'SELF_DIR="$(dirname "$(readlink -f "$0")")"\n'
        'HERE="$(cd "$SELF_DIR/../../.." && pwd)"\n'
        "export GIO_LAUNCHED_DESKTOP_FILE_PID=$$\n"
        'case "${1:-}" in\n'
        '  */*) _PROG="$1" ;;\n'
        '  *) _PROG="$(command -v -- "${1:-}" 2>/dev/null || true)" ;;\n'
        "esac\n"
        'case "$_PROG" in "$HERE"/*) exec "$@" ;; esac\n'
        'exec "$SELF_DIR/host-run" "$@"\n'
    )


def install_host_env_helpers(appdir: Path) -> List[str]:
    """Install host-run, gio-launch-desktop and the xdg-open shim (generated AppRun only).

    A bundled `usr/bin/xdg-open` (xdg-utils) is kept as `xdg-open.bundled`, used when
    the host has none. Returns the AppDir-relative paths written.
    """
    helper_dir = appdir / HOST_ENV_HELPER_DIR
    helper_dir.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    for name, text in (("host-run", render_host_run()),
                       ("gio-launch-desktop", render_gio_launch_desktop())):
        path = helper_dir / name
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o755)
        written.append(path.relative_to(appdir).as_posix())
    bin_dir = appdir / "usr/bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    xdg_open = bin_dir / "xdg-open"
    if xdg_open.is_symlink() or xdg_open.exists():
        bundled = helper_dir / "xdg-open.bundled"
        if xdg_open.is_file():
            shutil.copy2(xdg_open, bundled)
            os.chmod(bundled, 0o755)
            log.info("Bundled xdg-open kept as %s/xdg-open.bundled (used when the host has none)",
                     HOST_ENV_HELPER_DIR)
        xdg_open.unlink()
    xdg_open.write_text(render_xdg_open_shim(), encoding="utf-8")
    os.chmod(xdg_open, 0o755)
    written.append(xdg_open.relative_to(appdir).as_posix())
    # v1.1.21: a bundled sensible-browser (sensible-utils) falls back to the desktop's
    # default browser instead of failing on a host without x-www-browser.
    sensible = bin_dir / "sensible-browser"
    if sensible.is_symlink() or sensible.exists():
        sensible.unlink()
        sensible.write_text(render_sensible_browser_shim(), encoding="utf-8")
        os.chmod(sensible, 0o755)
        written.append(sensible.relative_to(appdir).as_posix())
        log.info("sensible-browser opens $BROWSER, else the desktop's default browser (xdg-open)")
    log.info("Host programs the app opens (xdg-open, GLib launches) get the host's environment "
             "back (restore_host_env: false turns this off)")
    return written


def apprun_is_generated(appdir: Path) -> bool:
    """True when AppDir/AppRun is a pydeb2ai script that saves the host environment.

    False for the upstream AppRun binary and for scripts written with
    `restore_host_env: false` (or replaced by a recipe's `script:`).
    """
    try:
        data = (appdir / "AppRun").read_bytes()
    except OSError:
        return False
    return data.startswith(b"#!") and b"PYDEB2AI_HOST_ENV_VARS" in data


# ---------------------------------------------------------------------------
# Shared AppRun shell fragments. Each fragment only touches its variable when
# the corresponding directory exists, and appends inherited values with the
# `${VAR:+:$VAR}` idiom so an unset variable never leaves an empty `:` entry
# (an empty entry means "current directory" for LD_LIBRARY_PATH and friends).
# ---------------------------------------------------------------------------

_SH_NOFILE = (
    "# Raise the soft open-file limit towards the hard limit (at most 65536). Bundled\n"
    "# libraries can need more than the usual 1024: GtkSourceView 4 with libxml2 2.15\n"
    "# keeps every language file it reads open (~700 in Inkscape's XML editor).\n"
    '_NOFILE_HARD="$(ulimit -Hn 2>/dev/null)" || _NOFILE_HARD=""\n'
    '_NOFILE_SOFT="$(ulimit -n 2>/dev/null)" || _NOFILE_SOFT=""\n'
    'case "$_NOFILE_HARD" in unlimited) _NOFILE_HARD=65536 ;; ""|*[!0-9]*) _NOFILE_HARD=0 ;; esac\n'
    'case "$_NOFILE_SOFT" in ""|*[!0-9]*) _NOFILE_SOFT=65536 ;; esac\n'
    'if [ "$_NOFILE_HARD" -gt 65536 ]; then _NOFILE_HARD=65536; fi\n'
    'if [ "$_NOFILE_SOFT" -lt "$_NOFILE_HARD" ]; then ulimit -n "$_NOFILE_HARD" 2>/dev/null || true; fi\n'
)

_SH_GSETTINGS = (
    'if [ -d "$HERE/usr/share/glib-2.0/schemas" ]; then\n'
    '  export GSETTINGS_SCHEMA_DIR="$HERE/usr/share/glib-2.0/schemas${GSETTINGS_SCHEMA_DIR:+:$GSETTINGS_SCHEMA_DIR}"\n'
    "fi\n"
)

# Keep bundled Python isolated from host site-packages and avoid writing .pyc files
# into the read-only mount.
_SH_PYTHON = (
    'if [ -d "$HERE/usr/lib/python3/dist-packages" ]; then\n'
    '  export PYTHONHOME="$HERE/usr"\n'
    '  export PYTHONPATH="$HERE/usr/lib/python3/dist-packages${PYTHONPATH:+:$PYTHONPATH}"\n'
    "  export PYTHONDONTWRITEBYTECODE=1\n"
    "fi\n"
    # A Python virtual environment on the host must not leak into the bundled Python.
    # Apps that look for a `python` on PATH (Blender sets sys.executable that way)
    # would pick the venv's, and its pyvenv.cfg then makes the venv sys.prefix, so the
    # bundled modules are not found (Blender: "No module named 'numpy'"). Drop PATH
    # entries whose parent holds a pyvenv.cfg, and the activation variables.
    'if [ -e "$HERE/usr/bin/python3" ] || [ -d "$HERE/usr/lib/python3/dist-packages" ]; then\n'
    '  _PY_REST="$PATH:"\n'
    '  _PY_PATH=""\n'
    '  while [ -n "$_PY_REST" ]; do\n'
    '    _PY_DIR="${_PY_REST%%:*}"\n'
    '    _PY_REST="${_PY_REST#*:}"\n'
    '    if [ -n "$_PY_DIR" ] && [ ! -f "$_PY_DIR/../pyvenv.cfg" ]; then\n'
    '      _PY_PATH="${_PY_PATH:+$_PY_PATH:}$_PY_DIR"\n'
    "    fi\n"
    "  done\n"
    '  PATH="$_PY_PATH"\n'
    "  export PATH\n"
    "  unset _PY_REST _PY_PATH _PY_DIR VIRTUAL_ENV VIRTUAL_ENV_PROMPT\n"
    "fi\n"
)

PERL_SELF_MODULE = "PyDeb2AIPerlSelf"
_PERL_SELF_MODULE_TEXT = (
    "package PyDeb2AIPerlSelf;  # pydeb2ai (v1.1.20): $^X is the perl shim, not the bundled loader\n"
    "$^X = $ENV{PYDEB2AI_PERL} if defined $ENV{PYDEB2AI_PERL} && -x $ENV{PYDEB2AI_PERL};\n"
    "1;\n"
)


def install_perl_self_module(appdir: Path) -> bool:
    """Write the module that gives a bundled perl under bundle_libc the right $^X (v1.1.20)."""
    perl = appdir / "usr/bin/perl"
    if not (perl.exists() or perl.is_symlink()):
        return False
    target = appdir / "usr/lib/pydeb2ai/perl" / (PERL_SELF_MODULE + ".pm")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_PERL_SELF_MODULE_TEXT, encoding="utf-8")
    log.info("Bundled perl: %s sets $^X to the perl shim (scripts that re-run perl)",
             target.relative_to(appdir).as_posix())
    return True


# Bundled Perl modules (v1.1.7, frozen-bubble). Debian's perl has its module dirs
# compiled in as /usr/..., so a bundled perl or the host's sees only the host's modules
# ("Can't locate Data/Dumper.pm", "Compress/Bzip2.pm"). PERL5LIB lists the bundled dirs
# in the order of Debian's @INC; the host's dirs stay after them.
_SH_PERL5LIB = (
    'if [ -x "$HERE/usr/bin/perl" ]; then\n'
    '  _PERL_DIRS=""\n'
    '  for _PERL_DIR in "$HERE"/usr/lib/*/perl5/[0-9]* "$HERE"/usr/share/perl5 "$HERE"/usr/lib/*/perl-base \\\n'
    '      "$HERE"/usr/lib/*/perl/[0-9]* "$HERE"/usr/share/perl/[0-9]*; do\n'
    '    if [ -d "$_PERL_DIR" ]; then _PERL_DIRS="${_PERL_DIRS:+$_PERL_DIRS:}$_PERL_DIR"; fi\n'
    '  done\n'
    '  if [ -n "$_PERL_DIRS" ]; then export PERL5LIB="$_PERL_DIRS${PERL5LIB:+:$PERL5LIB}"; fi\n'
    # v1.1.20 (Auto Multiple Choice): under bundle_libc perl's $^X is the bundled
    # loader, so `exec($^X, $script)` ran ld-linux on a Perl file ("invalid ELF
    # header"). A one-line module, loaded through PERL5OPT, sets $^X to the perl shim.
    '  if [ -f "$HERE/usr/lib/pydeb2ai/perl/' + PERL_SELF_MODULE + '.pm" ]; then\n'
    '    export PERL5LIB="$HERE/usr/lib/pydeb2ai/perl${PERL5LIB:+:$PERL5LIB}"\n'
    '    export PERL5OPT="-M' + PERL_SELF_MODULE + '${PERL5OPT:+ $PERL5OPT}"\n'
    '    export PYDEB2AI_PERL="$HERE/usr/bin/perl"\n'
    '  fi\n'
    '  unset _PERL_DIRS _PERL_DIR\n'
    'fi\n'
)

# Shell scripts whose /usr paths the build rewrote (v1.1.9, Fritzing) use PYDEB2AI_USR:
# a link with a fixed path in the user's cache that AppRun points at this AppDir's usr/.
# Symlinks such a script makes (Fritzing links its parts library into ~/.local) then
# keep working after the AppImage is mounted somewhere else on the next start.
_SH_STABLE_USR = (
    'unset PYDEB2AI_USR\n'
    'if [ -f "$HERE/usr/lib/pydeb2ai/stable-usr" ]; then\n'
    '  _SU_NAME="$(head -n 1 "$HERE/usr/lib/pydeb2ai/stable-usr" | tr -cd \'A-Za-z0-9._+-\')"\n'
    '  _SU_DIR="${XDG_CACHE_HOME:-${HOME:-/tmp}/.cache}/pydeb2ai/stable/${_SU_NAME:-app}"\n'
    '  if mkdir -p "$_SU_DIR" 2>/dev/null && ln -sfn "$HERE/usr" "$_SU_DIR/usr" 2>/dev/null; then\n'
    '    export PYDEB2AI_USR="$_SU_DIR/usr"\n'
    '  fi\n'
    '  unset _SU_NAME _SU_DIR\n'
    'fi\n'
)

# GNUstep apps (v1.1.9, TextEdit.app) find their bundles (the display backend
# libgnustep-back) through the /usr paths in /etc/GNUstep/GNUstep.conf; without GNUstep
# on the host they stopped with "Unable to find backend back". AppRun writes a copy of
# the bundled GNUstep.conf whose /usr paths point into the AppDir and names it in
# GNUSTEP_CONFIG_FILE. GNUstep ignores a config file that others can write, so the
# copy is made with mktemp (mode 600) and then moved into place.
_SH_GNUSTEP = (
    'if [ -f "$HERE/etc/GNUstep/GNUstep.conf" ]; then\n'
    '  _GS_DIR="${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}"\n'
    '  _GS_CONF="$_GS_DIR/pydeb2ai-GNUstep-$(id -u)-$(printf \'%s\' "$HERE" | cksum | cut -d \' \' -f 1).conf"\n'
    '  _GS_HERE="$(printf \'%s\' "$HERE" | sed \'s/[\\\\|&]/\\\\&/g\')"\n'
    '  if _GS_TMP="$(mktemp "$_GS_DIR/pydeb2ai-GNUstep.XXXXXX" 2>/dev/null)"; then\n'
    '    if sed -e "/=\\/usr\\/local\\//!s|=/usr/|=$_GS_HERE/usr/|" "$HERE/etc/GNUstep/GNUstep.conf" > "$_GS_TMP" \\\n'
    '        && mv -f "$_GS_TMP" "$_GS_CONF"; then\n'
    '      export GNUSTEP_CONFIG_FILE="$_GS_CONF"\n'
    '    else\n'
    '      rm -f "$_GS_TMP"\n'
    '    fi\n'
    '  fi\n'
    '  unset _GS_DIR _GS_CONF _GS_HERE _GS_TMP\n'
    'fi\n'
)

# Guile (v1.1.12, GnuCash): libguile has its module dirs compiled in as /usr/share/guile
# and /usr/lib/<triplet>/guile, so on a host without Guile a bundled GnuCash aborted after
# its splash screen with no message. The bundled dirs of each Guile version go first on
# Guile's search paths; the host's values, if any, stay after them.
_SH_GUILE = (
    'for _GU_LIB in "$HERE"/usr/lib/*-linux-gnu/libguile-*.so.*; do\n'
    '  [ -e "$_GU_LIB" ] || continue\n'
    '  _GU_SRC=""; _GU_GO=""; _GU_EXT=""\n'
    '  for _GU_DIR in "$HERE"/usr/share/guile/[0-9]*; do\n'
    '    [ -d "$_GU_DIR" ] || continue\n'
    '    _GU_V="${_GU_DIR##*/}"\n'
    '    for _GU_D in "$_GU_DIR" "$HERE/usr/share/guile/site/$_GU_V"; do\n'
    '      if [ -d "$_GU_D" ]; then _GU_SRC="${_GU_SRC:+$_GU_SRC:}$_GU_D"; fi\n'
    '    done\n'
    '    for _GU_D in "$HERE"/usr/lib/*-linux-gnu/guile/"$_GU_V"/ccache "$HERE"/usr/lib/*-linux-gnu/guile/"$_GU_V"/site-ccache; do\n'
    '      if [ -d "$_GU_D" ]; then _GU_GO="${_GU_GO:+$_GU_GO:}$_GU_D"; fi\n'
    '    done\n'
    '    for _GU_D in "$HERE"/usr/lib/*-linux-gnu/guile/"$_GU_V"/extensions; do\n'
    '      if [ -d "$_GU_D" ]; then _GU_EXT="${_GU_EXT:+$_GU_EXT:}$_GU_D"; fi\n'
    '    done\n'
    '  done\n'
    '  if [ -n "$_GU_SRC" ]; then export GUILE_LOAD_PATH="$_GU_SRC${GUILE_LOAD_PATH:+:$GUILE_LOAD_PATH}"; fi\n'
    '  if [ -n "$_GU_GO" ]; then export GUILE_LOAD_COMPILED_PATH="$_GU_GO${GUILE_LOAD_COMPILED_PATH:+:$GUILE_LOAD_COMPILED_PATH}"; fi\n'
    '  if [ -n "$_GU_EXT" ]; then export GUILE_SYSTEM_EXTENSIONS_PATH="$_GU_EXT${GUILE_SYSTEM_EXTENSIONS_PATH:+:$GUILE_SYSTEM_EXTENSIONS_PATH}"; fi\n'
    '  unset _GU_SRC _GU_GO _GU_EXT _GU_DIR _GU_V _GU_D\n'
    '  break\n'
    'done\n'
    'unset _GU_LIB\n'
)

# matplotlib (v1.1.12, Pitivi, Graphs): Debian and Ubuntu patch it to read its settings
# only from /etc/matplotlibrc, so a bundled matplotlib stopped with "Could not find
# matplotlibrc file; your Matplotlib install is broken". MATPLOTLIBRC names the bundled
# copy (the build also points its data dir into the AppDir, see
# appdir.relocate_matplotlib_data). A value the user set is kept.
_SH_MATPLOTLIB = (
    'if [ -z "${MATPLOTLIBRC:-}" ] && [ -f "$HERE/usr/share/matplotlib/mpl-data/matplotlibrc" ]; then\n'
    '  export MATPLOTLIBRC="$HERE/usr/share/matplotlib/mpl-data/matplotlibrc"\n'
    'fi\n'
)

# Native AppRun only (v1.1.7): a bundled Perl script whose #! names /usr/bin/perl
# would run with the host's perl, which may lack the version the bundled XS modules
# were built for or be only perl-base. Run it with the bundled perl; perl still reads
# the switches on the script's #! line (`-w`).
_SH_PERL_SCRIPT = (
    'if [ -x "$HERE/usr/bin/perl" ]; then\n'
    '  case "$TARGET_BIN" in */*) _PERL_SCRIPT="$TARGET_BIN" ;; *) _PERL_SCRIPT="$(command -v "$TARGET_BIN" 2>/dev/null || true)" ;; esac\n'
    '  case "$_PERL_SCRIPT" in\n'
    '    "$HERE"/*)\n'
    '      if [ -f "$_PERL_SCRIPT" ] && head -n 1 "$_PERL_SCRIPT" 2>/dev/null | grep -q \'^#![[:space:]]*\\(/usr/bin/perl\\|/usr/bin/env[[:space:]][[:space:]]*perl\\)\\([[:space:]]\\|$\\)\'; then\n'
    '        set -- "$_PERL_SCRIPT" $BIN_ARGS "$@"\n'
    '        BIN_ARGS=""\n'
    '        TARGET_BIN="$HERE/usr/bin/perl"\n'
    '      fi\n'
    '      ;;\n'
    '  esac\n'
    '  unset _PERL_SCRIPT\n'
    'fi\n'
)

# Aggregate GObject Introspection typelib directories for PyGObject / GTK apps.
# Besides the public `usr/lib/<triplet>/girepository-1.0`, some packages keep
# private typelibs one level deeper: gjs ships `GjsPrivate-1.0.typelib` in
# `usr/lib/<triplet>/gjs/girepository-1.0` and looks for it only at its
# compiled-in absolute /usr path, so a bundled gjs (Foliate) dies with
# "Typelib file for namespace 'GjsPrivate' ... not found" unless that
# directory is on GI_TYPELIB_PATH too. Public directories come first so a
# private copy can never shadow them. Globs that match nothing stay literal
# and are skipped by the `-d` test.
_SH_GI_TYPELIB = (
    '_GI_PATH=""\n'
    'for _GI_DIR in "$HERE"/usr/lib/*-linux-gnu/girepository-1.0 '
    '"$HERE/usr/lib/girepository-1.0" '
    '"$HERE"/usr/lib/*-linux-gnu/*/girepository-1.0; do\n'
    '  if [ -d "$_GI_DIR" ]; then _GI_PATH="${_GI_PATH:+$_GI_PATH:}$_GI_DIR"; fi\n'
    "done\n"
    'if [ -n "$_GI_PATH" ]; then export GI_TYPELIB_PATH="$_GI_PATH${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"; fi\n'
)

# Point libheif at bundled codec plugins (AV1/HEVC/etc.) when present.
_SH_LIBHEIF = (
    'if [ -z "${LIBHEIF_PLUGIN_PATH:-}" ]; then\n'
    '  if [ -d "$HERE/usr/lib/x86_64-linux-gnu/libheif/plugins" ]; then\n'
    '    export LIBHEIF_PLUGIN_PATH="$HERE/usr/lib/x86_64-linux-gnu/libheif/plugins"\n'
    '  elif [ -d "$HERE/usr/lib/aarch64-linux-gnu/libheif/plugins" ]; then\n'
    '    export LIBHEIF_PLUGIN_PATH="$HERE/usr/lib/aarch64-linux-gnu/libheif/plugins"\n'
    "  fi\n"
    "fi\n"
)

# Tcl finds its packages through auto_path, which Debian's tcl compiles to the host's
# /usr/lib/tcltk and /usr/share/tcltk (v1.1.15, WaveSurfer: "can't find package snack
# 2.2"). TCLLIBPATH (a Tcl list: space-separated) puts the bundled dirs first.
_SH_TCLLIBPATH = (
    '_TCL_PATH=""\n'
    'for _TCL_DIR in "$HERE"/usr/lib/tcltk/*-linux-gnu "$HERE/usr/lib/tcltk" "$HERE/usr/share/tcltk"; do\n'
    '  if [ -d "$_TCL_DIR" ]; then _TCL_PATH="${_TCL_PATH:+$_TCL_PATH }$_TCL_DIR"; fi\n'
    "done\n"
    'if [ -n "$_TCL_PATH" ]; then export TCLLIBPATH="$_TCL_PATH${TCLLIBPATH:+ $TCLLIBPATH}"; fi\n'
)

# Data that bundled libraries look for at a compiled-in /usr or /etc path (v1.1.16):
# * JNI libraries: a Java app's System.loadLibrary searches java.library.path, which is
#   LD_LIBRARY_PATH plus the JVM's compiled-in /usr/lib/jni dirs (Jameica: "Could not
#   load SWT library"; its launcher cd's elsewhere, so the binpatched ././ dirs miss).
# * Config in /etc/xdg (Luakit: "couldn't find rc file"): the bundled etc/xdg goes after
#   the host's dirs, so the host's own config still wins.
# * aspell dictionaries (enchant, Lios: "/usr/lib/aspell/en can not be opened"): its
#   data-dir and dict-dir are compiled in as /usr/lib/aspell.
_SH_APP_DATA = (
    'if [ -d "$HERE/usr/lib/jvm" ]; then\n'
    '  for _JNI_DIR in "$HERE/usr/lib/jni" "$HERE"/usr/lib/*-linux-gnu*/jni; do\n'
    '    if [ -d "$_JNI_DIR" ]; then LD_LIBRARY_PATH="$_JNI_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"; fi\n'
    '  done\n'
    '  if [ -n "${LD_LIBRARY_PATH:-}" ]; then export LD_LIBRARY_PATH; fi\n'
    # v1.1.25 (Xperia Flashtool): JNA finds C libraries by name in jna.library.path and
    # the host's ldconfig dirs, never in the AppImage ("Libusb not found").
    '  for _JNA_JAR in "$HERE"/usr/share/java/jna*.jar; do\n'
    '    [ -f "$_JNA_JAR" ] || continue\n'
    '    _JNA_PATH=""\n'
    '    for _JNA_DIR in "$HERE"/usr/lib/*-linux-gnu "$HERE/usr/lib"; do\n'
    '      if [ -d "$_JNA_DIR" ]; then _JNA_PATH="${_JNA_PATH:+$_JNA_PATH:}$_JNA_DIR"; fi\n'
    '    done\n'
    '    case " ${JAVA_TOOL_OPTIONS:-} " in\n'
    '      *jna.library.path=*) ;;\n'
    '      *) export JAVA_TOOL_OPTIONS="-Djna.library.path=$_JNA_PATH${JAVA_TOOL_OPTIONS:+ $JAVA_TOOL_OPTIONS}" ;;\n'
    '    esac\n'
    '    break\n'
    '  done\n'
    '  unset _JNA_JAR _JNA_PATH _JNA_DIR\n'
    'fi\n'
    'if [ -d "$HERE/etc/xdg" ]; then\n'
    '  export XDG_CONFIG_DIRS="${XDG_CONFIG_DIRS:-/etc/xdg}:$HERE/etc/xdg"\n'
    'fi\n'
    'if [ -d "$HERE/usr/lib/aspell" ] && [ -z "${ASPELL_CONF:-}" ]; then\n'
    '  export ASPELL_CONF="data-dir $HERE/usr/lib/aspell;dict-dir $HERE/usr/lib/aspell"\n'
    'fi\n'
)

# `Exec=env NAME=VALUE ... prog args`: Audacity ships `Exec=env GDK_BACKEND=x11
# audacity %F`. Launched as-is, `env` itself runs through the bundled loader but then
# execs `prog` from PATH, so the kernel starts it with the HOST ld-linux and glibc and
# the bundled libraries are never searched ("libsuil-0.so.0: cannot open shared
# object file"). AppRun applies the assignments itself and launches `prog` directly.
# Only plain NAME=VALUE words are handled; `env` with options (-u, -i, -S) is left
# untouched. A variable that is already set (a recipe's env:, exported earlier, or
# the user's own environment) keeps its value, as with every automatic default.
_SH_EXEC_ENV_PREFIX = r"""# `Exec=env NAME=VALUE ... prog`: apply the assignments here and run prog itself,
# so it starts through AppRun's loader instead of being exec'd by `env` from PATH.
_ENV_RE='^[A-Za-z_][A-Za-z0-9_]*='
if [ "$(echo "$EXEC_LINE" | awk -v re="$_ENV_RE" '{n = split($1, p, "/"); print (p[n] == "env" && NF >= 3 && $2 ~ re) ? 1 : 0}')" = "1" ]; then
  _EXEC_ASSIGNS="$(echo "$EXEC_LINE" | awk -v re="$_ENV_RE" '{for (i = 2; i <= NF && $i ~ re; i++) print $i}')"
  while IFS= read -r _EXEC_ASSIGN; do
    [ -n "$_EXEC_ASSIGN" ] || continue
    _EXEC_VAR="${_EXEC_ASSIGN%%=*}"
    # Safe eval: _EXEC_VAR matched [A-Za-z_][A-Za-z0-9_]* above.
    eval "_EXEC_SET=\${$_EXEC_VAR+x}"
    if [ -z "$_EXEC_SET" ]; then export "$_EXEC_ASSIGN"; fi
  done <<EOF
$_EXEC_ASSIGNS
EOF
  EXEC_LINE="$(echo "$EXEC_LINE" | awk -v re="$_ENV_RE" '{i = 2; while (i <= NF && $i ~ re) i++; s = ""; for (j = i; j <= NF; j++) s = s (s == "" ? "" : " ") $j; print s}')"
fi
"""

# Parse Exec= from the root .desktop file, strip field codes (%u, %F, ...), and split
# it into the program name and any fixed arguments.

# v1.1.21: SDL names its windows after /proc/self/exe, which under bundle_libc is the
# bundled loader: docks saw `ld-linux-x86-64.so.2` for FreedroidRPG and some 20 other
# games. With a bundled SDL, its window class is the .desktop file's StartupWMClass=,
# else the program's name, unless the user set one.
_SH_SDL_WMCLASS = (
    "# SDL games: window class for docks (SDL would use the bundled loader's name).\n"
    'if [ -z "${SDL_VIDEO_X11_WMCLASS:-}" ]; then\n'
    '  for _SDL_LIB in "$HERE"/usr/lib/*/libSDL2-2.0.so.0 "$HERE"/usr/lib/*/libSDL3.so.0 "$HERE"/usr/lib/*/libSDL-1.2.so.0; do\n'
    '    [ -e "$_SDL_LIB" ] || continue\n'
    '    _SDL_CLASS="$(sed -n \'s/^StartupWMClass=//p\' "$HERE"/*.desktop 2>/dev/null | head -n 1)"\n'
    '    [ -n "$_SDL_CLASS" ] || _SDL_CLASS="$(basename "$TARGET_BIN")"\n'
    '    export SDL_VIDEO_X11_WMCLASS="$_SDL_CLASS"\n'
    '    export SDL_VIDEO_WAYLAND_WMCLASS="${SDL_VIDEO_WAYLAND_WMCLASS:-$_SDL_CLASS}"\n'
    '    export SDL_APP_ID="${SDL_APP_ID:-$_SDL_CLASS}"\n'
    "    break\n"
    "  done\n"
    "  unset _SDL_LIB _SDL_CLASS\n"
    "fi\n"
)

_SH_PARSE_EXEC = (
    "# Parse Exec= from the root .desktop file and strip field codes (%u, %F, etc.).\n"
    'EXEC_LINE="$(grep -e \'^Exec=.*\' "$HERE"/*.desktop | head -n 1 | cut -d \'=\' -f 2- | sed -e \'s|%.||g\')"\n'
    + _SH_EXEC_ENV_PREFIX +
    'BIN_NAME="$(echo "$EXEC_LINE" | awk \'{print $1}\')"\n'
    'BIN_ARGS="$(echo "$EXEC_LINE" | cut -s -d \' \' -f 2-)"\n'
    "# Exec= arguments naming /usr files the AppImage ships (v1.1.22, drascula:\n"
    "# `scummvm -p /usr/share/scummvm/drascula/en`) point into the AppImage.\n"
    'if [ -n "$BIN_ARGS" ]; then\n'
    '  _PD_ARGS=""\n'
    '  for _PD_A in $BIN_ARGS; do\n'
    '    case "$_PD_A" in /usr/*) [ -e "$HERE$_PD_A" ] && _PD_A="$HERE$_PD_A" ;; esac\n'
    '    _PD_ARGS="${_PD_ARGS:+$_PD_ARGS }$_PD_A"\n'
    "  done\n"
    '  BIN_ARGS="$_PD_ARGS"; unset _PD_ARGS _PD_A\n'
    "fi\n"
)


def _sh_chdir_usr(var_ref: str = "$HERE") -> str:
    """Return the POSIX snippet that switches the working directory to `<AppDir>/usr`.

    Relocated binaries (`binpatch:` / `binpatch_files:`) open `././share/...`, which
    only resolves from inside `usr/`. Before leaving the caller's directory, relative
    arguments naming existing files (`app ./video.mkv`) and a relative
    `APPIMAGE_DEBUG_LOG` are made absolute so they keep pointing at the same files.
    Options (`-x`, `--flag=value`) and other non-existent names are passed through untouched.

    v1.1.24: a file the program is about to create does not exist yet, so up to v1.1.23
    `htmldoc -f a.pdf a.html` or `tool -o out.png` wrote it inside the AppImage's usr/
    (read-only, so the write failed or went nowhere). The value of an output option
    (`-o`, `--output`, `--outfile`, `--output-file`, also in the `--output=FILE` form, and
    `-f NAME.EXT`) is now made absolute too when its folder exists in the caller's directory. Values with
    `=` or `,` (option lists such as `-o key=value`) are left alone.
    """
    return (
        "# chdir_usr: relocated binaries resolve `././share/...` relative to usr/.\n"
        "# Keep relative file arguments, output files and the debug log path valid after the cd.\n"
        '_PD_OUT=""\n'
        'for _ARG in "$@"; do\n'
        "  shift\n"
        '  case "$_ARG" in\n'
        "    /*) ;;\n"
        "    --output=?*|--outfile=?*|--output-file=?*)\n"
        '      _PD_V="${_ARG#*=}"\n'
        '      case "$_PD_V" in /*|-*|*=*|*,*) ;; */*) [ -d "${_PD_V%/*}" ] && _ARG="${_ARG%%=*}=$PWD/$_PD_V" ;;\n'
        '        *) _ARG="${_ARG%%=*}=$PWD/$_PD_V" ;; esac ;;\n'
        "    -*) ;;\n"
        '    *) if [ -e "$_ARG" ]; then _ARG="$PWD/$_ARG"\n'
        '       elif [ -n "$_PD_OUT" ]; then\n'
        '         case "$_PD_OUT:$_ARG" in\n'
        "           *:|*=*|*,*) ;;\n"
        '           *:*/*) [ -d "${_ARG%/*}" ] && _ARG="$PWD/$_ARG" ;;\n'
        '           o:*|f:*.*) _ARG="$PWD/$_ARG" ;;\n'
        "         esac\n"
        "       fi ;;\n"
        "  esac\n"
        "  # The next argument is an output file name when this one is an output option;\n"
        "  # after `-f` (htmldoc's output file) only a name with an extension counts.\n"
        '  case "$_ARG" in -o|--output|--outfile|--output-file) _PD_OUT=o ;; -f) _PD_OUT=f ;; *) _PD_OUT="" ;; esac\n'
        '  set -- "$@" "$_ARG"\n'
        "done\n"
        "unset _PD_OUT _PD_V\n"
        'case "${APPIMAGE_DEBUG_LOG:-/}" in\n'
        "  /*) ;;\n"
        '  *) APPIMAGE_DEBUG_LOG="$PWD/$APPIMAGE_DEBUG_LOG" ;;\n'
        "esac\n"
        f'cd "{var_ref}/usr"\n'
    )


# v1.0.61 (idea from sharun, which drops it unless SHARUN_ALLOW_LD_PRELOAD=1): under
# bundle_libc the host's LD_PRELOAD libraries (gtk3-nocsd, gamemode, MangoHud, a Steam
# overlay, ...) would be loaded into the app by the BUNDLED loader. They were built
# for the host's glibc and its GTK/Qt, but resolve every dependency through the
# bundle's search path, so a host library can crash or refuse to load in the app. The
# variable is dropped after the host's value was saved, so host programs the app opens
# get it back (`host-run`, xdg-open). `PYDEB2AI_KEEP_LD_PRELOAD=1` keeps it; a recipe
# that needs a preload sets LD_PRELOAD in `env:` (exported after this).
_SH_DROP_HOST_LD_PRELOAD = (
    '# The host\'s LD_PRELOAD libraries were built for the host\'s glibc, not the bundled one;\n'
    '# PYDEB2AI_KEEP_LD_PRELOAD=1 keeps them.\n'
    'if [ -n "${LD_PRELOAD:-}" ] && [ "${PYDEB2AI_KEEP_LD_PRELOAD:-}" != "1" ]; then\n'
    '  unset LD_PRELOAD\n'
    'fi\n'
)


def render_libc_apprun(
    env: Optional[Dict[str, str]] = None,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    binpatch: bool = False,
    chdir_usr: bool = False,
    host_env: Optional[Sequence[str]] = None,
) -> str:
    """Render the loader-aware POSIX `/bin/sh` AppRun for `bundle_libc: true`.

    Key runtime behaviors:
      - Locates the bundled `ld-linux*.so.<N>` dynamic linker inside the mounted AppDir.
      - Rewrites relative `gdk-pixbuf` `loaders.cache` into `${XDG_RUNTIME_DIR:-/tmp}`
        so read-only SquashFS/DwarFS mounts work at any mount path. The per-launch
        copy is named after the PID (which `exec` keeps), so copies left by earlier
        launches whose PID is gone are deleted on the next launch.
      - Configures `GCONV_PATH`, `GSETTINGS_SCHEMA_DIR`, `PYTHONHOME`/`PYTHONPATH`,
        `GI_TYPELIB_PATH`, and `LIBHEIF_PLUGIN_PATH` when present.
      - Detects `#!` script entrypoints and runs them with the bundled interpreter
        (which is itself wrapped by `install_python3_libc_shim` when Python is bundled).
      - Honors `APPIMAGE_DEBUG_LOG=/path/to/log` to capture launch diagnostics.
    """
    # The recipe's env: exports come after the automatic ones, so a recipe value always wins.
    custom_env = _format_env_exports(env or {})
    save_env = sh_save_host_env(host_env) if host_env else ""
    gio_launch = _SH_GIO_LAUNCH_DESKTOP if host_env else ""
    # Relocated binaries contain `././` in place of `/usr`, so chdir to `$HERE/usr`
    # BEFORE the APPIMAGE_DEBUG_LOG branch so traced and normal launches behave alike.
    cd_usr = _sh_chdir_usr("$HERE") if (binpatch or chdir_usr) else ""
    return (
        '#!/bin/sh\n'
        'set -e\n'
        '# Resolve the mounted AppDir root even when invoked through a symlink.\n'
        'HERE="$(dirname "$(readlink -f "$0")")"\n'
        'export APPDIR="$HERE"\n'
        + save_env +
        '\n'
        + _SH_DROP_HOST_LD_PRELOAD +
        '\n'
        '# Locate bundled dynamic linker (x86_64, aarch64, i386, etc.)\n'
        + _SH_FIND_LOADER +
        'if [ -z "$LOADER" ]; then\n'
        '  echo "ERROR: Bundled ld-linux not found in AppDir" >&2\n'
        '  exit 1\n'
        'fi\n'
        '\n'
        '# Ordered search path passed to `ld-linux --library-path` (bundled libs win over host).\n'
        f'LIB_PATH="{bundled_lib_path("$HERE", extra_lib_dirs)}"\n'
        '\n'
        '# Prepend bundled bin/ and share/ dirs so child tools, icons, and schemas resolve locally.\n'
        'export PATH="$HERE/usr/bin:$HERE/usr/sbin:$HERE/usr/games:$HERE/bin:$HERE/sbin:$PATH"\n'
        'export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"\n'
        + _SH_NOFILE
        + _SH_GSETTINGS +
        '# gconv modules must match the bundled glibc version for iconv()/locale conversions.\n'
        'for _GCONV_DIR in "$HERE/usr/lib/gconv" "$HERE/usr/lib/x86_64-linux-gnu/gconv" "$HERE/usr/lib/aarch64-linux-gnu/gconv"; do\n'
        '  if [ -d "$_GCONV_DIR" ]; then\n'
        '    export GCONV_PATH="$_GCONV_DIR"\n'
        '    break\n'
        '  fi\n'
        'done\n'
        + _SH_PIXBUF_CACHE
        + _SH_PYTHON
        + _SH_PERL5LIB
        + _SH_STABLE_USR
        + _SH_GNUSTEP
        + _SH_GUILE
        + _SH_MATPLOTLIB
        + _SH_GI_TYPELIB
        + _SH_LIBHEIF
        + _SH_TCLLIBPATH
        + _SH_APP_DATA
        + gio_launch
        + custom_env +
        '\n'
        + _SH_PARSE_EXEC +
        '\n'
        'if [ -x "$HERE/$BIN_NAME" ]; then\n'
        '  TARGET_BIN="$HERE/$BIN_NAME"\n'
        'elif [ -x "$HERE/usr/bin/$BIN_NAME" ]; then\n'
        '  TARGET_BIN="$HERE/usr/bin/$BIN_NAME"\n'
        'else\n'
        '  TARGET_BIN="$(command -v "$BIN_NAME" || true)"\n'
        'fi\n'
        '\n'
        'if [ -z "$TARGET_BIN" ] || [ ! -x "$TARGET_BIN" ]; then\n'
        '  echo "ERROR: Could not locate executable \'$BIN_NAME\' in AppDir" >&2\n'
        '  exit 1\n'
        'fi\n'
        '\n'
        + _SH_GNUSTEP_APP_LOADER
        + _SH_SDL_WMCLASS
        + '\n'
        '# If the entrypoint is a `#!` script (Python, gjs, ...), execute it via the bundled\n'
        '# interpreter rather than passing a text file to ld-linux (which expects ELF).\n'
        '# The interpreter options on the #! line are kept (`#!/usr/bin/gjs -m` needs -m to\n'
        '# load ES modules), `env` and its own flags (`env -S`) are skipped, and an ELF\n'
        '# interpreter is started through the bundled loader: only python3 has a shim that\n'
        '# does this itself, so a bare `gjs` would otherwise run on the host glibc.\n'
        'SCRIPT_INTERP=""\n'
        'SCRIPT_ARGS=""\n'
        'SCRIPT_INTERP_ELF=""\n'
        'SCRIPT_HOST=""\n'
        'if [ "$(head -c 2 "$TARGET_BIN" 2>/dev/null)" = "#!" ]; then\n'
        '  _SHEBANG="$(head -n 1 "$TARGET_BIN" | sed \'s/^#![[:space:]]*//\')"\n'
        '  _INTERP_NAME="$(basename "$(echo "$_SHEBANG" | awk \'{i = 1; if ($1 ~ /\\/env$/) { i = 2; while (i < NF && $i ~ /^-/) i++ }; print $i}\')")"\n'
        '  if [ -n "$_INTERP_NAME" ] && [ -x "$HERE/usr/bin/$_INTERP_NAME" ]; then\n'
        '    SCRIPT_INTERP="$HERE/usr/bin/$_INTERP_NAME"\n'
        '    SCRIPT_ARGS="$(echo "$_SHEBANG" | awk \'{i = 1; if ($1 ~ /\\/env$/) { i = 2; while (i < NF && $i ~ /^-/) i++ }; s = ""; for (j = i + 1; j <= NF; j++) s = s (s == "" ? "" : " ") $j; print s}\')"\n'
        '    if [ "$(head -c 4 "$SCRIPT_INTERP" 2>/dev/null)" = "$(printf \'\\177ELF\')" ]; then\n'
        '      SCRIPT_INTERP_ELF=1\n'
        '    fi\n'
        '  else\n'
        # v1.1.13: a script whose interpreter is not bundled (a `#!/bin/sh` launcher, the
        # host's shell) is started directly by the kernel; ld-linux would refuse the text
        # file ("invalid ELF header": GPU-Viewer). Its commands find the bundled programs
        # through PATH.
        '    SCRIPT_HOST=1\n'
        '  fi\n'
        'fi\n'
        '\n'
        + cd_usr +
        '# Optional runtime tracing: set APPIMAGE_DEBUG_LOG=/tmp/app.log when diagnosing launches.\n'
        'if [ -n "${APPIMAGE_DEBUG_LOG:-}" ]; then\n'
        '  {\n'
        '    echo "=== AppImage runtime debug ($(date -u \'+%Y-%m-%d %H:%M:%S UTC\')) ==="\n'
        '    echo "HERE=$HERE"\n'
        '    echo "LOADER=$LOADER"\n'
        '    echo "LIB_PATH=$LIB_PATH"\n'
        '    echo "TARGET_BIN=$TARGET_BIN"\n'
        '    echo "SCRIPT_INTERP=$SCRIPT_INTERP $SCRIPT_ARGS"\n'
        '    echo "BIN_ARGS=$BIN_ARGS"\n'
        '    echo "ARGS=$*"\n'
        # v1.0.61 (sharun's SHARUN_PRINTENV): the whole environment the app starts with,
        # sorted, after AppRun's changes; the log is a local file the user asked for.
        '    echo "--- environment ---"\n'
        '    env | LC_ALL=C sort\n'
        '    echo "=========================================================="\n'
        '  } >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        '  if [ -n "$SCRIPT_INTERP_ELF" ]; then\n'
        '    exec "$LOADER" --library-path "$LIB_PATH" "$SCRIPT_INTERP" $SCRIPT_ARGS "$TARGET_BIN" $BIN_ARGS "$@" >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        '  fi\n'
        '  if [ -n "$SCRIPT_INTERP" ]; then\n'
        '    exec "$SCRIPT_INTERP" $SCRIPT_ARGS "$TARGET_BIN" $BIN_ARGS "$@" >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        '  fi\n'
        '  if [ -n "$SCRIPT_HOST" ]; then\n'
        '    exec "$TARGET_BIN" $BIN_ARGS "$@" >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        '  fi\n'
        '  exec "$LOADER" --library-path "$LIB_PATH" "$TARGET_BIN" $BIN_ARGS "$@" >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        'fi\n'
        '\n'
        '# $BIN_ARGS and $SCRIPT_ARGS are intentionally unquoted so they split into words.\n'
        'if [ -n "$SCRIPT_INTERP_ELF" ]; then\n'
        '  exec "$LOADER" --library-path "$LIB_PATH" "$SCRIPT_INTERP" $SCRIPT_ARGS "$TARGET_BIN" $BIN_ARGS "$@"\n'
        'fi\n'
        'if [ -n "$SCRIPT_INTERP" ]; then\n'
        '  exec "$SCRIPT_INTERP" $SCRIPT_ARGS "$TARGET_BIN" $BIN_ARGS "$@"\n'
        'fi\n'
        'if [ -n "$SCRIPT_HOST" ]; then\n'
        '  exec "$TARGET_BIN" $BIN_ARGS "$@"\n'
        'fi\n'
        '\n'
        'exec "$LOADER" --library-path "$LIB_PATH" "$TARGET_BIN" $BIN_ARGS "$@"\n'
    )


def _join_dirs(var_ref: str, rel_dirs: Sequence[str]) -> str:
    """Join AppDir-relative dirs into a colon-separated `"${HERE}"/dir/` shell list."""
    return ":".join(f'"{var_ref}"/{d}/' for d in rel_dirs)


# Library dirs searched by the legacy union AppRun (kept identical to pkg2appimage).
_UNION_LIB_DIRS = (
    "usr/lib", "usr/lib/i386-linux-gnu", "usr/lib/x86_64-linux-gnu", "usr/lib/aarch64-linux-gnu",
    "usr/lib32", "usr/lib64", "lib", "lib/i386-linux-gnu", "lib/x86_64-linux-gnu",
    "lib/aarch64-linux-gnu", "lib32", "lib64",
)
# Qt4/Qt5 plugin dirs searched by the legacy union AppRun.
_UNION_QT_PLUGIN_DIRS = tuple(
    f"{base}/{qt}/plugins"
    for qt in ("qt4", "qt5")
    for base in ("usr/lib", "usr/lib/i386-linux-gnu", "usr/lib/x86_64-linux-gnu",
                 "usr/lib/aarch64-linux-gnu", "usr/lib32", "usr/lib64")
)


def render_union_apprun(
    env: Optional[Dict[str, str]] = None,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    binpatch: bool = False,
    chdir_usr: bool = False,
    host_env: Optional[Sequence[str]] = None,
) -> str:
    """Render the POSIX `/bin/sh` AppRun for legacy `union: true` (`libunionpreload.so`).

    Inherited path variables are appended with `${VAR:+:$VAR}` so an unset host
    variable never produces a trailing empty entry (which `ld.so` would treat as
    the current working directory, allowing library hijacking from `$PWD`).
    """
    custom_env = _format_env_exports(env or {})
    save_env = sh_save_host_env(host_env) if host_env else ""
    gio_launch = _SH_GIO_LAUNCH_DESKTOP if host_env else ""
    binpatch_cd = _sh_chdir_usr("${HERE}") if (binpatch or chdir_usr) else ""
    # The union AppRun keeps pkg2appimage's layout and quoting ("${HERE}"/dir/) so old recipes
    # behave as before.
    lib_path = _join_dirs("${HERE}", _UNION_LIB_DIRS) + _format_extra_lib_suffix(extra_lib_dirs, "${HERE}")
    qt_path = _join_dirs("${HERE}", _UNION_QT_PLUGIN_DIRS)
    return (
        '#!/bin/sh\n'
        'HERE="$(dirname "$(readlink -f "${0}")")"\n'
        'export APPDIR="${HERE}"\n'
        + save_env +
        'export UNION_PRELOAD="${HERE}"\n'
        'export LD_PRELOAD="${HERE}/libunionpreload.so"\n'
        'export PATH="${HERE}"/usr/bin/:"${HERE}"/usr/sbin/:"${HERE}"/usr/games/:"${HERE}"/bin/:"${HERE}"/sbin/:"${PATH}"\n'
        f'export LD_LIBRARY_PATH={lib_path}"${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        'export PYTHONPATH="${HERE}/usr/lib/python3/dist-packages:${HERE}/usr/share/pyshared${PYTHONPATH:+:$PYTHONPATH}"\n'
        'export PYTHONHOME="${HERE}/usr"\n'
        'export PYTHONDONTWRITEBYTECODE=1\n'
        'export XDG_DATA_DIRS="${HERE}"/usr/share/:"${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"\n'
        'export PERLLIB="${HERE}"/usr/share/perl5/:"${HERE}"/usr/lib/perl5/"${PERLLIB:+:$PERLLIB}"\n'
        'export GSETTINGS_SCHEMA_DIR="${HERE}"/usr/share/glib-2.0/schemas/"${GSETTINGS_SCHEMA_DIR:+:$GSETTINGS_SCHEMA_DIR}"\n'
        + _SH_GI_TYPELIB +
        f'export QT_PLUGIN_PATH={qt_path}"${{QT_PLUGIN_PATH:+:$QT_PLUGIN_PATH}}"\n'
        + gio_launch
        + custom_env +
        'EXEC=$(grep -e \'^Exec=.*\' "${HERE}"/*.desktop | head -n 1 | cut -d "=" -f 2- | sed -e \'s|%.||g\')\n'
        + binpatch_cd +
        '# ${EXEC} is intentionally unquoted so the program and its fixed arguments split.\n'
        'exec ${EXEC} "$@"\n'
    )


# Materialize a writable gdk-pixbuf loaders.cache with absolute mount paths (bundle_libc,
# and native AppDirs since v1.1.6): the build writes AppDir-relative paths into the bundled
# loaders.cache, and this copy points them at the mount.
_SH_PIXBUF_CACHE = (
    '# Materialize a writable gdk-pixbuf loaders.cache with absolute mount paths.\n'
    'if [ -z "${GDK_PIXBUF_MODULE_FILE:-}" ] && [ -d "$HERE/usr/lib" ]; then\n'
    '  _PIXBUF_CACHE="$(find "$HERE/usr/lib" -maxdepth 4 -name \'loaders.cache\' 2>/dev/null | head -n 1)"\n'
    '  if [ -n "$_PIXBUF_CACHE" ] && [ -s "$_PIXBUF_CACHE" ]; then\n'
    '    _RT_DIR="${XDG_RUNTIME_DIR:-/tmp}"\n'
    '    # Remove copies left by earlier launches: each is named after the PID of the\n'
    '    # app that used it (exec keeps the PID), so a dead PID means a stale file.\n'
    '    for _OLD in "$_RT_DIR"/appimage-pixbuf-loaders-*.cache; do\n'
    '      [ -f "$_OLD" ] || continue\n'
    '      _OLD_PID="${_OLD##*-}"\n'
    '      _OLD_PID="${_OLD_PID%.cache}"\n'
    '      if ! kill -0 "$_OLD_PID" 2>/dev/null; then rm -f "$_OLD" 2>/dev/null || true; fi\n'
    '    done\n'
    '    _RT_CACHE="$_RT_DIR/appimage-pixbuf-loaders-$$.cache"\n'
    '    if sed "s|\\"usr/|\\"$HERE/usr/|g; s|\\"\\./lib/|\\"$HERE/usr/lib/|g" "$_PIXBUF_CACHE" > "$_RT_CACHE" 2>/dev/null; then\n'
    '      export GDK_PIXBUF_MODULE_FILE="$_RT_CACHE"\n'
    '    else\n'
    '      export GDK_PIXBUF_MODULE_FILE="$_PIXBUF_CACHE"\n'
    '    fi\n'
    '  fi\n'
    'fi\n'
)

def render_native_apprun(
    env: Optional[Dict[str, str]] = None,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    binpatch: bool = False,
    chdir_usr: bool = False,
    host_env: Optional[Sequence[str]] = None,
) -> str:
    """Render a lightweight POSIX `/bin/sh` AppRun for native recipes (no bundled libc).

    Used when a non-`bundle_libc` recipe specifies `env:`, `binpatch: true`,
    `chdir_usr:`/`binpatch_files:`, or has auto-detected private shared-library dirs.
    """
    custom_env = _format_env_exports(env or {})
    save_env = sh_save_host_env(host_env) if host_env else ""
    gio_launch = _SH_GIO_LAUNCH_DESKTOP if host_env else ""
    # When `binpatch: true` rewrites `/usr` -> `././` on native builds, gdk-pixbuf's
    # compiled path may miss the host's loaders.cache unless pointed to it explicitly.
    binpatch_pixbuf = (
        'if [ -z "${GDK_PIXBUF_MODULE_FILE:-}" ]; then\n'
        '  for _HOST_PIXBUF in \\\n'
        '    /usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders.cache \\\n'
        '    /usr/lib/aarch64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders.cache; do\n'
        '    if [ -f "$_HOST_PIXBUF" ]; then\n'
        '      export GDK_PIXBUF_MODULE_FILE="$_HOST_PIXBUF"\n'
        '      break\n'
        '    fi\n'
        '  done\n'
        'fi\n'
        if binpatch
        else ""
    )
    # Unlike the bundle_libc AppRun, the native one execs the program directly: the kernel uses
    # the host loader, and LD_LIBRARY_PATH points it at the bundled libraries.
    binpatch_cd = _sh_chdir_usr("$HERE") if (binpatch or chdir_usr) else ""
    return (
        '#!/bin/sh\n'
        'set -e\n'
        'HERE="$(dirname "$(readlink -f "$0")")"\n'
        'export APPDIR="$HERE"\n'
        + save_env +
        f'export LD_LIBRARY_PATH="$HERE/usr/lib:$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu{_format_extra_lib_suffix(extra_lib_dirs, "$HERE")}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        # usr/games too (v1.1.3): Wesnoth's wesnoth-1.18 lives there, and the upstream
        # AppRun and the bundle_libc AppRun already list it.
        'export PATH="$HERE/usr/bin:$HERE/usr/sbin:$HERE/usr/games:$PATH"\n'
        'export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"\n'
        + _SH_NOFILE
        + _SH_GSETTINGS
        + _SH_PYTHON
        + _SH_PERL5LIB
        + _SH_STABLE_USR
        + _SH_GNUSTEP
        + _SH_GUILE
        + _SH_MATPLOTLIB
        + _SH_GI_TYPELIB
        + _SH_LIBHEIF
        + _SH_TCLLIBPATH
        + _SH_APP_DATA
        + _SH_PIXBUF_CACHE
        + binpatch_pixbuf
        + gio_launch
        + custom_env
        + '\n'
        + _SH_PARSE_EXEC +
        'if [ -x "$HERE/$BIN_NAME" ]; then\n'
        '  TARGET_BIN="$HERE/$BIN_NAME"\n'
        'elif [ -x "$HERE/usr/bin/$BIN_NAME" ]; then\n'
        '  TARGET_BIN="$HERE/usr/bin/$BIN_NAME"\n'
        'else\n'
        '  TARGET_BIN="$BIN_NAME"\n'
        'fi\n'
        + _SH_PERL_SCRIPT
        + binpatch_cd +
        'exec "$TARGET_BIN" $BIN_ARGS "$@"\n'
    )


def bundled_gi_typelib_dirs(appdir: Path) -> List[str]:
    """Return the AppDir-relative typelib dirs that AppRun's GI_TYPELIB_PATH would list."""
    found: List[str] = []
    # The same three locations, in the same order, as the _SH_GI_TYPELIB shell loop.
    patterns = ("usr/lib/*-linux-gnu/girepository-1.0", "usr/lib/girepository-1.0",
                "usr/lib/*-linux-gnu/*/girepository-1.0")
    for pattern in patterns:
        for path in sorted(appdir.glob(pattern)):
            if path.is_dir() and any(path.glob("*.typelib")):
                found.append(path.relative_to(appdir).as_posix())
    return found



# ---------------------------------------------------------------------------
# Bundled D-Bus services the host's session bus cannot start (v1.1.19).
#
# The session bus activates a service from the `.service` files in the host's
# /usr/share/dbus-1/services only, so a bundled one is never started: GNOME Notes
# stopped with "Cannot connect to D-Bus service org.gnome.evolution.dataserver.Sources5"
# (evolution-data-server is bundled) and GNOME Terminal with "The name
# org.gnome.Terminal was not provided by any .service files" (its server is bundled).
# AppRun now starts each bundled service whose name the bus neither has nor can
# activate, waits up to 3 s for it, and stops it again when the app exits. A service
# that runs the app's own program (a DBusActivatable app's `--gapplication-service`)
# is left out: that is the app itself.
# ---------------------------------------------------------------------------

# Services never started this way: desktop-wide daemons whose side effects reach past
# the app (a file indexer crawling $HOME, a second keyring or secret store, portals,
# KDE's kded, accessibility, GVFS, proxy and search-provider helpers). The app does
# without them, as it would on a host that lacks them.
_DBUS_SERVICE_SKIP_RE = re.compile(
    r"^(org\.freedesktop\.(LocalSearch3|Tracker3|portal|impl\.portal|secrets)\b"
    r"|org\.gnome\.keyring\b|org\.kde\.kded\d*$|org\.a11y\.|org\.gtk\.vfs\."
    r"|org\.gtk\.GLib\.PACRunner$|.*\.SearchProvider\d*$"
    # Desktop settings stores, wallets and the sound server belong to the host session.
    r"|ca\.desrt\.dconf$|org\.xfce\.Xfconf$|org\.kde\.kwalletd\d*$|org\.jackaudio\.)")


def bundled_dbus_services(appdir: Path) -> List[Tuple[str, str]]:
    """(bus name, AppDir-relative command) for each bundled session service to start."""
    services = appdir / "usr/share/dbus-1/services"
    if not services.is_dir():
        return []
    own_ids: Set[str] = set()
    own_progs: Set[str] = set()
    for desk in list(appdir.glob("*.desktop")) + list((appdir / "usr/share/applications").glob("**/*.desktop")):
        own_ids.add(desk.name[:-len(".desktop")])
        try:
            text = desk.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"^Exec=\s*(\S+)", text, re.MULTILINE)
        if m:
            own_progs.add(os.path.basename(m.group(1).strip('"')))
    out: List[Tuple[str, str]] = []
    for svc in sorted(services.glob("*.service")):
        try:
            text = svc.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = re.search(r"^Name=\s*(\S+)", text, re.MULTILINE)
        exe = re.search(r"^Exec=\s*(.+)$", text, re.MULTILINE)
        if not name or not exe or _DBUS_SERVICE_SKIP_RE.match(name.group(1)):
            continue
        words = exe.group(1).split()
        prog = words[0]
        if not prog.startswith("/") or os.path.basename(prog) in own_progs:
            continue
        if not (appdir / prog.lstrip("/")).is_file():
            continue
        if not _ENV_NAME_RE.match(name.group(1).replace(".", "_").replace("-", "_")):
            continue
        if any(not re.match(r"^[A-Za-z0-9_./=:,+-]+$", w) for w in words):
            continue
        # The app's own server (GNOME Terminal's org.gnome.Terminal, named like its
        # .desktop file) outlives the client that asked for it and quits by itself, so it
        # is not stopped with the app: marked by a leading "+".
        keep = "+" if name.group(1) in own_ids else ""
        out.append((keep + name.group(1), " ".join([prog.lstrip("/")] + words[1:])))
    return out


def sh_start_dbus_services(services: List[Tuple[str, str]]) -> str:
    """AppRun snippet starting `bundled_dbus_services` the host bus lacks."""
    if not services:
        return ""
    items = " ".join(f"'{n}|{c}'" for n, c in services)
    return (
        "# Bundled D-Bus services the host's session bus cannot start (v1.1.19).\n"
        'if [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] && command -v dbus-send >/dev/null 2>&1; then\n'
        "  _db_names() {\n"
        "    for _DBM in ListNames ListActivatableNames; do\n"
        "      dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus "
        "org.freedesktop.DBus.$_DBM 2>/dev/null || true\n"
        "    done\n"
        "  }\n"
        '  _DB_KNOWN="$(_db_names)"\n'
        '  _DB_PIDS=""\n'
        '  _DB_WAIT=""\n'
        f"  for _DB in {items}; do\n"
        '    _DB_NAME="${_DB%%|*}"; _DB_KEEP=""\n'
        '    case "$_DB_NAME" in +*) _DB_NAME="${_DB_NAME#+}"; _DB_KEEP=1 ;; esac\n'
        '    case "$_DB_KNOWN" in *"\\"$_DB_NAME\\""*) continue ;; esac\n'
        '    ( cd "$HERE/usr" && exec "$HERE"/${_DB#*|} ) >/dev/null 2>&1 &\n'
        '    [ -n "$_DB_KEEP" ] || _DB_PIDS="$_DB_PIDS $!"\n'
        '    _DB_WAIT="$_DB_WAIT $_DB_NAME"\n'
        "  done\n"
        '  if [ -n "$_DB_WAIT" ]; then\n'
        "    _DB_I=0\n"
        "    while [ $_DB_I -lt 30 ]; do\n"
        '      _DB_KNOWN="$(_db_names)"; _DB_MISSING=""\n'
        '      for _DB_NAME in $_DB_WAIT; do\n'
        '        case "$_DB_KNOWN" in *"\\"$_DB_NAME\\""*) ;; *) _DB_MISSING=1 ;; esac\n'
        "      done\n"
        '      [ -z "$_DB_MISSING" ] && break\n'
        "      sleep 0.1; _DB_I=$((_DB_I + 1))\n"
        "    done\n"
        "    # Stop them when the app (this process, after exec) exits.\n"
        '    _DB_APP=$$\n'
        '    [ -z "$_DB_PIDS" ] || ( trap "" HUP; while kill -0 "$_DB_APP" 2>/dev/null; do sleep 2; done; '
        'kill $_DB_PIDS ) >/dev/null 2>&1 &\n'
        "  fi\n"
        "  unset _DB _DB_NAME _DB_KEEP _DB_KNOWN _DB_WAIT _DB_MISSING _DB_I _DBM\n"
        "fi\n"
    )

def write_apprun(
    appdir: Path,
    bundle_libc: bool,
    union: bool,
    arch: str,
    env: Optional[Dict[str, str]] = None,
    cache_dir: Optional[Path] = None,  # unused since v1.1.6 (no upstream AppRun download)
    binpatch: bool = False,
    chdir_usr: bool = False,
    restore_host_env: bool = True,
) -> None:
    """Create the appropriate executable `AppRun` inside `appdir`.

    With `restore_host_env` (default) a generated AppRun saves the host's values of
    the variables it changes, for the host programs the app opens (see
    `install_host_env_helpers`).

    Mode precedence: `union` > `bundle_libc` > generated native script. Since v1.1.6 the
    upstream `AppRun-<arch>` binary is no longer used: it always changed into `usr/`.
    """
    dest = appdir / "AppRun"
    # Private lib dirs are detected here and written into the script. AppRun is written
    # before the recipe's script: runs; the shims are written after it and re-scan.
    extra_lib_dirs = detect_private_lib_dirs(appdir)
    if extra_lib_dirs:
        log.info("Detected private library dir(s): %s", ", ".join(extra_lib_dirs))

    # The upstream AppRun binary sets no GI_TYPELIB_PATH, so a PyGObject/GJS app whose
    # typelibs are bundled fails with "Namespace Gtk not available" (v1.0.50, native
    # Pdfarranger on trixie). Such AppDirs get the generated native script instead.
    gi_dirs = bundled_gi_typelib_dirs(appdir)
    host_env = host_env_var_names(env) if restore_host_env else None

    if union:
        script = render_union_apprun(env, extra_lib_dirs=extra_lib_dirs, binpatch=binpatch, chdir_usr=chdir_usr,
                                     host_env=host_env)
        label = "union AppRun"
    elif bundle_libc:
        script = render_libc_apprun(env, extra_lib_dirs=extra_lib_dirs, binpatch=binpatch, chdir_usr=chdir_usr,
                                     host_env=host_env)
        label = "loader-aware bundle_libc AppRun"
    else:
        # Every native AppDir gets the generated script (v1.1.6). Up to v1.1.5 a minimal
        # recipe (no env:, binpatch, private lib dirs or typelibs) got the upstream AppRun
        # binary, which always changes into AppDir/usr: `nvim notes.txt` opened an empty
        # AppDir/usr/notes.txt. The script only changes folder when chdir_usr asks for it.
        if gi_dirs and not (env or extra_lib_dirs or binpatch or chdir_usr):
            log.info("Bundled GObject typelibs (%s): the native AppRun sets GI_TYPELIB_PATH",
                     ", ".join(gi_dirs))
        script = render_native_apprun(env, extra_lib_dirs=extra_lib_dirs, binpatch=binpatch, chdir_usr=chdir_usr,
                                     host_env=host_env)
        label = "native POSIX /bin/sh AppRun"
    if script is not None and (binpatch or chdir_usr):
        label += " (cd $HERE/usr)"
    services = bundled_dbus_services(appdir)
    if script is not None and services:
        anchor = _SH_PARSE_EXEC if _SH_PARSE_EXEC in script else "EXEC=$(grep"
        if anchor in script:
            script = script.replace(anchor, sh_start_dbus_services(services) + anchor, 1)
            log.info("AppRun starts bundled D-Bus service(s) the host's session bus cannot: %s",
                     ", ".join(n.lstrip("+") for n, _ in services))

    dest.write_text(script, encoding="utf-8")
    os.chmod(dest, 0o755)
    log.info("Generated %s", label)
