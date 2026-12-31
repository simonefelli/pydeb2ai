"""Build reports: ELF dynamic-section parsing, host-provided libraries, package sizes.

Everything here only reads the finished AppDir and logs what it finds, so a report can
never change a build. The ELF reader understands just enough of the format (ELF32/64,
little/big endian) to answer two questions per file: does it have a program
interpreter (a dynamically linked executable), and which sonames does it list as
`DT_NEEDED`.
"""
import logging
import os
import re
import struct
import sys
import sysconfig
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

log = logging.getLogger(__name__)

# ELF constants (see elf.h): program header types (loadable segment, dynamic section,
# interpreter path) and the dynamic-section tags used below.
_PT_LOAD = 1
_PT_DYNAMIC = 2
_PT_INTERP = 3
_DT_NULL = 0
_DT_NEEDED = 1
_DT_STRTAB = 5
_DT_SONAME = 14
_DT_RPATH = 15
_DT_RUNPATH = 29

# glibc and its loader: bundled under bundle_libc and always on the host otherwise,
# so a "the host must provide libc.so.6" line would only be noise.
_GLIBC_SONAME_RE = re.compile(
    r"^(?:ld-linux[A-Za-z0-9_.-]*\.so\.[0-9]+|ld64\.so\.[0-9]+|"
    r"lib(?:c|m|dl|pthread|rt|util|resolv|anl|mvec|BrokenLocale|thread_db|nsl|"
    r"nss_[a-z]+|crypt|cidn)\.so\.[0-9.]+)$"
)


@dataclass
class ElfInfo:
    """What the dynamic section of one ELF file says."""

    has_interp: bool = False
    needed: List[str] = field(default_factory=list)
    soname: str = ""  # DT_SONAME of a library ("" when it has none)
    runpath: List[str] = field(default_factory=list)  # DT_RUNPATH/DT_RPATH entries (v1.1.25)


def read_elf_info(path: Path) -> Optional[ElfInfo]:
    """Return the interpreter flag, `DT_NEEDED` sonames and `DT_SONAME` of `path` (None if not ELF).

    Malformed or truncated files return what could be read so far instead of raising.
    """
    try:
        with open(path, "rb") as fh:
            ident = fh.read(16)
            if len(ident) < 16 or ident[:4] != b"\x7fELF":
                return None
            # e_ident[EI_CLASS]: 1 = ELF32, 2 = ELF64; e_ident[EI_DATA]: 1 = little endian, 2 =
            # big endian.
            is64 = ident[4] == 2
            end = "<" if ident[5] == 1 else ">"
            if is64:
                # The rest of the ELF64 header (64 bytes in all); e_phoff sits at byte 32 of the
                # file (16 of this slice), e_phentsize/e_phnum at bytes 54/56.
                hdr = fh.read(48)
                if len(hdr) < 48:
                    return ElfInfo()
                phoff = struct.unpack_from(end + "Q", hdr, 16)[0]
                phentsize, phnum = struct.unpack_from(end + "HH", hdr, 38)
            else:
                # The rest of the ELF32 header (52 bytes in all): e_phoff at byte 28,
                # e_phentsize/e_phnum at bytes 42/44.
                hdr = fh.read(36)
                if len(hdr) < 36:
                    return ElfInfo()
                phoff = struct.unpack_from(end + "I", hdr, 12)[0]
                phentsize, phnum = struct.unpack_from(end + "HH", hdr, 26)

            info = ElfInfo()
            loads: List[Tuple[int, int, int]] = []  # (vaddr, offset, filesz)
            dynamic: Optional[Tuple[int, int]] = None  # (offset, filesz)
            # Walk the program headers (capped so a corrupt count cannot loop for long).
            # PT_INTERP marks a dynamically linked executable, PT_LOAD segments map virtual
            # addresses to file offsets, PT_DYNAMIC locates the dynamic section.
            for i in range(min(phnum, 512)):
                fh.seek(phoff + i * phentsize)
                ph = fh.read(phentsize)
                if is64 and len(ph) >= 56:
                    p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz = struct.unpack_from(end + "IIQQQQ", ph, 0)
                elif not is64 and len(ph) >= 32:
                    p_type, p_offset, p_vaddr, _paddr, p_filesz = struct.unpack_from(end + "IIIII", ph, 0)
                else:
                    break
                if p_type == _PT_INTERP:
                    info.has_interp = True
                elif p_type == _PT_LOAD:
                    loads.append((p_vaddr, p_offset, p_filesz))
                elif p_type == _PT_DYNAMIC:
                    dynamic = (p_offset, p_filesz)
            if dynamic is None:
                return info

            fh.seek(dynamic[0])
            # The dynamic section is a table of (tag, value) pairs ending with DT_NULL.
            # DT_NEEDED values are offsets into the string table that DT_STRTAB points to.
            raw = fh.read(min(dynamic[1], 1 << 20))
            entry_fmt = end + ("qQ" if is64 else "iI")
            entry_size = struct.calcsize(entry_fmt)
            needed_offsets: List[int] = []
            soname_offset: Optional[int] = None
            runpath_offsets: List[int] = []
            strtab_vaddr: Optional[int] = None
            for pos in range(0, len(raw) - entry_size + 1, entry_size):
                tag, val = struct.unpack_from(entry_fmt, raw, pos)
                if tag == _DT_NULL:
                    break
                if tag == _DT_NEEDED:
                    needed_offsets.append(val)
                elif tag == _DT_STRTAB:
                    strtab_vaddr = val
                elif tag == _DT_SONAME:
                    soname_offset = val
                elif tag in (_DT_RPATH, _DT_RUNPATH):
                    runpath_offsets.append(val)
            if strtab_vaddr is None or (not needed_offsets and soname_offset is None and not runpath_offsets):
                return info
            # DT_STRTAB is a virtual address: map it to a file offset through PT_LOAD.
            strtab_off: Optional[int] = None
            for vaddr, offset, filesz in loads:
                if vaddr <= strtab_vaddr < vaddr + filesz:
                    strtab_off = offset + (strtab_vaddr - vaddr)
                    break
            if strtab_off is None:
                return info
            for name_off in needed_offsets:
                fh.seek(strtab_off + name_off)
                # Sonames are short; 256 bytes is plenty for one NUL-terminated name.
                name = fh.read(256).split(b"\0", 1)[0]
                if name:
                    info.needed.append(name.decode("ascii", "replace"))
            if soname_offset is not None:
                fh.seek(strtab_off + soname_offset)
                info.soname = fh.read(256).split(b"\0", 1)[0].decode("ascii", "replace")
            for rp_off in runpath_offsets:
                fh.seek(strtab_off + rp_off)
                value = fh.read(4096).split(b"\0", 1)[0].decode("ascii", "replace")
                info.runpath.extend(e for e in value.split(":") if e)
            return info
    except (OSError, struct.error):
        return None


