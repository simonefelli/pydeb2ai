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

# The dpkg database: one deb822 stanza per package known to dpkg, with its Status, Version,
# Architecture and Provides. Reading it needs no root and no dpkg binary.
DPKG_STATUS = Path("/var/lib/dpkg/status")

# Packages the host must provide even when too old: graphics drivers and their loaders.
_HOST_ONLY_DEB_RE = re.compile(
    r"^(?:libgl1(?:-.*)?|libegl1(?:-.*)?|libegl-.*|libgles.*|libglx.*|libgbm1|libdrm2|libdrm-.*|"
    r"libglapi.*|libglvnd0|libopengl0|libwayland-egl1(?:-.*)?|mesa-.*|libvulkan1|libglu1-mesa)$"
)
# glibc packages: only bundled when the recipe asks for bundle_libc (then they are never
# excluded at all), so the check never adds them by itself.
_LIBC_DEBS = ("libc6", "libc6-dev", "libc-bin")

# Libraries the host must provide even when too old (drivers, daemon clients).
HOST_ONLY_SONAMES = frozenset({
    "libGL.so.1", "libEGL.so.1", "libGLdispatch.so.0", "libGLX.so.0", "libOpenGL.so.0",
    "libGLESv2.so.2", "libGLESv1_CM.so.1",
    "libdrm.so.2", "libglapi.so.0", "libgbm.so.1", "libjack.so.0", "libpipewire-0.3.so.0",
})

# One alternative of a Depends-style relation: package name, an optional ':arch' qualifier
# (ignored) and an optional '(op version)' part. Group 1 = name, 2 = operator, 3 = version.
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
    # Commas separate AND groups, '|' separates OR alternatives inside a group.
    groups: List[List[Relation]] = []
    for part in (raw or "").split(","):
        alts: List[Relation] = []
        for alt in part.split("|"):
            m = _RELATION_RE.match(alt)
            if not m:
                continue
            # Map the deprecated single-character operators to their modern meaning.
            op = {"<": "<=", ">": ">="}.get(m.group(2) or "", m.group(2) or "")
            alts.append((m.group(1), op, m.group(3) or ""))
        if alts:
            groups.append(alts)
    return groups


def _version_ok(have: str, op: str, want: str) -> bool:
    """True when version `have` satisfies `op want` (an empty `op` is always satisfied)."""
    if not op:
        return True
    # compare_versions() returns -1/0/1; each operator is a test on that result. An unknown
    # operator is treated as satisfied rather than blocking the build.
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
        # Fall back to virtual packages: an unversioned Provides only satisfies an unversioned
        # relation, a versioned one is compared like a real version.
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
    # Package name -> architecture rank of the stanza kept so far (0 native, 1 all, 2 foreign),
    # so a multiarch host keeps the native copy's version.
    rank: Dict[str, int] = {}

    def flush(cur: Dict[str, str]) -> None:
        """Store the stanza collected in `cur` when it describes an installed package."""
        name = cur.get("Package", "")
        # Status is 'want flag state', e.g. 'install ok installed'; only the third word says
        # whether the files are really on disk (removed packages leave 'config-files' stanzas
        # behind).
        status = cur.get("Status", "").split()
        if not name or len(status) < 3 or status[2] != "installed":
            return
        arch = cur.get("Architecture", "")
        r = 0 if arch == deb_arch else 1 if arch == "all" else 2
        # Keep the better-ranked architecture when the same package appears twice.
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
        # Continuation lines (leading blank) belong to the previous field. Only Provides is
        # needed among the multi-line fields, so the others (Description, Conffiles) are
        # dropped.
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
    # Debian names shared-library packages lib<soname>; zlib1g is the historical exception.
    # Other packages (dpkg, debconf, data packages) are never bundled by the check.
    return pkg.startswith("lib") or pkg == "zlib1g"


