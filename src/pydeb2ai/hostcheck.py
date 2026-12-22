"""Host check (v1.0.48): bundle what this host has in too old a version, or not at all.

pydeb2ai builds on the machine the AppImage is meant for, so instead of guessing which
host libraries are "recent enough" (the cross-release `include_debs:` / `include_libs:`
pairs recipes used to repeat), the build looks at the host itself, in two places:

1. **Packages (APT phase).** Every bundled package's `Pre-Depends`/`Depends` relations
   on a package that `data/excludedeblist` leaves to the host are compared with the
   host's installed version (`/var/lib/dpkg/status`). A library package the host has
   in too old a version, or not at all, is bundled after all, with its reason logged:
   `libgcrypt20 needs libgpg-error0 (>= 1.56), host has 1.51-4`. Debian's shlibs and
   symbols files make these versions follow the symbols a package really uses, so the
   check is exact where the old hand-written lists were a guess. `=` pins and upper
   bounds (`<<`, `<=`) are skipped: they tie sibling packages of one source together,
   not to a minimum ABI.
2. **Libraries (prune phase).** A library that `data/excludelist` would delete from the
   AppDir is kept when the host's copy is missing or lacks something bundled files
   use: a symbol version node (`GLIBCXX_3.4.34`) or a symbol the bundled copy defines
   and the host's does not (`wl_fixes_interface`, `FcConfigSetDefaultSubstitute`).

Graphics drivers (Mesa, libGL/EGL/GBM/DRM), the JACK and PipeWire client libraries
(they load host plugins and talk to host daemons) and, without `bundle_libc`, glibc must
come from the host: for them the check only warns. Everything is stdlib-only and
read-only on the host.
"""
import logging
import mmap
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .debver import compare_versions

log = logging.getLogger(__name__)

DPKG_STATUS = Path("/var/lib/dpkg/status")

# Packages the host must provide even when too old: graphics drivers and their loaders.
_HOST_ONLY_DEB_RE = re.compile(
    r"^(?:libgl1(?:-.*)?|libegl1(?:-.*)?|libegl-.*|libgles.*|libglx.*|libgbm1|libdrm2|libdrm-.*|"
    r"libglapi.*|libwayland-egl1(?:-.*)?|mesa-.*|libvulkan1|libglu1-mesa)$"
)
_LIBC_DEBS = ("libc6", "libc6-dev", "libc-bin")

# Libraries the host must provide even when too old (drivers, daemon clients).
HOST_ONLY_SONAMES = frozenset({
    "libGL.so.1", "libEGL.so.1", "libGLdispatch.so.0", "libGLX.so.0", "libOpenGL.so.0",
    "libdrm.so.2", "libglapi.so.0", "libgbm.so.1", "libjack.so.0", "libpipewire-0.3.so.0",
})

_RELATION_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9.+-]*)(?::[A-Za-z0-9-]+)?\s*"
    r"(?:\(\s*(<<|<=|=|>=|>>|<|>)\s*([^)\s]+)\s*\))?"
)

Relation = Tuple[str, str, str]  # (package, operator or "", version or "")


def parse_relations(raw: str) -> List[List[Relation]]:
    """Parse a Depends-style field into OR groups of `(name, op, version)`, keeping versions.

    `"libgpg-error0 (>= 1.56), a | b:any (>> 2)"` ->
    `[[("libgpg-error0", ">=", "1.56")], [("a", "", ""), ("b", ">>", "2")]]`.
    The deprecated `<` and `>` mean `<=` and `>=`.
    """
    groups: List[List[Relation]] = []
    for part in (raw or "").split(","):
        alts: List[Relation] = []
        for alt in part.split("|"):
            m = _RELATION_RE.match(alt)
            if not m:
                continue
            op = {"<": "<=", ">": ">="}.get(m.group(2) or "", m.group(2) or "")
            alts.append((m.group(1), op, m.group(3) or ""))
        if alts:
            groups.append(alts)
    return groups