def iter_elf_files(appdir: Path) -> Iterable[Tuple[Path, ElfInfo]]:
    """Yield every regular (non-symlink) ELF file in `appdir` with its ElfInfo."""
    for p in sorted(appdir.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        info = read_elf_info(p)
        if info is not None:
            yield p, info


@dataclass
class HostLibraryReport:
    """Sonames bundled programs need that are not in the AppDir."""

    # soname -> likely Debian package (or "" when no package in the index matches)
    host_provided: Dict[str, str] = field(default_factory=dict)
    # soname -> first AppDir-relative file that needs it
    missing: Dict[str, str] = field(default_factory=dict)
    # Same, for sonames only optional plugins need (`_OPTIONAL_PLUGIN_RE`, v1.0.47).
    optional_missing: Dict[str, str] = field(default_factory=dict)


# Plugins their library loads with dlopen() and simply skips when they fail to load,
# for features the bundled apps do not use: libcaca's OpenGL output driver needs
# libGLU and freeglut (Kdenlive v1.0.45 warned about both through MLT's libcaca).
_OPTIONAL_PLUGIN_RE = re.compile(r"/caca/libgl_plugin\.so")

# Libraries a bundled library opens with dlopen() and cannot work without, so they count
# as needed like DT_NEEDED ones (v1.1.3). libepoxy (GTK4's GL loader) aborts the app when
# it cannot open the GL/EGL/GLES library the context needs: HandBrake 1.9 died with
# SIGABRT on a trixie without libgles2, and the report never named it.
_DLOPEN_NEEDS = {
    "libepoxy.so.0": ("libEGL.so.1", "libGL.so.1", "libGLESv2.so.2"),
}


def host_library_report(
    appdir: Path,
    excluded_libs: Set[str],
    package_names: Optional[Set[str]] = None,
    excluded_debs: Optional[Set[str]] = None,
) -> HostLibraryReport:
    """Find libraries bundled ELF files need but the AppDir does not contain.

    A needed soname counts as present when any file or symlink in the AppDir has that
    name (private library dirs included). The rest are split into libraries left to
    the host on purpose (named in `data/excludelist`, or whose package is excluded by
    `data/excludedeblist` / the recipe's `exclude:`, e.g. `libcairo.so.2` from
    `libcairo2`), and libraries nothing provides (a real problem unless the host happens
    to have them). glibc is never reported. `package_names` (the APT index) turns
    sonames into likely package names.
    """
    # Names of every file and symlink in the AppDir. Matching by name alone is deliberate:
    # AppRun puts every bundled library dir on the search path.
    present = {p.name for p in appdir.rglob("*")}
    report = HostLibraryReport()
    for path, info in iter_elf_files(appdir):
        rel = path.relative_to(appdir).as_posix()
        # Needs of known optional plugins only get an INFO line (see _OPTIONAL_PLUGIN_RE).
        optional = bool(_OPTIONAL_PLUGIN_RE.search(rel))
        needed = list(info.needed) + list(_DLOPEN_NEEDS.get(info.soname or path.name, ()))
        for soname in needed:
            if soname in present or _GLIBC_SONAME_RE.match(soname):
                continue
            # Each soname is reported once, for the first file that needs it.
            if soname in report.host_provided or soname in report.missing:
                continue
            # Guess the package from the soname. The library is left to the host on purpose
            # when the soname is in data/excludelist or that package is excluded.
            pkg = soname_package(package_names or set(), soname)
            if soname in excluded_libs or (pkg and pkg in (excluded_debs or set())):
                report.host_provided[soname] = pkg
            elif optional:
                report.optional_missing.setdefault(soname, rel)
            else:
                # A regular file needs it too: a real problem, not an optional one.
                report.optional_missing.pop(soname, None)
                report.missing[soname] = rel
    # Python modules that open an excluded library with ctypes by name (python-usb1's
    # 'libusb-1.0.so.0', v1.1.17) need it from the host just the same, but name it in a
    # string, not in DT_NEEDED. SC Controller stopped with "cannot find a suitable
    # libusb-1.0" on a host without libusb-1.0-0, and the report had not named it.
    for py in _iter_python_files(appdir):
        try:
            text = py.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if ".so" not in text:
            continue
        for soname in _PY_SONAME_RE.findall(text):
            if soname in present or soname in report.host_provided or soname not in excluded_libs:
                continue
            report.host_provided[soname] = soname_package(package_names or set(), soname)
    return report


_PY_SONAME_RE = re.compile(r"""['"](lib[A-Za-z0-9_+.-]+?\.so(?:\.[0-9]+)+)['"]""")


def _iter_python_files(appdir: Path):
    """Python modules in the AppDir's usr/lib/python3* trees."""
    for base in sorted(appdir.glob("usr/lib/python3*")):
        if base.is_dir() and not base.is_symlink():
            yield from (p for p in base.rglob("*.py") if p.is_file() and not p.is_symlink())


# Libraries shipped in a package not named after them.
_SONAME_PACKAGE_ALIASES = {
    "libnssutil3.so": "libnss3", "libsmime3.so": "libnss3", "libssl3.so": "libnss3",
    "libnspr4.so": "libnspr4", "libplc4.so": "libnspr4", "libplds4.so": "libnspr4",
    "libz.so.1": "zlib1g",
    # glvnd's GLES libraries (v1.1.3, named for libepoxy).
    "libGLESv2.so.2": "libgles2", "libGLESv1_CM.so.1": "libgles1",
}


def soname_package(names: Set[str], soname: str) -> str:
    """Map `libfoo.so.N` to the Debian package named after it, if `names` has one.

    Debian names shared-library packages after the soname: `libOpenGL.so.0` ->
    `libopengl0`, `libfoo2.so.3` -> `libfoo2-3`, plus the `t64` suffix of the 64-bit
    time_t transition. Returns "" when no such package exists.
    """
    alias = _SONAME_PACKAGE_ALIASES.get(soname)
    if alias and alias in names:
        return alias
    # Group 1: the name before '.so' (non-greedy, so 'libfoo.so.1.2' gives 'libfoo'); group 2:
    # the major version, if any.
    m = re.fullmatch(r"(lib[A-Za-z0-9_.+-]+?)\.so(?:\.([0-9]+)(?:\.[0-9.]+)?)?", soname)
    if not m:
        return ""
    stem, major = m.group(1).lower().replace("_", "-"), m.group(2) or ""
    # An unversioned soname (NSS's `libnss3.so`) is named like its package.
    # Policy: when the library name ends in a digit, a hyphen separates it from the soname
    # version (libfoo2.so.3 -> libfoo2-3).
    sep = "-" if major and stem[-1].isdigit() else ""
    for cand in (f"{stem}{sep}{major}", f"{stem}{sep}{major}t64"):
        if cand in names:
            return cand
    return ""


def log_host_library_report(report: HostLibraryReport) -> None:
    """Log the report: INFO for host-provided libraries, WARNING for missing ones."""
    if report.host_provided:
        items = [f"{s} ({p})" if p else s for s, p in sorted(report.host_provided.items())]
        log.info("Host must provide %d excluded librar%s: %s",
                 len(items), "y" if len(items) == 1 else "ies", ", ".join(items))
    if report.missing:
        items = [f"{s} (needed by {f})" for s, f in sorted(report.missing.items())]
        log.warning("Needed but neither bundled nor left to the host by the exclude lists "
                    "(these files fail to load on hosts without them): %s", ", ".join(items))
    if report.optional_missing:
        items = [f"{s} (needed by {f})" for s, f in sorted(report.optional_missing.items())]
        log.info("Not bundled, needed only by optional plugins that are skipped when they "
                 "fail to load: %s", ", ".join(items))


# Programs here are on AppRun's PATH and wrapped by auto_wrap_bins.
_BIN_DIRS = ("usr/bin", "usr/sbin", "usr/games", "bin", "sbin")


def unwrapped_helpers(appdir: Path) -> List[str]:
    """Programs outside the bin dirs that would still start with the HOST loader.

    Under bundle_libc a dynamically linked program that the app starts by its full
    path (OBS's `obs-plugins/obs-ffmpeg/obs-ffmpeg-mux`, GIMP's plug-ins) bypasses
    AppRun, so the kernel runs it with the host's ld-linux and glibc and it fails
    ("libobs.so.30: cannot open shared object file") unless `wrap_bins:` lists it.
    Wrapped programs are shell scripts by now, and `.bin` backups lose their execute
    bit, so neither is reported. Libraries (`.so` in the name, glibc's libc.so.6 is
    executable) and glycin loaders (run through the bwrap shim) are skipped.
    """
    out: List[str] = []
    for path, info in iter_elf_files(appdir):
        # Skip static programs (no PT_INTERP: they need no loader), libraries and glycin
        # loaders.
        rel = path.relative_to(appdir).as_posix()
        if not info.has_interp or ".so" in path.name or "glycin-loaders" in path.parts:
            continue
        # Programs in the bin dirs are on AppRun's PATH and auto-wrapped; files at the AppDir
        # top level are AppRun itself and its companions.
        if any(rel.startswith(d + "/") for d in _BIN_DIRS) or "/" not in rel:
            continue
        try:
            # Not executable: a wrap_bins backup (.bin) or a data file that happens to be ELF.
            if not path.stat().st_mode & 0o111:
                continue
        except OSError:
            continue
        out.append(rel)
    return out


# Helpers only used while building: pydeb2ai writes the gdk-pixbuf loaders.cache itself, so the
# program never runs inside the AppImage.
_BUILD_TIME_TOOLS = frozenset({"gdk-pixbuf-query-loaders"})
# Named in a bundled library, but only started for features apps rarely use:
# libgstreamer starts gst-ptp-helper only for PTP network clocks (Blender's warning).
_RARELY_STARTED = frozenset({"gst-ptp-helper"})


def helpers_named_in_binaries(appdir: Path, helpers: Sequence[str]) -> List[str]:
    """The helpers whose file name appears as a string in another bundled ELF file.

    A program a library or the app names (`obs-ffmpeg-mux` in obs-ffmpeg.so,
    `ov511-decomp` in libv4lconvert) is one it likely starts by path; the rest
    (udev tools, glib's command-line tools) usually only came along with a package.
    """
    # One regular expression matching every helper name; longest first, so a name that is a
    # prefix of another (melt / melt-7) does not hide the longer match.
    names = sorted({Path(h).name for h in helpers}, key=len, reverse=True)
    if not names:
        return []
    pattern = re.compile(b"|".join(re.escape(n.encode()) for n in names))
    pattern16 = re.compile(b"|".join(re.escape(n.encode("utf-16-le")) for n in names))
    helper_set = set(helpers)
    seen: Set[str] = set()
    for path, _info in iter_elf_files(appdir):
        if path.relative_to(appdir).as_posix() in helper_set:
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        seen.update(m.group().decode() for m in pattern.finditer(data))
        # Qt code names them with QStringLiteral, stored as UTF-16 (v1.0.60: Purpose's
        # purposeprocess was missed).
        seen.update(m.group().decode("utf-16-le") for m in pattern16.finditer(data))
        # Stop early once every helper has been found.
        if len(seen) == len(names):
            break
    return [h for h in helpers if Path(h).name in seen]


def _shorten(items: Sequence[str], limit: int) -> str:
    """Comma-separated list for a log line, cut after `limit` items with an 'and N more'
    tail.
    """
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def named_helpers_to_wrap(appdir: Path, helpers: Sequence[str]) -> List[str]:
    """The unwrapped helpers another bundled file names, minus build-time tools
    (pydeb2ai writes the gdk-pixbuf loaders.cache itself) and rarely started ones."""
    return [h for h in helpers_named_in_binaries(appdir, helpers)
            if Path(h).name not in _BUILD_TIME_TOOLS and Path(h).name not in _RARELY_STARTED]


def log_unwrapped_helpers(appdir: Path, helpers: Sequence[str], limit: int = 12,
                          named_wrapped: bool = False) -> None:
    """Report unwrapped helper programs: WARNING for those another bundled file names
    (likely started by the app), INFO for the rest.

    `named_wrapped` (auto_wrap_bins, v1.0.47): the build has already wrapped every named
    helper, so whatever is left is reported at INFO without scanning the AppDir again.
    """
    if not helpers:
        return
    named = [] if named_wrapped else named_helpers_to_wrap(appdir, helpers)
    rest = [h for h in helpers if h not in named]
    if named:
        log.warning("%d program(s) outside the bin dirs are named in bundled binaries but would "
                    "start with the host's loader and glibc; add them to wrap_bins: (globs work): %s",
                    len(named), _shorten(named, limit))
    if rest:
        log.info("%d other program(s) outside the bin dirs are not wrapped (add to wrap_bins: "
                 "if the app runs them): %s", len(rest), _shorten(rest, limit))


def largest_debs(deb_paths: Sequence[Path], top: int = 10) -> List[Tuple[str, int]]:
    """Return the `top` biggest .deb files as (package name, size in bytes), largest first."""
    sized: List[Tuple[str, int]] = []
    for p in deb_paths:
        try:
            # .deb file names are <package>_<version>_<arch>.deb; the package name is the part
            # before the first underscore.
            sized.append((p.name.split("_", 1)[0], p.stat().st_size))
        except OSError:
            continue
    sized.sort(key=lambda item: (-item[1], item[0]))
    return sized[:top]


# --- Python modules the app's own scripts import -------------------------------------

# A real import statement, not prose in a docstring ("import it into the drawing"):
# `import a.b as c, d` with nothing else on the line but a comment, or `from a.b import`.
_PY_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_PY_DOTTED = _PY_NAME + r"(?:\." + _PY_NAME + r")*"
# Group 1: the indentation (empty = module-level import); group 2: the first module of `import
# a.b`; group 3: the module of `from a.b import`. Only the top-level package name is captured,
# since that is what a Debian package provides.
_PY_IMPORT_RE = re.compile(
    r"^([ \t]*)(?:import[ \t]+(" + _PY_NAME + r")(?:\." + _PY_NAME + r")*(?:[ \t]+as[ \t]+" + _PY_NAME + r")?"
    r"(?:[ \t]*,[ \t]*" + _PY_DOTTED + r"(?:[ \t]+as[ \t]+" + _PY_NAME + r")?)*[ \t]*(?:#.*)?$"
    r"|from[ \t]+(" + _PY_NAME + r")(?:\." + _PY_NAME + r")*[ \t]+import\b)",
    re.M,
)
# Import names whose Debian package is not python3-<name>.
_PY_MODULE_PACKAGES = {"PIL": "python3-pil", "yaml": "python3-yaml", "cv2": "python3-opencv",
                       "OpenImageIO": "python3-openimageio", "PyOpenColorIO": "python3-pyopencolorio"}


def python_module_package(module: str) -> str:
    """The Debian package that normally provides top-level Python module `module`."""
    return _PY_MODULE_PACKAGES.get(module, "python3-" + module.lower().replace("_", "-"))
def _stdlib_module_names() -> frozenset:
    """The running Python's standard library modules.

    Python 3.10+ lists them in `sys.stdlib_module_names`; on 3.9 (Debian 11) the names
    come from the stdlib directory and its `lib-dynload` (v1.0.65: before, 3.9 reported
    `os` & co. as missing Python modules).
    """
    names = getattr(sys, "stdlib_module_names", None)
    if names:
        return frozenset(names)
    found = set()
    stdlib = Path(sysconfig.get_paths().get("stdlib", ""))
    for directory in (stdlib, stdlib / "lib-dynload"):
        if not directory.is_dir():
            continue
        for entry in directory.iterdir():
            name = entry.name.split(".", 1)[0]
            if entry.is_dir() and entry.name not in ("site-packages", "dist-packages", "lib-dynload") \
                    and (entry / "__init__.py").is_file():
                found.add(entry.name)
            elif entry.suffix in (".py", ".so") and name.isidentifier():
                found.add(name)
    return frozenset(found)


# Modules that never need a package: the running Python's standard library and its built-in
# modules.
_PY_STDLIB = _stdlib_module_names() | frozenset(sys.builtin_module_names) | {"__future__"}
# Directories whose files are tests; their imports (pytest, mock) are not run by the app.
_PY_TEST_DIRS = frozenset({"test", "tests", "tester"})


def _is_test_file(rel_parts: Sequence[str]) -> bool:
    """True for pytest files (test_*.py, conftest.py) and files under a test directory."""
    name = rel_parts[-1]
    return name.startswith("test_") or name == "conftest.py" or bool(_PY_TEST_DIRS & set(rel_parts[:-1]))


def scan_python_imports(
    root_dir: Path, skip_dirs: Sequence[str] = ()
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Top-level modules imported by the .py files under `root_dir`, each mapped to the
    first file (relative path) importing it: (unindented imports, indented imports).

    Unindented imports run when the file loads; indented ones sit in a function or a
    `try:` block and are usually optional. Standard-library modules, modules shipped
    under `root_dir` itself (Inkscape's own `barcode` extension package) and imports
    in test files (pytest) are left out. `skip_dirs` (relative paths) are not scanned.
    """
    always: Dict[str, str] = {}
    optional: Dict[str, str] = {}
    own: Set[str] = set()
    files: List[Tuple[Path, str]] = []
    skip = tuple(d.rstrip("/") + "/" for d in skip_dirs)
    for py in sorted(root_dir.rglob("*.py")):
        if not py.is_file() or py.is_symlink():
            continue
        rel = py.relative_to(root_dir)
        rel_s = rel.as_posix()
        if skip and rel_s.startswith(skip):
            continue
        # Every module name and package directory found under root_dir is the app's own code, so
        # importing it needs no package. Test files count too, since another file may import
        # them.
        own.add(py.stem)
        own.update(rel.parts[:-1])
        if _is_test_file(rel.parts):
            continue
        files.append((py, rel_s))
    for py, rel_s in files:
        try:
            text = py.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _PY_IMPORT_RE.finditer(text):
            name = m.group(2) or m.group(3)
            if name in _PY_STDLIB or name in own:
                continue
            # Indented imports (inside a function or try:) are usually optional, module-level
            # ones run when the file loads.
            (optional if m.group(1) else always).setdefault(name, rel_s)
    # A module imported unconditionally anywhere is not optional.
    for name in always:
        optional.pop(name, None)
    return always, optional


def _bundled_python_dirs(appdir: Path) -> List[Path]:
    """sys.path of the bundled Python: usr/lib/python3.X (+ lib-dynload) and dist-packages."""
    lib = appdir / "usr/lib"
    # Only a real standard library (it has os.py) counts as a bundled Python; usr/lib/python3.X
    # dirs that only hold a few packaged modules do not.
    dirs = [d for d in sorted(lib.glob("python3.*")) if d.is_dir() and (d / "os.py").is_file()]
    dirs += [d / "lib-dynload" for d in list(dirs)]
    dirs += [lib / "python3/dist-packages"]
    return [d for d in dirs if d.is_dir()]


def _module_in(dirs: Sequence[Path], name: str) -> bool:
    """True when top-level module `name` exists in one of `dirs`: a package directory, a .py
    file or a compiled extension (name.cpython-*.so or name.so).
    """
    for d in dirs:
        if (d / name).is_dir() or (d / f"{name}.py").is_file():
            return True
        if any(d.glob(f"{name}.*.so")) or (d / f"{name}.so").is_file():
            return True
    return False


def missing_python_modules(appdir: Path) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Modules the bundled app's scripts import that the bundled Python cannot find.

    Only scripts outside the Python library dirs are scanned (the app's own code:
    Blender's usr/lib/blender/scripts, Inkscape's extensions, GIMP's Python plug-ins),
    so optional imports inside bundled libraries are not reported. Returns
    (missing unindented imports, missing indented imports), module -> importing file.
    """
    py_dirs = _bundled_python_dirs(appdir)
    if not py_dirs:
        return {}, {}
    # Library dirs are skipped: their optional imports belong to the bundled packages, not the
    # app.
    skip = [d.relative_to(appdir).as_posix() for d in py_dirs] + ["usr/share/python3", "usr/lib/python3", "etc"]
    always, optional = scan_python_imports(appdir, skip_dirs=skip)
    miss_a = {m: f for m, f in always.items() if not _module_in(py_dirs, m)}
    miss_o = {m: f for m, f in optional.items() if not _module_in(py_dirs, m)}
    # Modules compiled into the app's own executable are not missing.
    embedded = _embedded_modules(appdir, set(miss_a) | set(miss_o))
    return ({m: f for m, f in miss_a.items() if m not in embedded},
            {m: f for m, f in miss_o.items() if m not in embedded})


def _embedded_modules(appdir: Path, names: Set[str]) -> Set[str]:
    """Modules an app that embeds Python builds into its own executable (Blender's
    `_bpy`, `mathutils`, `bl_math`, `_cycles`): their names appear as whole words in
    the strings of a program under the bin dirs."""
    if not names:
        return set()
    alts = b"|".join(re.escape(n.encode()) for n in sorted(names, key=len, reverse=True))
    # Whole-word match in the binary's bytes, so 'bl_math' does not match inside
    # 'bl_math_extra'.
    pattern = re.compile(rb"(?<![A-Za-z0-9_])(" + alts + rb")(?![A-Za-z0-9_])")
    found: Set[str] = set()
    for d in _BIN_DIRS:
        base = appdir / d
        if not base.is_dir():
            continue
        for path in sorted(base.iterdir()):
            if path.is_symlink() or not path.is_file() or read_elf_info(path) is None:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            found.update(m.group(1).decode() for m in pattern.finditer(data))
    return found


def log_missing_python_modules(appdir: Path, package_names: Optional[Set[str]] = None, limit: int = 12) -> None:
    """WARNING for modules imported when a script loads that a python3-* package in the
    APT index provides (the recipe should add it), INFO for the rest: optional imports,
    and modules no package provides (Inkscape's `scribus`, which only Scribus has)."""
    always, optional = missing_python_modules(appdir)

    def _pkg(mod: str) -> str:
        """The python3-* package for `mod`, or '' when the APT index has no such package."""
        pkg = python_module_package(mod)
        return pkg if package_names is None or pkg in package_names else ""

    fixable = {m: f for m, f in always.items() if _pkg(m)}
    other = {m: f for m, f in always.items() if m not in fixable}
    if fixable:
        items = [f"{_pkg(m)} ({m}, imported by {f})" for m, f in sorted(fixable.items())]
        log.warning("%d Python module(s) the app's scripts import are not bundled; add to packages: %s",
                    len(items), _shorten(items, limit))
    if other:
        items = [f"{m} ({f})" for m, f in sorted(other.items())]
        log.info("%d Python module(s) the app's scripts import are not bundled and no package provides them: %s",
                 len(items), _shorten(items, limit))
    if optional:
        items = [f"{_pkg(m) or m} ({f})" for m, f in sorted(optional.items())]
        log.info("%d Python module(s) the app's scripts import optionally are not bundled: %s",
                 len(items), _shorten(items, limit))


# --- Absolute symlinks out of the bundle ---------------------------------------------

def outside_links(appdir: Path) -> List[Tuple[str, str]]:
    """Symlinks with an absolute target, which resolve on the HOST at run time
    (`usr/lib/ssl/certs -> /etc/ssl/certs` on purpose, `sitecustomize.py ->
    /etc/python3.14/...` by accident). Returns (AppDir-relative link, target)."""
    out: List[Tuple[str, str]] = []
    for path in sorted(appdir.rglob("*")):
        if not path.is_symlink():
            continue
        try:
            target = os.readlink(path)
        except OSError:
            continue
        if target.startswith("/"):
            out.append((path.relative_to(appdir).as_posix(), target))
    return out


def log_outside_links(links: Sequence[Tuple[str, str]], limit: int = 12) -> None:
    """INFO line listing the symlinks that leave the AppImage (see outside_links)."""
    if not links:
        return
    log.info("%d symlink(s) point outside the AppImage and resolve on the host: %s", len(links),
             _shorten([f"{rel} -> {t}" for rel, t in links], limit))


# `/usr/lib/...`, `/usr/libexec/...` and `/usr/share/...` strings compiled into a file,
# up to the directory that names the feature (`/usr/lib/<triplet>/gegl-0.4`,
# `/usr/share/locale`). v1.0.59: generalises the per-app scan `--draft` does for
# `binpatch_files:` to every bundled library, in the spirit of sharun's variable table.
_COMPILED_USR_RE = re.compile(rb"/usr/(lib|libexec|share)/([A-Za-z0-9_.+-]+)(?:/([A-Za-z0-9_.+-]+))?")
_TRIPLET_RE = re.compile(r"^[a-z0-9_]+-linux-gnu[a-z0-9_]*$")
# A bundled program named by its full /usr path (v1.1.7, lxmusic): xmms2-launcher
# starts `/usr/bin/xmms2d`, so on a host without xmms2 the daemon never started.
_COMPILED_USR_PROG_RE = re.compile(rb"/usr/(?:bin|sbin|games)/[A-Za-z0-9_.+-]+(?![A-Za-z0-9_.+/-])")
_USR16 = "/usr/".encode("utf-16-le")
# `usr/lib/<triplet>/libexec` and the KDE Frameworks files that name it (see
# `compiled_usr_paths`).
_KF_LIBEXEC_KEY_RE = re.compile(r"^usr/lib/[a-z0-9_]+-linux-gnu[a-z0-9_]*/libexec$")
_KF_FILE_RE = re.compile(r"^(libKF[56][A-Za-z0-9]*\.so[.0-9]*|kded[56](\.bin)?)$")


def utf16_usr_strings(data: bytes) -> List[bytes]:
    """The `/usr/...` strings stored as UTF-16LE in `data`, as ASCII bytes.

    Qt and KDE code write paths with QStringLiteral, which the compiler stores as
    UTF-16 (`/\\0u\\0s\\0r\\0`), so a plain byte search never sees them (v1.0.60: KF6
    Purpose's `/usr/lib/<triplet>/libexec/kf6`).
    """
    out: List[bytes] = []
    start = data.find(_USR16)
    while start >= 0:
        end = start
        # Read UTF-16LE code units while they are printable ASCII.
        while end + 1 < len(data) and data[end + 1] == 0 and 0x21 <= data[end] < 0x7f:
            end += 2
        out.append(data[start:end:2])
        start = data.find(_USR16, max(end, start + 2))
    return out

# Directories AppRun, the build or the host already handle: the bundled loader finds
# libraries, AppRun sets GCONV_PATH, GDK_PIXBUF_MODULE_FILE, GI_TYPELIB_PATH, GStreamer,
# Python and Perl paths, Qt has qt.conf, XDG_DATA_DIRS covers the freedesktop data
# dirs (icons, MIME, schemas, themes, ...), AppRun sets LIBHEIF_PLUGIN_PATH and
# GIO_LAUNCH_DESKTOP, and time zones, locale archives, debug links, GIO modules
# (glib-networking, gvfs, dconf), D-Bus services and systemd/udev integration are the
# host's on purpose.
_COMPILED_USR_HANDLED = frozenset({
    "usr/lib/locale", "usr/lib/debug", "usr/lib/gconv", "usr/lib/gdk-pixbuf-2.0",
    "usr/lib/girepository-1.0", "usr/lib/gstreamer-1.0", "usr/lib/qt5", "usr/lib/qt6",
    "usr/lib/python3", "usr/lib/perl5", "usr/lib/perl", "usr/lib/dri", "usr/lib/zoneinfo",
    "usr/share/zoneinfo", "usr/share/mime", "usr/share/icons", "usr/share/glib-2.0",
    "usr/share/applications", "usr/share/themes", "usr/share/fonts", "usr/share/pixmaps",
    "usr/share/dbus-1", "usr/share/metainfo", "usr/share/qt5", "usr/share/qt6",
    "usr/share/perl5", "usr/share/perl", "usr/lib/libheif", "usr/lib/gio", "usr/lib/glib-2.0",
    "usr/lib/systemd", "usr/lib/udev", "usr/lib/tmpfiles.d", "usr/lib/sysusers.d",
})


def _compiled_usr_key(m: "re.Match[bytes]") -> Optional[str]:
    """AppDir-relative feature dir for one match (`usr/lib/gegl-0.4` for any triplet),
    or None for a bare library dir."""
    top, first, second = (g.decode("ascii", "replace") if g else "" for g in m.groups())
    if top in ("lib", "libexec") and _TRIPLET_RE.match(first):
        if not second:
            return None
        return f"usr/{top}/{first}/{second}"
    if top == "lib" and first.startswith("python3"):
        return "usr/lib/python3"
    return f"usr/{top}/{first}"


def _handled_key(key: str) -> str:
    """`key` with the triplet removed, for matching against `_COMPILED_USR_HANDLED`."""
    parts = key.split("/")
    if len(parts) == 4 and _TRIPLET_RE.match(parts[2]):
        return "/".join(parts[:2] + parts[3:])
    return key


def compiled_usr_paths(appdir: Path, covered: Iterable[str] = ()) -> Dict[str, List[str]]:
    """Directories the bundle contains that bundled ELF files only know by their host path.

    Returns {AppDir-relative dir: [AppDir-relative files naming it]}: such a file reads
    the host's copy (or nothing) at run time, never the bundled one. `covered` holds
    AppDir-relative paths an AppRun variable already points at (the recipe's `env:`
    and the automatic defaults); a directory inside or around one is left out, and so
    are the ones in `_COMPILED_USR_HANDLED`. Files patched by binpatch carry `././`
    instead of `/usr` and never match.
    """
    covered_paths = [c.strip("/") for c in covered if c]
    found: Dict[str, List[str]] = {}
    root = appdir.resolve()
    for path, info in iter_elf_files(appdir):
        if path.name.startswith("ld-linux"):
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        rel = path.relative_to(appdir).as_posix()
        keys: Set[str] = set()
        for chunk in [data] + utf16_usr_strings(data):
            for m in _COMPILED_USR_RE.finditer(chunk):
                key = _compiled_usr_key(m)
                if key:
                    keys.add(key)
            for m in _COMPILED_USR_PROG_RE.finditer(chunk):
                prog = m.group().decode("ascii", "replace").lstrip("/")
                # Only a bundled program file; /usr/bin/env and the like stay the host's.
                if prog != "usr/bin/env" and (appdir / prog).is_file():
                    keys.add(prog)
        for key in keys:
            if _handled_key(key) in _COMPILED_USR_HANDLED:
                continue
            target = appdir / key
            if not (target.is_dir() or target.is_file()) or target.is_symlink():
                continue
            try:
                target.resolve().relative_to(root)
            except (OSError, ValueError):
                continue
            if any(key == c or key.startswith(c + "/") or c.startswith(key + "/") for c in covered_paths):
                continue
            found.setdefault(key, []).append(rel)
    # KDE Frameworks name their helper dir `/usr/lib/<triplet>/libexec/kf6` (v1.0.60
    # checked each use in a trixie container without KDE): KIO finds kioworker next to
    # the bundled libKF6KIOCore, kioexec is linked into the app's directory
    # (`link_kf_kioexec`), and kconf_update, purposeprocess and KCrash's drkonqi are
    # optional. So the line is left out when only KDE Frameworks files name the dir.
    for key in [k for k in found if _KF_LIBEXEC_KEY_RE.match(k)]:
        if all(_KF_FILE_RE.match(Path(f).name) for f in found[key]):
            del found[key]
    return found


def env_covered_paths(env: Dict[str, str]) -> List[str]:
    """AppDir-relative paths named as `$HERE/...` (or `${HERE}/...`) in AppRun variables."""
    out: List[str] = []
    for value in env.values():
        for m in re.finditer(r"\$\{?HERE\}?/([^:\"'\s$]+)", value):
            out.append(m.group(1).rstrip("/"))
    return out


def log_compiled_usr_paths(found: Dict[str, List[str]], host_root: Path = Path("/"), limit: int = 12) -> None:
    """INFO lines for `compiled_usr_paths`, split by what the building host (the target)
    has: a directory the host lacks means the feature finds nothing at run time, so
    each gets its own line with the files that name it; the ones the host has are
    used in the host's version and share one line."""
    if not found:
        return
    missing = {k: v for k, v in found.items() if not (host_root / k).exists()}
    on_host = sorted(k for k in found if k not in missing)
    if missing:
        log.info("%d bundled dir(s) are named only by their /usr path in bundled files, and this host "
                 "lacks them, so those files find nothing there (binpatch_files: or an env: variable "
                 "can point them at the bundle):", len(missing))
        ordered = sorted(missing.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        for key, files in ordered[:limit]:
            log.info("  /%s: %s", key, _shorten([Path(f).name for f in files], 6))
        if len(ordered) > limit:
            log.info("  ... and %d more: %s", len(ordered) - limit,
                     _shorten(["/" + k for k, _ in ordered[limit:]], 20))
    if on_host:
        log.info("%d bundled dir(s) are named only by their /usr path in bundled files, so the "
                 "host's copy is used: %s", len(on_host), _shorten(["/" + k for k in on_host], 20))


# --- Automatic binpatch_files for dirs only the bundle has (v1.1.3) ---------------------

# Driver dirs stay the host's even when the bundle has a copy: VDPAU and DRI drivers must
# match the host's GPU (SimpleScreenRecorder bundles libvdpau's dir through FFmpeg).
# lv2 (v1.1.5): lilv makes file:// URIs of its dirs, which a relocated `././` path breaks;
# AppRun sets LV2_PATH for a bundled usr/lib/lv2 instead.
_NO_AUTO_RELOCATION_DIRS = frozenset({"vdpau", "dri", "va", "vulkan", "gbm", "lv2"})

# Every `/usr/...` path a file names, to the end of the path.
_USR_TOKEN_RE = re.compile(rb"/usr(?:/[A-Za-z0-9_.+-]+)+")


def _usr_tokens(data: bytes) -> Set[str]:
    """The `/usr/...` paths in `data`, as ASCII and in UTF-16 (see utf16_usr_strings)."""
    out: Set[str] = set()
    for chunk in [data] + utf16_usr_strings(data):
        for m in _USR_TOKEN_RE.finditer(chunk):
            out.add(m.group().decode("ascii", "replace").rstrip("."))
    return out


# Libraries that find their plugin loaders by joining a subdir to their compiled-in
# libdir (v1.1.12, Liferea): libpeas-2 looks in /usr/lib/<triplet> + "/libpeas-2/loaders",
# so the bundled Python loader was never found ("Could not load plugin loader 'python'")
# and a host's loader would be built for another Python. Only the bare libdir is written
# in the library, which `compiled_usr_paths` (rightly) leaves out.
_PLUGIN_LOADER_LIBS = (("libpeas-2.so.", "libpeas-2/loaders"), ("libpeas-1.0.so.", "libpeas-1.0/loaders"))


def plugin_loader_lib_files(appdir: Path) -> Dict[str, List[str]]:
    """Bundled libraries to relocate so they load their bundled plugin loaders: {file: [dirs]}."""
    out: Dict[str, List[str]] = {}
    for prefix, subdir in _PLUGIN_LOADER_LIBS:
        for lib in sorted(appdir.glob(f"usr/lib/*-linux-gnu/{prefix}*")):
            if not lib.is_file() or lib.is_symlink():
                continue
            loaders = lib.parent / subdir
            if not loaders.is_dir() or not any(loaders.iterdir()):
                continue
            try:
                data = lib.read_bytes()
            except OSError:
                continue
            libdir = "/" + lib.parent.relative_to(appdir).as_posix()
            if libdir.encode() + b"\x00" in data:
                out[lib.relative_to(appdir).as_posix()] = [loaders.relative_to(appdir).as_posix()]
    return out


def auto_relocation_files(
    appdir: Path,
    found: Dict[str, List[str]],
    host_root: Path = Path("/"),
) -> Dict[str, List[str]]:
    """The bundled files to relocate (`/usr` -> `././`) automatically: {file: [dirs]}.

    `found` is `compiled_usr_paths()`. A file is picked when it names a bundled dir the
    host lacks (Stellarium 24.3's libindiclient reads /usr/share/indi/drivers.xml; on a
    host without libindi-data the app hung on its splash screen) and relocating it loses
    nothing: binpatch turns every `/usr` in the file into `././`, so each other `/usr`
    path it names must also be in the bundle or missing on the host too. A path the host
    has and the bundle lacks (`/usr/share/zoneinfo`, `/usr/share/X11/xkb`) keeps the file
    as it is: a whole-tree binpatch of Stellarium broke its time zones that way.
    `/usr/local/...` and `/usr/bin/env` are ignored (binpatch keeps `/usr/bin/env`).
    """
    missing = {k for k in found if not (host_root / k).exists()
               and k.rsplit("/", 1)[-1] not in _NO_AUTO_RELOCATION_DIRS}
    by_file: Dict[str, List[str]] = {}
    for key in sorted(missing):
        for rel in found[key]:
            by_file.setdefault(rel, []).append(key)
    out: Dict[str, List[str]] = {}
    for rel, keys in sorted(by_file.items()):
        path = appdir / rel
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if data[:4] == b"\x7fELF" and b"\x00APPDIR\x00" in data:
            # v1.1.21 (X-Moto): an AppImage-aware program puts $APPDIR in front of its
            # compiled-in /usr paths itself; binpatch made that "$APPDIR././/share".
            log.debug("Not relocating %s: it reads $APPDIR itself", rel)
            continue
        safe = True
        for token in _usr_tokens(data):
            if token.startswith("/usr/local") or token == "/usr/bin/env":
                continue
            inside = token.lstrip("/")
            if (appdir / inside).exists() or (appdir / inside).is_symlink():
                continue
            if not (host_root / inside).exists():
                continue
            safe = False
            log.debug("Not relocating %s: it also names %s, which only the host has", rel, token)
            break
        if safe:
            out[rel] = keys
    return out
