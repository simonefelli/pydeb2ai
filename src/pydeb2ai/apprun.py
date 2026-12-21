"""POSIX /bin/sh AppRun generators for pydeb2ai.

Generates shell-validated, zero-Python-dependency AppRun scripts covering four modes:
  1. bundle_libc: true  -> loader-aware `ld-linux --library-path` AppRun
  2. union: true        -> legacy `libunionpreload.so` AppRun (with GI_TYPELIB_PATH + PYTHONPATH)
  3. native (with env:) -> direct `LD_LIBRARY_PATH` POSIX /bin/sh AppRun
  4. standard default   -> cached upstream `AppRun-<arch>` binary

All generated shell scripts are tested against `/bin/sh -n` in `tests/test_apprun.py`.
"""

import logging
import os
from pathlib import Path
import re
from typing import Dict, List, Optional, Sequence

from .apt import download_file

log = logging.getLogger("pydeb2ai.apprun")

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
    library bases that directly contain `lib*.so*` files, excluding known plugin dirs.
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
            has_so = False
            try:
                for entry in child.iterdir():
                    if _PRIVATE_SO_RE.match(entry.name) and (entry.is_file() or entry.is_symlink()):
                        has_so = True
                        break
            except OSError:
                continue
            if has_so and rel not in seen:
                seen.add(rel)
                found.append(rel)
    return found


def _format_extra_lib_suffix(extra_lib_dirs: Optional[Sequence[str]], var_ref: str = "$HERE") -> str:
    """Format detected private library directories as `:$HERE/...` shell path suffixes."""
    if not extra_lib_dirs:
        return ""
    return "".join(f":{var_ref}/{d.lstrip('/')}" for d in extra_lib_dirs)


def _format_env_exports(env: Dict[str, str]) -> str:
    """Format recipe `env:` entries into POSIX `/bin/sh` `export` lines."""
    if not env:
        return ""
    lines = ["# Recipe custom environment variables"]
    for key, val in env.items():
        # Escape embedded double quotes so shell expansion of `$HERE` still works safely.
        escaped = val.replace('"', '\\"')
        lines.append(f'export {key}="{escaped}"')
    return "\n".join(lines) + "\n"