def _version_ok(have: str, op: str, want: str) -> bool:
    """True when version `have` satisfies `op want` (an empty `op` is always satisfied)."""
    if not op:
        return True
    c = compare_versions(have, want)
    return {">=": c >= 0, ">>": c > 0, "<=": c <= 0, "<<": c < 0, "=": c == 0}.get(op, True)


@dataclass
class HostPackages:
    """Installed packages of the host, from the dpkg database."""

    versions: Dict[str, str] = field(default_factory=dict)
    # virtual name -> versions it is provided at ("" for an unversioned Provides)
    provides: Dict[str, List[str]] = field(default_factory=dict)

    def satisfies(self, name: str, op: str, version: str) -> bool:
        """True when an installed package (or one it provides) meets `name (op version)`."""
        have = self.versions.get(name)
        if have is not None and _version_ok(have, op, version):
            return True
        for pv in self.provides.get(name, []):
            if not op or (pv and _version_ok(pv, op, version)):
                return True
        return False

    def describe(self, name: str) -> str:
        """`host has 1.51-4` / `host has none` for log lines."""
        have = self.versions.get(name)
        if have is not None:
            return f"host has {have}"
        if name in self.provides:
            return "host has only a package providing it at another version"
        return "host has none"


def read_dpkg_status(path: Path = DPKG_STATUS, deb_arch: str = "") -> Optional[HostPackages]:
    """Read installed packages from a dpkg status file, or None when there is none.

    For a package installed for several architectures the native one (`deb_arch`) wins,
    then `all`, then any.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    host = HostPackages()
    rank: Dict[str, int] = {}

    def flush(cur: Dict[str, str]) -> None:
        name = cur.get("Package", "")
        status = cur.get("Status", "").split()
        if not name or len(status) < 3 or status[2] != "installed":
            return
        arch = cur.get("Architecture", "")
        r = 0 if arch == deb_arch else 1 if arch == "all" else 2
        if name in host.versions and rank[name] <= r:
            return
        host.versions[name] = cur.get("Version", "")
        rank[name] = r
        for group in parse_relations(cur.get("Provides", "")):
            for pname, _op, pver in group:
                host.provides.setdefault(pname, []).append(pver)

    cur: Dict[str, str] = {}
    last = ""
    for line in text.splitlines():
        if not line.strip():
            flush(cur)
            cur, last = {}, ""
        elif line[0] in " \t":
            if last == "Provides":
                cur[last] += " " + line.strip()
        elif ":" in line:
            last, value = line.split(":", 1)
            cur[last] = value.strip()
    flush(cur)
    return host


def _auto_keepable(pkg: str, bundle_libc: bool) -> bool:
    """Only shared-library packages are bundled by the check; never drivers or host glibc."""
    if pkg in _LIBC_DEBS:
        return False  # under bundle_libc glibc is never excluded in the first place
    if _HOST_ONLY_DEB_RE.match(pkg):
        return False
    return pkg.startswith("lib") or pkg == "zlib1g"


@dataclass
class PackageCheck:
    """What the APT-phase check found."""

    # package -> reason, bundled after all
    kept: Dict[str, str] = field(default_factory=dict)
    # package -> reason, too old or missing but left to the host (drivers, glibc, recipe exclude:)
    host_too_old: Dict[str, str] = field(default_factory=dict)
    # non-library packages left to the host in too old a version (dpkg, debconf, data),
    # and host-only packages the host does not have at all (a headless host's Mesa)
    non_library: Dict[str, str] = field(default_factory=dict)
    # recipe include_debs entries whose every relation the host satisfies
    unneeded_overrides: List[str] = field(default_factory=list)
    pins_skipped: int = 0


def check_host_packages(
    resolver,
    host: HostPackages,
    list_excluded: Set[str],
    bundle_libc: bool,
    include_debs: Sequence[str] = (),
) -> PackageCheck:
    """Compare bundled packages' relations on host-provided packages with the host.

    `resolver` is the AptResolver that resolved the build (its `entries` and `excluded`
    sets); `list_excluded` are the packages `data/excludedeblist` excludes (the only ones
    the check may bundle; the recipe's own `exclude:`/`pretend:` choices are only
    reported). Packages to keep are resolved through `resolver.keep_excluded()` until
    nothing more changes.
    """
    result = PackageCheck()
    checked: Set[str] = set()
    while True:
        wanted: Dict[str, str] = {}
        for name, entry in list(resolver.entries.items()):
            if name in checked:
                continue
            checked.add(name)
            for group in parse_relations(entry.relations_raw):
                if any(n in resolver.entries or n in resolver.visited for n, _o, _v in group):
                    continue  # satisfied by the bundle
                host_side = [(n, o, v) for n, o, v in group if n in resolver.excluded]
                if not host_side:
                    continue  # unresolved, already reported by the resolver
                if all(o in ("=", "<<", "<=") for _n, o, _v in host_side):
                    result.pins_skipped += 1
                    log.debug("Host check: skipping %s's pin %s", name,
                              " | ".join(f"{n} ({o} {v})" for n, o, v in host_side))
                    continue
                if any(host.satisfies(n, o if o in (">=", ">>", "") else "", v) for n, o, v in host_side):
                    continue
                n, o, v = next((r for r in host_side if r[1] not in ("=", "<<", "<=")), host_side[0])
                want = f"{n} ({o} {v})" if o else n
                reason = f"{name} needs {want}, {host.describe(n)}"
                if n in list_excluded and _auto_keepable(n, bundle_libc):
                    wanted.setdefault(n, reason)
                elif (n.startswith("lib") or n == "zlib1g") and n in host.versions:
                    result.host_too_old.setdefault(n, reason)
                else:
                    result.non_library.setdefault(n, reason)
        if not wanted:
            break
        for pkg, reason in wanted.items():
            if pkg in result.kept:
                continue
            result.kept[pkg] = reason
            log.info("Host check: bundling %s (%s)", pkg, reason)
            resolver.keep_excluded(pkg)

    # include_debs entries the bundle would not need on this host.
    for pkg in include_debs:
        if pkg not in resolver.entries:
            continue
        rels = [
            (o, v) for name, entry in resolver.entries.items() if name != pkg
            for group in parse_relations(entry.relations_raw) for n, o, v in group if n == pkg
        ]
        lower = [(o, v) for o, v in rels if o in (">=", ">>", "")]
        if lower and all(host.satisfies(pkg, o, v) for o, v in lower):
            result.unneeded_overrides.append(pkg)
    return result


def log_package_check(result: PackageCheck) -> None:
    """Log the APT-phase findings (the bundled ones were logged as they happened)."""
    if result.kept:
        log.info("Host check: bundled %d package(s) this host has too old or not at all: %s",
                 len(result.kept), ", ".join(sorted(result.kept)))
    for pkg, reason in sorted(result.host_too_old.items()):
        log.warning("Host check: %s is too old or missing on this host but is left to it (%s); "
                    "update the host, or use bundle_libc: true / include_debs: if the app fails",
                    pkg, reason)
    if result.non_library:
        log.info("Host check: left to the host although older than bundled packages ask for, "
                 "or not installed (non-library or host-only packages): %s",
                 "; ".join(r for _p, r in sorted(result.non_library.items())))
    if result.pins_skipped:
        log.debug("Host check: %d exact or upper-bound pin(s) on host packages skipped", result.pins_skipped)
    if result.unneeded_overrides:
        log.info("Host check: this host already satisfies every bundled package's need for "
                 "include_debs: %s (the entries may be unneeded here, not on older hosts)",
                 ", ".join(result.unneeded_overrides))


def deb_member_names(deb_path: Path) -> Set[str]:
    """File names (basenames) inside a `.deb`'s data archive, or an empty set."""
    names: Set[str] = set()
    out = ""
    if shutil.which("dpkg-deb"):
        res = subprocess.run(["dpkg-deb", "-c", str(deb_path)], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            out = res.stdout
    if not out:
        try:
            members = subprocess.run(["ar", "t", str(deb_path)], capture_output=True, text=True,
                                     check=True).stdout.split()
            member = next(m for m in members if m.startswith("data.tar"))
            flags = {".zst": ["--zstd"], ".xz": ["-J"], ".gz": ["-z"], ".bz2": ["-j"],
                     ".lzma": ["--lzma"]}.get(Path(member).suffix if member != "data.tar" else "", [])
            data = subprocess.run(["ar", "p", str(deb_path), member], capture_output=True, check=True).stdout
            out = subprocess.run(["tar", *flags, "-tvf", "-"], input=data, capture_output=True,
                                 check=True).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.CalledProcessError, StopIteration):
            return names
    for line in out.splitlines():
        path = line.split(" -> ", 1)[0].rsplit(" ", 1)[-1]
        if path and not path.endswith("/"):
            names.add(path.rsplit("/", 1)[-1])
    return names