def upstream_version(version: str) -> str:
    """`1:1.18.4-3ubuntu1` -> `1.18.4`: the Debian version without epoch and revision."""
    v = version.split(":", 1)[1] if ":" in version else version
    return v.rsplit("-", 1)[0] if "-" in v else v


def _split_family(
    host_side: Sequence["Relation"], resolver, host: "HostPackages",
    list_excluded: Set[str], bundle_libc: bool, kept_sources: Dict[str, str],
) -> Optional[Tuple[str, str]]:
    """An excluded package that must follow its bundled siblings, as (package, why), or None.

    Only packages `data/excludedeblist` excludes and the check may bundle count, and only
    when the host has none or another upstream release than the index. Two cases:
    an exact pin (`libpangoxft-1.0-0` -> `libpango-1.0-0 (= 1.57.0-1)`), and a package
    from the same source as one the check already bundled (`libpangocairo-1.0-0` once
    `libpango-1.0-0` is bundled). Packages that were never excluded do not start a
    family: bundled libxcb-render0 does not pull in libxcb1, libatomic1 not libstdc++6.
    """
    index = getattr(resolver, "index", None)
    for n, o, v in host_side:
        if n not in list_excluded or not _auto_keepable(n, bundle_libc):
            continue
        have = host.versions.get(n)
        if o == "=":
            if have is None or upstream_version(have) != upstream_version(v):
                return n, f"an exact pin (= {v})"
            continue
        if index is None or not kept_sources:
            continue
        cand, _virtual = index.select_best(n)
        if cand is None or not cand.source or cand.source not in kept_sources:
            continue
        if have is None or upstream_version(have) != upstream_version(cand.version):
            return n, f"{kept_sources[cand.source]} from the same source is bundled"
    return None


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
    # Packages whose relations were already examined. Keeping a package pulls in its own
    # dependencies, so the loop below repeats until a pass bundles nothing new.
    checked: Set[str] = set()
    pins_seen: Set[Tuple[str, str]] = set()  # pins counted once across passes
    kept_sources: Dict[str, str] = {}  # source package -> first package of it the check bundled
    while True:
        wanted: Dict[str, str] = {}
        for name, entry in list(resolver.entries.items()):
            if name in checked:
                continue
            checked.add(name)
            # relations_raw holds the package's Pre-Depends and Depends with their version
            # constraints (the resolver strips versions for its own work).
            for group in parse_relations(entry.relations_raw):
                if any(n in resolver.entries or n in resolver.visited for n, _o, _v in group):
                    continue  # satisfied by the bundle
                # Only relations that point to a package left to the host matter here.
                host_side = [(n, o, v) for n, o, v in group if n in resolver.excluded]
                if not host_side:
                    continue  # unresolved, already reported by the resolver
                # One source package's libraries share private ABI and are released
                # together (libpangoxft-1.0-0 -> libpango-1.0-0 (= 1.57.0-1)). When an exact
                # pin, or a sibling the check already bundled, would split such a family
                # across two upstream releases, bundle the excluded member too (v1.0.53).
                # Another Debian revision of the same upstream version is accepted (cairo
                # 1.18.4-1 on the host, 1.18.4-3 bundled).
                family = _split_family(host_side, resolver, host, list_excluded, bundle_libc,
                                       kept_sources)
                if family is not None:
                    n, why = family
                    wanted.setdefault(n, f"{name} needs {n}, {host.describe(n)}; {why}")
                    continue
                # Otherwise exact pins and upper bounds tie packages of one source together
                # (e.g. libcairo2 = version); they say nothing about a minimum ABI, so they
                # are skipped.
                if all(o in ("=", "<<", "<=") for _n, o, _v in host_side):
                    if (name, str(host_side)) in pins_seen:
                        continue  # already counted in an earlier pass
                    pins_seen.add((name, str(host_side)))
                    result.pins_skipped += 1
                    log.debug("Host check: skipping %s's pin %s", name,
                              " | ".join(f"{n} ({o} {v})" for n, o, v in host_side))
                    continue
                # Any alternative the host meets settles the group. Upper-bound operators are
                # treated as unversioned here for the same reason as above.
                if any(host.satisfies(n, o if o in (">=", ">>", "") else "", v) for n, o, v in host_side):
                    continue
                # Report the first alternative with a lower bound (the one that explains why the
                # host is too old).
                n, o, v = next((r for r in host_side if r[1] not in ("=", "<<", "<=")), host_side[0])
                want = f"{n} ({o} {v})" if o else n
                reason = f"{name} needs {want}, {host.describe(n)}"
                # Three outcomes: a library package excluded only by data/excludedeblist is
                # bundled; a library the host has but too old (driver, glibc, or excluded by the
                # recipe) gets a WARNING; anything else is an INFO line.
                if n in list_excluded and _auto_keepable(n, bundle_libc):
                    wanted.setdefault(n, reason)
                elif (n.startswith("lib") or n == "zlib1g") and n in host.versions:
                    result.host_too_old.setdefault(n, reason)
                else:
                    result.non_library.setdefault(n, reason)
        wanted = {pkg: reason for pkg, reason in wanted.items() if pkg not in result.kept}
        if not wanted:
            break
        for pkg, reason in wanted.items():
            result.kept[pkg] = reason
            log.info("Host check: bundling %s (%s)", pkg, reason)
            resolver.keep_excluded(pkg)
            entry = resolver.entries.get(pkg)
            if entry is not None and entry.source:
                kept_sources.setdefault(entry.source, pkg)
        # A package bundled now can make a family split that packages checked earlier
        # already depended on (gtk3 -> libpangocairo once libpango is bundled): check all again.
        checked.clear()

    # include_debs entries the bundle would not need on this host.
    for pkg in include_debs:
        if pkg not in resolver.entries:
            continue
        # Every version constraint other bundled packages put on this include_debs entry.
        rels = [
            (o, v) for name, entry in resolver.entries.items() if name != pkg
            for group in parse_relations(entry.relations_raw) for n, o, v in group if n == pkg
        ]
        # If the host already meets every lower bound, the recipe's override is not needed on
        # this host (it may still be on an older one).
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
    # Fast path: dpkg-deb lists the data archive directly.
    if shutil.which("dpkg-deb"):
        res = subprocess.run(["dpkg-deb", "-c", str(deb_path)], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            out = res.stdout
    # Fallback for hosts without dpkg-deb: a .deb is an ar archive holding control.tar.* and
    # data.tar.*; extract data.tar.* with ar and list it with tar, using the decompressor its
    # suffix names.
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
        # A listing line ends with the path (and ' -> target' for symlinks); only the basename
        # is kept, directories are skipped.
        path = line.split(" -> ", 1)[0].rsplit(" ", 1)[-1]
        if path and not path.endswith("/"):
            names.add(path.rsplit("/", 1)[-1])
    return names


# ---------------------------------------------------------------------------
# ELF symbols and symbol versions
# ---------------------------------------------------------------------------

# ELF constants (see elf.h): section types of the dynamic symbol table and of the GNU symbol-
# version definition/requirement tables, symbol bindings, and version flags.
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
    """Read the NUL-terminated string at `off` in `buf` (an ELF string table entry)."""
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
                # mmap avoids reading large libraries (hundreds of MB for libLLVM) into memory;
                # an empty file raises ValueError.
                buf = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
            except ValueError:
                return None
    except OSError:
        return None
    try:
        return _parse_elf_symbols(buf)
    # Truncated or malformed files are simply treated as not ELF.
    except (struct.error, IndexError, ValueError):
        return None
    finally:
        buf.close()


def _parse_elf_symbols(buf) -> ElfSymbols:
    """Parse an ELF image held in `buf` (ELF32/ELF64, either byte order).

    Only the section headers are used: `.dynsym` gives the defined and strong undefined
    dynamic symbols, `.gnu.version_d` the version nodes the file defines and
    `.gnu.version_r` the version nodes it needs from each library.
    """
    # e_ident[EI_CLASS] (1 = ELF32, 2 = ELF64) and e_ident[EI_DATA] (1 = little endian).
    is64 = buf[4] == 2
    end = "<" if buf[5] == 1 else ">"
    # e_machine (x86-64, aarch64, ...) at offset 18; class and machine together say whether a
    # host library can stand in for a bundled one.
    machine = struct.unpack_from(end + "H", buf, 18)[0]
    out = ElfSymbols(machine=(buf[4], machine))
    if is64:
        # e_shoff, e_shentsize and e_shnum: where the section header table is, the size of one
        # entry and how many there are.
        shoff = struct.unpack_from(end + "Q", buf, 40)[0]
        shentsize, shnum = struct.unpack_from(end + "HH", buf, 58)
        sh_fmt = end + "IIQQQQIIQQ"
    else:
        shoff = struct.unpack_from(end + "I", buf, 32)[0]
        shentsize, shnum = struct.unpack_from(end + "HH", buf, 46)
        sh_fmt = end + "IIIIIIIIII"
    sections = []
    # The 4096 caps protect against corrupt headers looping for ever.
    for i in range(min(shnum, 4096)):
        _n, s_type, _f, _a, s_off, s_size, s_link, s_info, _al, s_entsize = struct.unpack_from(
            sh_fmt, buf, shoff + i * shentsize)
        sections.append((s_type, s_off, s_size, s_link, s_info, s_entsize))

    def strtab(link: int) -> int:
        """File offset of the string table a section links to (sh_link)."""
        return sections[link][1]

    for s_type, s_off, s_size, s_link, s_info, s_entsize in sections:
        if s_type == _SHT_DYNSYM:
            str_off = strtab(s_link)
            if is64:
                # Elf64_Sym: name, info, other, shndx, value, size (24 bytes); Elf32_Sym orders
                # the fields differently (16 bytes).
                fmt, size = end + "IBBHQQ", 24
            else:
                fmt, size = end + "IIIBBH", 16
            for pos in range(s_off + size, s_off + s_size - size + 1, size):  # entry 0 is null
                if is64:
                    st_name, st_info, _other, st_shndx, _v, _s = struct.unpack_from(fmt, buf, pos)
                else:
                    st_name, _v, _s, st_info, _other, st_shndx = struct.unpack_from(fmt, buf, pos)
                # The upper four bits of st_info are the binding (local, global, weak, unique).
                bind = st_info >> 4
                if not st_name or bind not in (_STB_GLOBAL, _STB_WEAK, _STB_GNU_UNIQUE):
                    continue
                name = _cstr(buf, str_off + st_name)
                # st_shndx 0 (SHN_UNDEF) means the symbol is needed from elsewhere; anything
                # else is defined here. Only strong undefined symbols count, since a weak one
                # may stay unresolved.
                if st_shndx != 0:
                    out.defined.add(name)
                elif bind == _STB_GLOBAL:
                    out.undefined.add(name)
        elif s_type == _SHT_GNU_VERDEF:
            str_off, pos = strtab(s_link), s_off
            for _ in range(min(s_info, 4096)):
                # Elf_Verdef entries form a linked list (vd_next); the first auxiliary entry
                # names the version. The VER_FLG_BASE entry is the file's own soname, not a
                # version node.
                _ver, flags, _ndx, cnt, _hash, aux, nxt = struct.unpack_from(end + "HHHHIII", buf, pos)
                if cnt and not flags & _VER_FLG_BASE:
                    out.verdefs.add(_cstr(buf, str_off + struct.unpack_from(end + "I", buf, pos + aux)[0]))
                if not nxt:
                    break
                pos += nxt
        elif s_type == _SHT_GNU_VERNEED:
            str_off, pos = strtab(s_link), s_off
            for _ in range(min(s_info, 4096)):
                # Elf_Verneed: one entry per needed library (vn_file = its soname), with a
                # linked list of Elf_Vernaux entries naming each version node needed from it.
                # Weak version references are optional and skipped.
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


# A line of `ldconfig -p`: '<tab>libfoo.so.1 (libc6,x86-64) => /lib/x86_64-linux-
# gnu/libfoo.so.1'.
_LDCONFIG_LINE_RE = re.compile(r"^\s*(\S+)\s+\(([^)]*)\)\s+=>\s+(\S+)\s*$")
# Directories searched in addition to the ldconfig cache, also in their multiarch
# subdirectories.
_HOST_LIB_DIRS = ("/lib", "/usr/lib", "/lib64", "/usr/lib64")


class HostLibraries:
    """Finds the host's copy of a library, matching the bundled copy's ELF class/machine."""

    def __init__(self, search: Optional[Callable[[str], List[Path]]] = None) -> None:
        """`search` maps a soname to candidate host paths; tests pass a fake one. The default
        asks the ldconfig cache and the standard library directories.
        """
        self._search = search or self._default_search
        self._cache: Optional[Dict[str, List[Path]]] = None
        self._syms: Dict[Path, Optional[ElfSymbols]] = {}

    def _ldconfig(self) -> Dict[str, List[Path]]:
        """soname -> paths from `ldconfig -p`, run once and cached for the rest of the build."""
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
        """Candidate host paths for `soname`: the ldconfig cache first, then the standard
        directories.
        """
        found = list(self._ldconfig().get(soname, []))
        for base in _HOST_LIB_DIRS:
            b = Path(base)
            found.extend([b / soname] + sorted(b.glob(f"*-linux-gnu*/{soname}")))
        return found

    def symbols(self, path: Path) -> Optional[ElfSymbols]:
        """Symbols of a host library, cached by path."""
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
            # A 32-bit or foreign-architecture copy (multiarch hosts) cannot stand in for the
            # bundled one.
            if syms is not None and syms.machine == machine:
                return cand, syms
        return None


def _shorten(items: Iterable[str], limit: int = 4) -> str:
    """Sorted, comma-separated list for a log line, cut after `limit` items."""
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
    """soname -> the AppDir ELF files that list it in DT_NEEDED."""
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
    # Where each candidate library actually is in the AppDir (first regular file with that name,
    # symlinks resolved).
    present: Dict[str, Path] = {}
    for p in appdir.rglob("*"):
        if p.name in wanted and p.name not in present and p.is_file():
            present[p.name] = p.resolve()
    syms_cache: Dict[Path, Optional[ElfSymbols]] = {}

    def syms(p: Path) -> Optional[ElfSymbols]:
        """Symbols of an AppDir file, cached by path."""
        if p not in syms_cache:
            syms_cache[p] = read_elf_symbols(p)
        return syms_cache[p]

    for soname in sorted(wanted):
        # A library nothing needs (or only needed by itself) is left to the normal prune step.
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
            # Two ways the host's copy can fall short: a missing version node makes the dynamic
            # loader refuse to start the program; a missing symbol (one the bundled copy defines
            # and a bundled file uses) fails at load time or at first call.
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
        # Host-only libraries (drivers, JACK, PipeWire) are never kept, only reported.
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
        # Only libraries the AppDir does not carry, i.e. those the host will supply at run time.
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
    # glibc libraries follow bundle_libc, never the host check.
    excl = {lib for lib in excludelist if not is_glibc(lib)}
    keep: Dict[str, str] = {}
    # Libraries shipped by packages the APT-phase check bundled stay, whatever the symbol
    # comparison would say: the package was bundled because the host's is too old.
    for pkg, deb in sorted(kept_debs.items()):
        for name in sorted(deb_member_names(deb) & excl):
            keep[name] = f"in {pkg}, which the host check bundled"
    # The recipe's include_libs entries are kept anyway; they are only checked so needless ones
    # can be reported.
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
    """`[(path, ElfInfo), ...]` for every ELF file in the AppDir (see report.iter_elf_files)."""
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