def render_libc_apprun(
    env: Optional[Dict[str, str]] = None,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    binpatch: bool = False,
) -> str:
    """Render the loader-aware POSIX `/bin/sh` AppRun for `bundle_libc: true`.

    Key runtime behaviors:
      - Locates the bundled `ld-linux*.so.*` dynamic linker inside the mounted AppDir.
      - Rewrites relative `gdk-pixbuf` `loaders.cache` into `${XDG_RUNTIME_DIR:-/tmp}`
        so read-only SquashFS/DwarFS mounts work at any mount path.
      - Configures `GCONV_PATH`, `GSETTINGS_SCHEMA_DIR`, `PYTHONHOME`/`PYTHONPATH`,
        `GI_TYPELIB_PATH`, and `LIBHEIF_PLUGIN_PATH` when present.
      - Detects `#!` script entrypoints and runs them with the bundled interpreter
        (which is itself wrapped by `install_python3_libc_shim` when Python is bundled).
      - Honors `APPIMAGE_DEBUG_LOG=/path/to/log` to capture launch diagnostics.
    """
    custom_env = _format_env_exports(env or {})
    # Under binpatch: true, binaries contain `././` in place of `/usr`, so chdir to `$HERE/usr`.
    binpatch_cd = 'cd "$HERE/usr"\n' if binpatch else ""
    return (
        '#!/bin/sh\n'
        'set -e\n'
        '# Resolve the mounted AppDir root even when invoked through a symlink.\n'
        'HERE="$(dirname "$(readlink -f "$0")")"\n'
        'export APPDIR="$HERE"\n'
        '\n'
        '# Locate bundled dynamic linker (x86_64, aarch64, i386, etc.)\n'
        'LOADER="$(find "$HERE" -maxdepth 4 -name \'ld-linux*.so.*\' 2>/dev/null | head -n 1)"\n'
        'if [ -z "$LOADER" ]; then\n'
        '  echo "ERROR: Bundled ld-linux not found in AppDir" >&2\n'
        '  exit 1\n'
        'fi\n'
        '\n'
        '# Ordered search path passed to `ld-linux --library-path` (bundled libs win over host).\n'
        f'LIB_PATH="$HERE/lib:$HERE/lib64:$HERE/usr/lib:$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu:$HERE/lib/x86_64-linux-gnu:$HERE/lib/aarch64-linux-gnu:$HERE/lib/i386-linux-gnu{_format_extra_lib_suffix(extra_lib_dirs, "$HERE")}"\n'
        '\n'
        '# Prepend bundled bin/ and share/ dirs so child tools, icons, and schemas resolve locally.\n'
        'export PATH="$HERE/usr/bin:$HERE/usr/sbin:$HERE/usr/games:$HERE/bin:$HERE/sbin:$PATH"\n'
        'export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"\n'
        'if [ -d "$HERE/usr/share/glib-2.0/schemas" ]; then\n'
        '  export GSETTINGS_SCHEMA_DIR="$HERE/usr/share/glib-2.0/schemas:${GSETTINGS_SCHEMA_DIR:-}"\n'
        'fi\n'
        '# gconv modules must match the bundled glibc version for iconv()/locale conversions.\n'
        'if [ -d "$HERE/usr/lib/gconv" ]; then\n'
        '  export GCONV_PATH="$HERE/usr/lib/gconv"\n'
        'elif [ -d "$HERE/usr/lib/x86_64-linux-gnu/gconv" ]; then\n'
        '  export GCONV_PATH="$HERE/usr/lib/x86_64-linux-gnu/gconv"\n'
        'fi\n'
        '# Materialize a writable gdk-pixbuf loaders.cache with absolute mount paths.\n'
        'if [ -z "${GDK_PIXBUF_MODULE_FILE:-}" ] && [ -d "$HERE/usr/lib" ]; then\n'
        '  _PIXBUF_CACHE="$(find "$HERE/usr/lib" -maxdepth 4 -name \'loaders.cache\' 2>/dev/null | head -n 1)"\n'
        '  if [ -n "$_PIXBUF_CACHE" ] && [ -s "$_PIXBUF_CACHE" ]; then\n'
        '    _RT_CACHE="${XDG_RUNTIME_DIR:-/tmp}/appimage-pixbuf-loaders-$$.cache"\n'
        '    if sed "s|\\"usr/|\\"$HERE/usr/|g; s|\\"\\./lib/|\\"$HERE/usr/lib/|g" "$_PIXBUF_CACHE" > "$_RT_CACHE" 2>/dev/null; then\n'
        '      export GDK_PIXBUF_MODULE_FILE="$_RT_CACHE"\n'
        '    else\n'
        '      export GDK_PIXBUF_MODULE_FILE="$_PIXBUF_CACHE"\n'
        '    fi\n'
        '  fi\n'
        'fi\n'
        '# Keep bundled Python isolated from host site-packages and avoid writing .pyc files.\n'
        'if [ -d "$HERE/usr/lib/python3/dist-packages" ]; then\n'
        '  export PYTHONHOME="$HERE/usr"\n'
        '  export PYTHONPATH="$HERE/usr/lib/python3/dist-packages${PYTHONPATH:+:$PYTHONPATH}"\n'
        '  export PYTHONDONTWRITEBYTECODE=1\n'
        'fi\n'
        '# Aggregate GObject Introspection typelib directories for PyGObject / GTK apps.\n'
        '_GI_PATH=""\n'
        '[ -d "$HERE/usr/lib/x86_64-linux-gnu/girepository-1.0" ] && _GI_PATH="$HERE/usr/lib/x86_64-linux-gnu/girepository-1.0"\n'
        '[ -d "$HERE/usr/lib/aarch64-linux-gnu/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}$HERE/usr/lib/aarch64-linux-gnu/girepository-1.0"\n'
        '[ -d "$HERE/usr/lib/i386-linux-gnu/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}$HERE/usr/lib/i386-linux-gnu/girepository-1.0"\n'
        '[ -d "$HERE/usr/lib/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}$HERE/usr/lib/girepository-1.0"\n'
        '[ -n "$_GI_PATH" ] && export GI_TYPELIB_PATH="$_GI_PATH${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"\n'
        '# Point libheif at bundled codec plugins (AV1/HEVC/etc.) when present.\n'
        'if [ -z "${LIBHEIF_PLUGIN_PATH:-}" ]; then\n'
        '  if [ -d "$HERE/usr/lib/x86_64-linux-gnu/libheif/plugins" ]; then\n'
        '    export LIBHEIF_PLUGIN_PATH="$HERE/usr/lib/x86_64-linux-gnu/libheif/plugins"\n'
        '  elif [ -d "$HERE/usr/lib/aarch64-linux-gnu/libheif/plugins" ]; then\n'
        '    export LIBHEIF_PLUGIN_PATH="$HERE/usr/lib/aarch64-linux-gnu/libheif/plugins"\n'
        '  fi\n'
        'fi\n'
        + custom_env +
        '\n'
        '# Parse Exec= from the root .desktop file and strip field codes (%u, %F, etc.).\n'
        'EXEC_LINE="$(grep -e \'^Exec=.*\' "$HERE"/*.desktop | head -n 1 | cut -d \'=\' -f 2- | sed -e \'s|%.||g\')"\n'
        'BIN_NAME="$(echo "$EXEC_LINE" | awk \'{print $1}\')"\n'
        'BIN_ARGS="$(echo "$EXEC_LINE" | cut -s -d \' \' -f 2-)"\n'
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
        '# If the entrypoint is a `#!` script (e.g. Python), execute it via the bundled\n'
        '# interpreter rather than passing a text file to ld-linux (which expects ELF).\n'
        'SCRIPT_INTERP=""\n'
        'if [ "$(head -c 2 "$TARGET_BIN" 2>/dev/null)" = "#!" ]; then\n'
        '  _SHEBANG="$(head -n 1 "$TARGET_BIN" | sed \'s/^#![[:space:]]*//\')"\n'
        '  _INTERP_NAME="$(basename "$(echo "$_SHEBANG" | awk \'{print ($1 ~ /\\/env$/) ? $2 : $1}\')")"\n'
        '  if [ -n "$_INTERP_NAME" ] && [ -x "$HERE/usr/bin/$_INTERP_NAME" ]; then\n'
        '    SCRIPT_INTERP="$HERE/usr/bin/$_INTERP_NAME"\n'
        '  fi\n'
        'fi\n'
        '\n'
        '# Optional runtime tracing: set APPIMAGE_DEBUG_LOG=/tmp/app.log when diagnosing launches.\n'
        'if [ -n "${APPIMAGE_DEBUG_LOG:-}" ]; then\n'
        '  {\n'
        '    echo "=== AppImage runtime debug ($(date -u \'+%Y-%m-%d %H:%M:%S UTC\')) ==="\n'
        '    echo "HERE=$HERE"\n'
        '    echo "LOADER=$LOADER"\n'
        '    echo "LIB_PATH=$LIB_PATH"\n'
        '    echo "TARGET_BIN=$TARGET_BIN"\n'
        '    echo "SCRIPT_INTERP=$SCRIPT_INTERP"\n'
        '    echo "BIN_ARGS=$BIN_ARGS"\n'
        '    echo "ARGS=$*"\n'
        '    echo "=========================================================="\n'
        '  } >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        '  if [ -n "$SCRIPT_INTERP" ]; then\n'
        '    exec "$SCRIPT_INTERP" "$TARGET_BIN" $BIN_ARGS "$@" >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        '  fi\n'
        '  exec "$LOADER" --library-path "$LIB_PATH" "$TARGET_BIN" $BIN_ARGS "$@" >> "$APPIMAGE_DEBUG_LOG" 2>&1\n'
        'fi\n'
        '\n'
        + binpatch_cd +
        'if [ -n "$SCRIPT_INTERP" ]; then\n'
        '  exec "$SCRIPT_INTERP" "$TARGET_BIN" $BIN_ARGS "$@"\n'
        'fi\n'
        '\n'
        'exec "$LOADER" --library-path "$LIB_PATH" "$TARGET_BIN" $BIN_ARGS "$@"\n'
    )