# ---------------------------------------------------------------------------
# ELF symbols and symbol versions
# ---------------------------------------------------------------------------

_SHT_DYNSYM = 11
_SHT_GNU_VERDEF = 0x6FFFFFFD
_SHT_GNU_VERNEED = 0x6FFFFFFE
_STB_GLOBAL, _STB_WEAK, _STB_GNU_UNIQUE = 1, 2, 10
_VER_FLG_BASE, _VER_FLG_WEAK = 1, 2


@dataclass
class ElfSymbols:
    """Dynamic symbols and symbol versions of one ELF file."""

    machine: Tuple[int, int] = (0, 0)  # (ELF class, e_machine)
    defined: Set[str] = field(default_factory=set)
    undefined: Set[str] = field(default_factory=set)  # strong (non-weak) only
    verdefs: Set[str] = field(default_factory=set)
    # soname -> version nodes needed from it (`libstdc++.so.6` -> {"GLIBCXX_3.4.34", ...})
    verneeds: Dict[str, Set[str]] = field(default_factory=dict)


def _cstr(buf, off: int) -> str:
    end = buf.find(b"\0", off)
    return bytes(buf[off:end if end >= 0 else len(buf)]).decode("ascii", "replace")


def read_elf_symbols(path: Path) -> Optional[ElfSymbols]:
    """Read `.dynsym`, `.gnu.version_d` and `.gnu.version_r` of `path` (None if not ELF)."""
    try:
        with open(path, "rb") as fh:
            if fh.read(4) != b"\x7fELF":
                return None
            fh.seek(0)
            try:
                buf = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
            except ValueError:
                return None
    except OSError:
        return None
    try:
        return _parse_elf_symbols(buf)
    except (struct.error, IndexError, ValueError):
        return None
    finally:
        buf.close()


