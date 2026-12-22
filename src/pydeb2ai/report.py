"""Build reports: ELF dynamic-section parsing, host-provided libraries, package sizes.

Everything here only reads the finished AppDir and logs what it finds, so a report can
never change a build. The ELF reader understands just enough of the format (ELF32/64,
little/big endian) to answer two questions per file: does it have a program
interpreter (a dynamically linked executable), and which sonames does it list as
`DT_NEEDED`.
"""
import logging
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

log = logging.getLogger(__name__)

_PT_LOAD = 1
_PT_DYNAMIC = 2
_PT_INTERP = 3
_DT_NULL = 0
_DT_NEEDED = 1
_DT_STRTAB = 5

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


def read_elf_info(path: Path) -> Optional[ElfInfo]:
    """Return the interpreter flag and `DT_NEEDED` sonames of `path`, or None if not ELF.

    Malformed or truncated files return what could be read so far instead of raising.
    """
    try:
        with open(path, "rb") as fh:
            ident = fh.read(16)
            if len(ident) < 16 or ident[:4] != b"\x7fELF":
                return None
            is64 = ident[4] == 2
            end = "<" if ident[5] == 1 else ">"
            if is64:
                hdr = fh.read(48)
                if len(hdr) < 48:
                    return ElfInfo()
                phoff = struct.unpack_from(end + "Q", hdr, 16)[0]
                phentsize, phnum = struct.unpack_from(end + "HH", hdr, 38)
            else:
                hdr = fh.read(36)
                if len(hdr) < 36:
                    return ElfInfo()
                phoff = struct.unpack_from(end + "I", hdr, 12)[0]
                phentsize, phnum = struct.unpack_from(end + "HH", hdr, 26)

            info = ElfInfo()
            loads: List[Tuple[int, int, int]] = []  # (vaddr, offset, filesz)
            dynamic: Optional[Tuple[int, int]] = None  # (offset, filesz)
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
            raw = fh.read(min(dynamic[1], 1 << 20))
            entry_fmt = end + ("qQ" if is64 else "iI")
            entry_size = struct.calcsize(entry_fmt)
            needed_offsets: List[int] = []
            strtab_vaddr: Optional[int] = None
            for pos in range(0, len(raw) - entry_size + 1, entry_size):
                tag, val = struct.unpack_from(entry_fmt, raw, pos)
                if tag == _DT_NULL:
                    break
                if tag == _DT_NEEDED:
                    needed_offsets.append(val)
                elif tag == _DT_STRTAB:
                    strtab_vaddr = val
            if strtab_vaddr is None or not needed_offsets:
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
                name = fh.read(256).split(b"\0", 1)[0]
                if name:
                    info.needed.append(name.decode("ascii", "replace"))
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
    present = {p.name for p in appdir.rglob("*")}
    report = HostLibraryReport()
    for path, info in iter_elf_files(appdir):
        for soname in info.needed:
            if soname in present or _GLIBC_SONAME_RE.match(soname):
                continue
            if soname in report.host_provided or soname in report.missing:
                continue
            pkg = soname_package(package_names or set(), soname)
            if soname in excluded_libs or (pkg and pkg in (excluded_debs or set())):
                report.host_provided[soname] = pkg
            else:
                report.missing[soname] = path.relative_to(appdir).as_posix()
    return report


# Libraries shipped in a package not named after them.
_SONAME_PACKAGE_ALIASES = {
    "libnssutil3.so": "libnss3", "libsmime3.so": "libnss3", "libssl3.so": "libnss3",
    "libnspr4.so": "libnspr4", "libplc4.so": "libnspr4", "libplds4.so": "libnspr4",
    "libz.so.1": "zlib1g",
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
    m = re.fullmatch(r"(lib[A-Za-z0-9_.+-]+?)\.so(?:\.([0-9]+)(?:\.[0-9.]+)?)?", soname)
    if not m:
        return ""
    stem, major = m.group(1).lower().replace("_", "-"), m.group(2) or ""
    # An unversioned soname (NSS's `libnss3.so`) is named like its package.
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
        rel = path.relative_to(appdir).as_posix()
        if not info.has_interp or ".so" in path.name or "glycin-loaders" in path.parts:
            continue
        if any(rel.startswith(d + "/") for d in _BIN_DIRS) or "/" not in rel:
            continue
        try:
            if not path.stat().st_mode & 0o111:
                continue
        except OSError:
            continue
        out.append(rel)
    return out


_BUILD_TIME_TOOLS = frozenset({"gdk-pixbuf-query-loaders"})


def helpers_named_in_binaries(appdir: Path, helpers: Sequence[str]) -> List[str]:
    """The helpers whose file name appears as a string in another bundled ELF file.

    A program a library or the app names (`obs-ffmpeg-mux` in obs-ffmpeg.so,
    `ov511-decomp` in libv4lconvert) is one it likely starts by path; the rest
    (udev tools, glib's command-line tools) usually only came along with a package.
    """
    names = sorted({Path(h).name for h in helpers}, key=len, reverse=True)
    if not names:
        return []
    pattern = re.compile(b"|".join(re.escape(n.encode()) for n in names))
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
        if len(seen) == len(names):
            break
    return [h for h in helpers if Path(h).name in seen]


def _shorten(items: Sequence[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def log_unwrapped_helpers(appdir: Path, helpers: Sequence[str], limit: int = 12) -> None:
    """Report unwrapped helper programs: WARNING for those another bundled file names
    (likely started by the app), INFO for the rest."""
    if not helpers:
        return
    # pydeb2ai writes the gdk-pixbuf loaders.cache itself at build time.
    named = [h for h in helpers_named_in_binaries(appdir, helpers)
             if Path(h).name not in _BUILD_TIME_TOOLS]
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
            sized.append((p.name.split("_", 1)[0], p.stat().st_size))
        except OSError:
            continue
    sized.sort(key=lambda item: (-item[1], item[0]))
    return sized[:top]