def render_union_apprun(
    env: Optional[Dict[str, str]] = None,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    binpatch: bool = False,
) -> str:
    """Render the POSIX `/bin/sh` AppRun for legacy `union: true` (`libunionpreload.so`)."""
    custom_env = _format_env_exports(env or {})
    binpatch_cd = 'cd "${HERE}/usr"\n' if binpatch else ""
    return (
        '#!/bin/sh\n'
        'HERE="$(dirname "$(readlink -f "${0}")")"\n'
        'export APPDIR="${HERE}"\n'
        'export UNION_PRELOAD="${HERE}"\n'
        'export LD_PRELOAD="${HERE}/libunionpreload.so"\n'
        'export PATH="${HERE}"/usr/bin/:"${HERE}"/usr/sbin/:"${HERE}"/usr/games/:"${HERE}"/bin/:"${HERE}"/sbin/:"${PATH}"\n'
        f'export LD_LIBRARY_PATH="${{HERE}}"/usr/lib/:"${{HERE}}"/usr/lib/i386-linux-gnu/:"${{HERE}}"/usr/lib/x86_64-linux-gnu/:"${{HERE}}"/usr/lib/aarch64-linux-gnu/:"${{HERE}}"/usr/lib32/:"${{HERE}}"/usr/lib64/:"${{HERE}}"/lib/:"${{HERE}}"/lib/i386-linux-gnu/:"${{HERE}}"/lib/x86_64-linux-gnu/:"${{HERE}}"/lib/aarch64-linux-gnu/:"${{HERE}}"/lib32/:"${{HERE}}"/lib64/{_format_extra_lib_suffix(extra_lib_dirs, "${HERE}")}:"${{LD_LIBRARY_PATH}}"\n'
        'export PYTHONPATH="${HERE}/usr/lib/python3/dist-packages:${HERE}/usr/share/pyshared${PYTHONPATH:+:$PYTHONPATH}"\n'
        'export PYTHONHOME="${HERE}/usr"\n'
        'export PYTHONDONTWRITEBYTECODE=1\n'
        'export XDG_DATA_DIRS="${HERE}"/usr/share/:"${XDG_DATA_DIRS}"\n'
        'export PERLLIB="${HERE}"/usr/share/perl5/:"${HERE}"/usr/lib/perl5/:"${PERLLIB}"\n'
        'export GSETTINGS_SCHEMA_DIR="${HERE}"/usr/share/glib-2.0/schemas/:"${GSETTINGS_SCHEMA_DIR}"\n'
        '_GI_PATH=""\n'
        '[ -d "${HERE}/usr/lib/x86_64-linux-gnu/girepository-1.0" ] && _GI_PATH="${HERE}/usr/lib/x86_64-linux-gnu/girepository-1.0"\n'
        '[ -d "${HERE}/usr/lib/aarch64-linux-gnu/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}${HERE}/usr/lib/aarch64-linux-gnu/girepository-1.0"\n'
        '[ -d "${HERE}/usr/lib/i386-linux-gnu/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}${HERE}/usr/lib/i386-linux-gnu/girepository-1.0"\n'
        '[ -d "${HERE}/usr/lib/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}${HERE}/usr/lib/girepository-1.0"\n'
        '[ -n "$_GI_PATH" ] && export GI_TYPELIB_PATH="$_GI_PATH${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"\n'
        'export QT_PLUGIN_PATH="${HERE}"/usr/lib/qt4/plugins/:"${HERE}"/usr/lib/i386-linux-gnu/qt4/plugins/:"${HERE}"/usr/lib/x86_64-linux-gnu/qt4/plugins/:"${HERE}"/usr/lib/aarch64-linux-gnu/qt4/plugins/:"${HERE}"/usr/lib32/qt4/plugins/:"${HERE}"/usr/lib64/qt4/plugins/:"${HERE}"/usr/lib/qt5/plugins/:"${HERE}"/usr/lib/i386-linux-gnu/qt5/plugins/:"${HERE}"/usr/lib/x86_64-linux-gnu/qt5/plugins/:"${HERE}"/usr/lib/aarch64-linux-gnu/qt5/plugins/:"${HERE}"/usr/lib32/qt5/plugins/:"${HERE}"/usr/lib64/qt5/plugins/:"${QT_PLUGIN_PATH}"\n'
        + custom_env +
        'EXEC=$(grep -e \'^Exec=.*\' "${HERE}"/*.desktop | head -n 1 | cut -d "=" -f 2- | sed -e \'s|%.||g\')\n'
        + binpatch_cd +
        'exec ${EXEC} "$@"\n'
    )