def _parse_elf_symbols(buf) -> ElfSymbols:
    is64 = buf[4] == 2
    end = "<" if buf[5] == 1 else ">"
    machine = struct.unpack_from(end + "H", buf, 18)[0]
    out = ElfSymbols(machine=(buf[4], machine))
    if is64:
        shoff = struct.unpack_from(end + "Q", buf, 40)[0]
        shentsize, shnum = struct.unpack_from(end + "HH", buf, 58)
        sh_fmt = end + "IIQQQQIIQQ"
    else:
        shoff = struct.unpack_from(end + "I", buf, 32)[0]
        shentsize, shnum = struct.unpack_from(end + "HH", buf, 46)
        sh_fmt = end + "IIIIIIIIII"
    sections = []
    for i in range(min(shnum, 4096)):
        _n, s_type, _f, _a, s_off, s_size, s_link, s_info, _al, s_entsize = struct.unpack_from(
            sh_fmt, buf, shoff + i * shentsize)
        sections.append((s_type, s_off, s_size, s_link, s_info, s_entsize))

    def strtab(link: int) -> int:
        return sections[link][1]

    for s_type, s_off, s_size, s_link, s_info, s_entsize in sections:
        if s_type == _SHT_DYNSYM:
            str_off = strtab(s_link)
            if is64:
                fmt, size = end + "IBBHQQ", 24
            else:
                fmt, size = end + "IIIBBH", 16
            for pos in range(s_off + size, s_off + s_size - size + 1, size):  # entry 0 is null
                if is64:
                    st_name, st_info, _other, st_shndx, _v, _s = struct.unpack_from(fmt, buf, pos)
                else:
                    st_name, _v, _s, st_info, _other, st_shndx = struct.unpack_from(fmt, buf, pos)
                bind = st_info >> 4
                if not st_name or bind not in (_STB_GLOBAL, _STB_WEAK, _STB_GNU_UNIQUE):
                    continue
                name = _cstr(buf, str_off + st_name)
                if st_shndx != 0:
                    out.defined.add(name)
                elif bind == _STB_GLOBAL:
                    out.undefined.add(name)
        elif s_type == _SHT_GNU_VERDEF:
            str_off, pos = strtab(s_link), s_off
            for _ in range(min(s_info, 4096)):
                _ver, flags, _ndx, cnt, _hash, aux, nxt = struct.unpack_from(end + "HHHHIII", buf, pos)
                if cnt and not flags & _VER_FLG_BASE:
                    out.verdefs.add(_cstr(buf, str_off + struct.unpack_from(end + "I", buf, pos + aux)[0]))
                if not nxt:
                    break
                pos += nxt
        elif s_type == _SHT_GNU_VERNEED:
            str_off, pos = strtab(s_link), s_off
            for _ in range(min(s_info, 4096)):
                _ver, cnt, vn_file, aux, nxt = struct.unpack_from(end + "HHIII", buf, pos)
                versions = out.verneeds.setdefault(_cstr(buf, str_off + vn_file), set())
                apos = pos + aux
                for _ in range(min(cnt, 4096)):
                    _h, flags, _other, vna_name, anext = struct.unpack_from(end + "IHHII", buf, apos)
                    if not flags & _VER_FLG_WEAK:
                        versions.add(_cstr(buf, str_off + vna_name))
                    if not anext:
                        break
                    apos += anext
                if not nxt:
                    break
                pos += nxt
    return out


_LDCONFIG_LINE_RE = re.compile(r"^\s*(\S+)\s+\(([^)]*)\)\s+=>\s+(\S+)\s*$")
_HOST_LIB_DIRS = ("/lib", "/usr/lib", "/lib64", "/usr/lib64")


class HostLibraries:
    """Finds the host's copy of a library, matching the bundled copy's ELF class/machine."""

    def __init__(self, search: Optional[Callable[[str], List[Path]]] = None) -> None:
        self._search = search or self._default_search
        self._cache: Optional[Dict[str, List[Path]]] = None
        self._syms: Dict[Path, Optional[ElfSymbols]] = {}

    def _ldconfig(self) -> Dict[str, List[Path]]:
        if self._cache is None:
            self._cache = {}
            exe = shutil.which("ldconfig") or next(
                (p for p in ("/sbin/ldconfig", "/usr/sbin/ldconfig") if Path(p).is_file()), None)
            if exe:
                try:
                    res = subprocess.run([exe, "-p"], capture_output=True, text=True, check=False)
                    for line in res.stdout.splitlines():
                        m = _LDCONFIG_LINE_RE.match(line)
                        if m:
                            self._cache.setdefault(m.group(1), []).append(Path(m.group(3)))
                except OSError:
                    pass
        return self._cache

    def _default_search(self, soname: str) -> List[Path]:
        found = list(self._ldconfig().get(soname, []))
        for base in _HOST_LIB_DIRS:
            b = Path(base)
            found.extend([b / soname] + sorted(b.glob(f"*-linux-gnu*/{soname}")))
        return found

    def symbols(self, path: Path) -> Optional[ElfSymbols]:
        if path not in self._syms:
            self._syms[path] = read_elf_symbols(path)
        return self._syms[path]

    def find(self, soname: str, machine: Tuple[int, int]) -> Optional[Tuple[Path, ElfSymbols]]:
        """The host's `soname` built for `machine`, with its symbols, or None."""
        seen: Set[Path] = set()
        for cand in self._search(soname):
            if cand in seen or not cand.is_file():
                continue
            seen.add(cand)
            syms = self.symbols(cand)
            if syms is not None and syms.machine == machine:
                return cand, syms
        return None