def render_native_apprun(
    env: Optional[Dict[str, str]] = None,
    extra_lib_dirs: Optional[Sequence[str]] = None,
    binpatch: bool = False,
) -> str:
    """Render a lightweight POSIX `/bin/sh` AppRun for native recipes (no bundled libc).

    Used when a non-`bundle_libc` recipe specifies `env:`, `binpatch: true`, or has
    auto-detected private shared-library directories.
    """
    custom_env = _format_env_exports(env or {})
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
    binpatch_cd = 'cd "$HERE/usr"\n' if binpatch else ""
    return (
        '#!/bin/sh\n'
        'set -e\n'
        'HERE="$(dirname "$(readlink -f "$0")")"\n'
        'export APPDIR="$HERE"\n'
        f'export LD_LIBRARY_PATH="$HERE/usr/lib:$HERE/usr/lib/x86_64-linux-gnu:$HERE/usr/lib/aarch64-linux-gnu:$HERE/usr/lib/i386-linux-gnu{_format_extra_lib_suffix(extra_lib_dirs, "$HERE")}${{LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}}"\n'
        'export PATH="$HERE/usr/bin:$HERE/usr/sbin:$PATH"\n'
        'export XDG_DATA_DIRS="$HERE/usr/share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}"\n'
        'if [ -d "$HERE/usr/share/glib-2.0/schemas" ]; then\n'
        '  export GSETTINGS_SCHEMA_DIR="$HERE/usr/share/glib-2.0/schemas:${GSETTINGS_SCHEMA_DIR:-}"\n'
        'fi\n'
        'if [ -d "$HERE/usr/lib/python3/dist-packages" ]; then\n'
        '  export PYTHONHOME="$HERE/usr"\n'
        '  export PYTHONPATH="$HERE/usr/lib/python3/dist-packages${PYTHONPATH:+:$PYTHONPATH}"\n'
        '  export PYTHONDONTWRITEBYTECODE=1\n'
        'fi\n'
        '_GI_PATH=""\n'
        '[ -d "$HERE/usr/lib/x86_64-linux-gnu/girepository-1.0" ] && _GI_PATH="$HERE/usr/lib/x86_64-linux-gnu/girepository-1.0"\n'
        '[ -d "$HERE/usr/lib/aarch64-linux-gnu/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}$HERE/usr/lib/aarch64-linux-gnu/girepository-1.0"\n'
        '[ -d "$HERE/usr/lib/i386-linux-gnu/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}$HERE/usr/lib/i386-linux-gnu/girepository-1.0"\n'
        '[ -d "$HERE/usr/lib/girepository-1.0" ] && _GI_PATH="${_GI_PATH:+$_GI_PATH:}$HERE/usr/lib/girepository-1.0"\n'
        '[ -n "$_GI_PATH" ] && export GI_TYPELIB_PATH="$_GI_PATH${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"\n'
        'if [ -z "${LIBHEIF_PLUGIN_PATH:-}" ]; then\n'
        '  if [ -d "$HERE/usr/lib/x86_64-linux-gnu/libheif/plugins" ]; then\n'
        '    export LIBHEIF_PLUGIN_PATH="$HERE/usr/lib/x86_64-linux-gnu/libheif/plugins"\n'
        '  elif [ -d "$HERE/usr/lib/aarch64-linux-gnu/libheif/plugins" ]; then\n'
        '    export LIBHEIF_PLUGIN_PATH="$HERE/usr/lib/aarch64-linux-gnu/libheif/plugins"\n'
        '  fi\n'
        'fi\n'
        + binpatch_pixbuf
        + custom_env
        + '\n'
        'EXEC_LINE="$(grep -e \'^Exec=.*\' "$HERE"/*.desktop | head -n 1 | cut -d \'=\' -f 2- | sed -e \'s|%.||g\')"\n'
        'BIN_NAME="$(echo "$EXEC_LINE" | awk \'{print $1}\')"\n'
        'BIN_ARGS="$(echo "$EXEC_LINE" | cut -s -d \' \' -f 2-)"\n'
        'if [ -x "$HERE/$BIN_NAME" ]; then\n'
        '  TARGET_BIN="$HERE/$BIN_NAME"\n'
        'elif [ -x "$HERE/usr/bin/$BIN_NAME" ]; then\n'
        '  TARGET_BIN="$HERE/usr/bin/$BIN_NAME"\n'
        'else\n'
        '  TARGET_BIN="$BIN_NAME"\n'
        'fi\n'
        + binpatch_cd +
        'exec "$TARGET_BIN" $BIN_ARGS "$@"\n'
    )