def _shorten(items: Iterable[str], limit: int = 4) -> str:
    items = sorted(items)
    return ", ".join(items[:limit]) + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


@dataclass
class LibraryCheck:
    """What the prune-phase check found."""

    keep: Dict[str, str] = field(default_factory=dict)        # soname -> reason
    host_only: Dict[str, str] = field(default_factory=dict)   # incompatible, left to the host
    host_only_missing: Set[str] = field(default_factory=set)  # left to a host without a copy
    compatible: Set[str] = field(default_factory=set)         # host copy covers every use


def _elf_consumers(appdir: Path, elf_infos) -> Dict[str, List[Path]]:
    consumers: Dict[str, List[Path]] = {}
    for path, info in elf_infos:
        for soname in info.needed:
            consumers.setdefault(soname, []).append(path)
    return consumers


def check_host_libraries(
    appdir: Path,
    sonames: Iterable[str],
    elf_infos: Sequence,
    host_libs: HostLibraries,
    host_only: Iterable[str] = (),
) -> LibraryCheck:
    """Decide which of `sonames` (bundled, about to be pruned) the host can stand in for.

    `elf_infos` is `[(path, report.ElfInfo), ...]` of the AppDir. A library nothing in
    the AppDir needs is left alone (pruned as before). `host_only` sonames are never
    kept, only reported.
    """
    result = LibraryCheck()
    consumers = _elf_consumers(appdir, elf_infos)
    host_only = set(host_only)
    wanted = set(sonames)
    present: Dict[str, Path] = {}
    for p in appdir.rglob("*"):
        if p.name in wanted and p.name not in present and p.is_file():
            present[p.name] = p.resolve()
    syms_cache: Dict[Path, Optional[ElfSymbols]] = {}

    def syms(p: Path) -> Optional[ElfSymbols]:
        if p not in syms_cache:
            syms_cache[p] = read_elf_symbols(p)
        return syms_cache[p]

    for soname in sorted(wanted):
        users = [p for p in consumers.get(soname, []) if p.name != soname]
        bundled = present.get(soname)
        if not users or bundled is None:
            continue
        b_syms = syms(bundled)
        if b_syms is None:
            continue
        rel_user = users[0].relative_to(appdir).as_posix() if users[0].is_relative_to(appdir) else users[0].name
        found = host_libs.find(soname, b_syms.machine)
        reason = ""
        if found is None:
            reason = "host has no copy"
        else:
            _hpath, h_syms = found
            versions: Set[str] = set()
            used: Set[str] = set()
            for u in users:
                u_syms = syms(u)
                if u_syms is None:
                    continue
                versions |= u_syms.verneeds.get(soname, set())
                used |= u_syms.undefined
            lacking_versions = versions - h_syms.verdefs
            lacking_syms = (used & b_syms.defined) - h_syms.defined
            if lacking_versions:
                reason = f"bundled files need {_shorten(lacking_versions)}, the host's copy lacks them"
            elif lacking_syms:
                reason = (f"bundled files use {len(lacking_syms)} symbol(s) the host's copy lacks: "
                          f"{_shorten(lacking_syms)}")
        if not reason:
            result.compatible.add(soname)
            continue
        reason += f" (e.g. {rel_user})"
        if soname in host_only and found is None:
            result.host_only_missing.add(soname)  # listed by the host-library report
        elif soname in host_only:
            result.host_only[soname] = reason
        else:
            result.keep[soname] = reason
    return result


def host_version_gaps(
    elf_infos: Sequence,
    present: Set[str],
    host_libs: HostLibraries,
    skip: Callable[[str], bool],
) -> Dict[str, str]:
    """Host-provided libraries (not in the AppDir) lacking version nodes bundled files need.

    Returns soname -> reason. glibc and other sonames `skip` rejects are not checked.
    """
    gaps: Dict[str, Set[str]] = {}
    example: Dict[str, str] = {}
    host_syms: Dict[str, Optional[ElfSymbols]] = {}
    for path, info in elf_infos:
        wanted = [s for s in info.needed if s not in present and not skip(s)]
        if not wanted:
            continue
        e_syms = read_elf_symbols(path)
        if e_syms is None:
            continue
        for soname in wanted:
            need = e_syms.verneeds.get(soname)
            if not need:
                continue
            if soname not in host_syms:
                found = host_libs.find(soname, e_syms.machine)
                host_syms[soname] = found[1] if found else None
            h = host_syms[soname]
            if h is None:
                continue  # missing entirely: the host-library report lists it
            lacking = need - h.verdefs
            if lacking:
                gaps.setdefault(soname, set()).update(lacking)
                example.setdefault(soname, path.name)
    return {s: f"{_shorten(v)} (needed by {example[s]})" for s, v in gaps.items()}


def library_keep_list(
    appdir: Path,
    excludelist: Iterable[str],
    include_libs: Sequence[str],
    kept_debs: Dict[str, Path],
    host_libs: HostLibraries,
    is_glibc: Callable[[str], bool],
) -> Tuple[Dict[str, str], List[str]]:
    """Prune-phase host check: excludelist libraries to keep, and needless `include_libs`.

    Libraries in packages the APT-phase check bundled (`kept_debs`: package -> .deb) are
    kept outright; every other excludelist library in the AppDir is kept when the host's
    copy is missing or lacks what bundled files use. Host-only libraries (drivers, JACK,
    PipeWire) that fail the check are logged as a WARNING instead. Returns the keep map
    (soname -> reason) and the `include_libs` entries the host's copy would serve.
    """
    excl = {lib for lib in excludelist if not is_glibc(lib)}
    keep: Dict[str, str] = {}
    for pkg, deb in sorted(kept_debs.items()):
        for name in sorted(deb_member_names(deb) & excl):
            keep[name] = f"in {pkg}, which the host check bundled"
    recipe_kept = set(include_libs) & excl
    candidates = excl - set(keep) - recipe_kept
    elf_infos = _list_elf_infos(appdir)
    check = check_host_libraries(appdir, candidates | recipe_kept, elf_infos, host_libs, HOST_ONLY_SONAMES)
    for soname, reason in check.keep.items():
        if soname in candidates:
            keep[soname] = reason
    for soname, reason in sorted(check.host_only.items()):
        log.warning("Host check: %s is left to the host although %s; it must match the host's "
                    "drivers or daemons, so update the host if the app fails", soname, reason)
    unneeded = sorted(recipe_kept & check.compatible)
    return keep, unneeded


def _list_elf_infos(appdir: Path):
    from .report import iter_elf_files  # local import: report imports nothing from here
    return list(iter_elf_files(appdir))


def log_host_version_gaps(appdir: Path, host_libs: HostLibraries, is_glibc: Callable[[str], bool]) -> None:
    """After pruning: WARN about host libraries lacking symbol versions bundled files need."""
    elf_infos = _list_elf_infos(appdir)
    present = {p.name for p in appdir.rglob("*")}
    gaps = host_version_gaps(elf_infos, present, host_libs, is_glibc)
    for soname, detail in sorted(gaps.items()):
        log.warning("Host check: the host's %s lacks %s; bundle it with include_debs:/include_libs: "
                    "or update the host", soname, detail)