def write_apprun(
    appdir: Path,
    bundle_libc: bool,
    union: bool,
    arch: str,
    env: Optional[Dict[str, str]] = None,
    cache_dir: Optional[Path] = None,
    binpatch: bool = False,
) -> None:
    """Create the appropriate executable `AppRun` inside `appdir`."""
    dest = appdir / "AppRun"
    extra_lib_dirs = detect_private_lib_dirs(appdir)
    if extra_lib_dirs:
        log.info("Detected private library dir(s): %s", ", ".join(extra_lib_dirs))
    if bundle_libc and not union:
        dest.write_text(
            render_libc_apprun(env, extra_lib_dirs=extra_lib_dirs, binpatch=binpatch),
            encoding="utf-8",
        )
        os.chmod(dest, 0o755)
        log.info("Generated loader-aware bundle_libc AppRun")
    elif union:
        dest.write_text(
            render_union_apprun(env, extra_lib_dirs=extra_lib_dirs, binpatch=binpatch),
            encoding="utf-8",
        )
        os.chmod(dest, 0o755)
        log.info("Generated union AppRun")
    elif env or extra_lib_dirs or binpatch:
        dest.write_text(
            render_native_apprun(env, extra_lib_dirs=extra_lib_dirs, binpatch=binpatch),
            encoding="utf-8",
        )
        os.chmod(dest, 0o755)
        suffix = " (binpatch: cd $HERE/usr)" if binpatch else ""
        log.info("Generated native POSIX /bin/sh AppRun%s", suffix)
    else:
        # Minimal native recipe with no env, binpatch, or private libs: use upstream AppRun binary.
        url = f"https://github.com/AppImage/AppImageKit/releases/download/continuous/AppRun-{arch}"
        cached = (cache_dir / f"AppRun-{arch}") if cache_dir else None
        if cached and cached.is_file() and cached.stat().st_size > 0:
            log.debug("Using cached AppRun: %s", cached)
            dest.write_bytes(cached.read_bytes())
        else:
            log.info("Downloading AppRun-%s ...", arch)
            download_file(url, dest)
            if cached:
                cached.parent.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(dest.read_bytes())
        os.chmod(dest, 0o755)
