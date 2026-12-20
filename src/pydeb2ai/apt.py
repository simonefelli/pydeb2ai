"""In-memory Debian APT Packages indexer and dependency resolver for pydeb2ai.

Replaces the bash/awk/sed cache.txt pipeline with a fast in-memory index:
  - Supports Packages.gz (gzip), Packages.xz (lzma), and uncompressed Packages
  - Indexes local .deb files via dpkg-deb -f
  - Compares versions using full Debian Policy section 5.6.12 rules (epochs & ~)
  - Resolves both Pre-Depends and Depends, strips :any/:arch qualifiers
  - Supports virtual packages via Provides and smart '|' alternative fallback
  - Respects excludedeblist, recipe exclude, bundle_libc, include_debs, pretend
"""

from dataclasses import dataclass, field
import gzip
import logging
import lzma
from pathlib import Path
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Sequence, Set, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .debver import version_sort_key
from .recipe import Recipe

log = logging.getLogger("pydeb2ai.apt")

LIBC_DEBS = {"libc6", "libc-bin"}
_USER_AGENT = "pydeb2ai/1.0"
_BRACKET_OPT_RE = re.compile(r"\[[^\]]*\]")


@dataclass
class PackageEntry:
    """Metadata for a single Debian binary package (from Packages index or local .deb)."""
    name: str
    version: str
    filename: str
    depends: List[List[str]] = field(default_factory=list)
    provides: List[str] = field(default_factory=list)


def parse_dep_field(raw: str) -> List[List[str]]:
    """Parse a Depends/Pre-Depends string into a list of OR-alternative groups."""
    groups: List[List[str]] = []
    if not raw:
        return groups
    for part in raw.split(","):
        alts: List[str] = []
        for alt in part.split("|"):
            item = re.sub(r"\([^)]*\)", "", alt).strip()
            if not item:
                continue
            item = item.split(":", 1)[0].strip()
            if item and item not in alts:
                alts.append(item)
        if alts:
            groups.append(alts)
    return groups


def parse_provides_field(raw: str) -> List[str]:
    """Parse a Provides string into clean virtual package names."""
    out: List[str] = []
    if not raw:
        return out
    for part in raw.split(","):
        item = re.sub(r"\([^)]*\)", "", part).strip()
        if not item:
            continue
        item = item.split(":", 1)[0].strip()
        if item and item not in out:
            out.append(item)
    return out


def parse_packages_text(text: str, base_url: Optional[str] = None) -> List[PackageEntry]:
    """Parse deb822 Packages index content into PackageEntry objects."""
    entries: List[PackageEntry] = []
    cur: Dict[str, str] = {}

    def flush() -> None:
        """Commit the accumulated RFC-822 stanza as a PackageEntry."""
        pkg = cur.get("Package", "").strip()
        fname = cur.get("Filename", "").strip()
        if pkg and fname:
            full_fname = f"{base_url.rstrip('/')}/{fname.lstrip('/')}" if base_url else fname
            deps = parse_dep_field(cur.get("Pre-Depends", "")) + parse_dep_field(
                cur.get("Depends", "")
            )
            provs = parse_provides_field(cur.get("Provides", ""))
            entries.append(
                PackageEntry(
                    name=pkg,
                    version=cur.get("Version", "").strip(),
                    filename=full_fname,
                    depends=deps,
                    provides=provs,
                )
            )
        cur.clear()

    last_key: Optional[str] = None
    for raw_line in text.splitlines():
        if not raw_line.strip():
            flush()
            last_key = None
            continue
        if raw_line[0] in (" ", "\t") and last_key:
            if last_key in ("Depends", "Pre-Depends", "Provides"):
                cur[last_key] = cur.get(last_key, "") + " " + raw_line.strip()
            continue
        if ":" in raw_line:
            k, v = raw_line.split(":", 1)
            k = k.strip()
            last_key = k
            if k in ("Package", "Version", "Filename", "Depends", "Pre-Depends", "Provides"):
                cur[k] = v.strip()
    flush()
    return entries


def _http_get_bytes(url: str, timeout: int = 60) -> Optional[bytes]:
    """Fetch raw bytes from an HTTP/HTTPS URL with a pydeb2ai User-Agent."""
    req = Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (HTTPError, URLError, TimeoutError) as exc:
        log.debug("HTTP fetch failed for %s: %s", url, exc)
        return None


def download_file(url: str, dest: Path, timeout: int = 120) -> Path:
    """Download a remote URL to dest via atomic .part rename."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        tmp.replace(dest)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return dest


def load_excludedeblist(
    list_path: Path, bundle_libc: bool, include_debs: Sequence[str]
) -> Set[str]:
    """Read excludedeblist honoring bundle_libc and recipe include_debs overrides."""
    excluded: Set[str] = set()
    keep = set(include_debs)
    if not list_path.is_file():
        log.warning("excludedeblist not found at %s", list_path)
        return excluded

    matched_keep = set()
    for raw in list_path.read_text(encoding="utf-8", errors="replace").splitlines():
        pkg = raw.split("#", 1)[0].strip()
        if not pkg:
            continue
        if bundle_libc and pkg in LIBC_DEBS:
            continue
        if pkg in keep:
            matched_keep.add(pkg)
            log.info("Allowing excluded deb package (recipe override): %s", pkg)
            continue
        excluded.add(pkg)
    for pkg in sorted(keep - matched_keep):
        log.debug("include_debs entry not in excludedeblist (no-op): %s", pkg)
    return excluded


def index_local_deb(deb_path: Path) -> Optional[PackageEntry]:
    """Extract control metadata from a local .deb using dpkg-deb -f."""
    res = subprocess.run(
        [
            "dpkg-deb",
            "-f",
            str(deb_path),
            "Package",
            "Version",
            "Depends",
            "Pre-Depends",
            "Provides",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        log.warning("Could not read metadata from %s: %s", deb_path.name, res.stderr.strip())
        return None
    stanza = "\n".join(line for line in res.stdout.splitlines() if line.strip())
    if not stanza:
        log.warning("Empty control metadata from %s", deb_path.name)
        return None
    entries = parse_packages_text(f"{stanza}\nFilename: {deb_path.resolve()}\n")
    if not entries:
        log.warning("Failed to parse control metadata from %s", deb_path.name)
        return None
    return entries[0]


def deb_arch_from_system(arch: str) -> str:
    """Map a Linux uname/AppImage arch (e.g. x86_64) to Debian arch (e.g. amd64)."""
    mapping = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "i686": "i386",
        "i386": "i386",
        "armv7l": "armhf",
        "armhf": "armhf",
    }
    if arch not in mapping:
        raise ValueError(f"Unsupported architecture: {arch}")
    return mapping[arch]


def parse_source_line(line: str) -> Optional[Tuple[str, str, List[str]]]:
    """Parse an APT 'deb [opts] URL dist comp1 comp2...' line."""
    clean = line.strip()
    if not clean or clean.startswith("#"):
        return None
    if not clean.startswith("deb "):
        return None
    rest = clean[4:].strip()
    rest = _BRACKET_OPT_RE.sub("", rest).strip()
    parts = rest.split()
    if len(parts) < 2:
        return None
    base_url = parts[0]
    if base_url.startswith("file:"):
        return None
    dist_name = parts[1]
    components = parts[2:]
    return base_url, dist_name, components


class AptIndex:
    """In-memory index of Debian packages and virtual Provides."""

    def __init__(self) -> None:
        self.by_name: Dict[str, List[PackageEntry]] = {}
        self.by_provides: Dict[str, List[PackageEntry]] = {}

    def add_entry(self, entry: PackageEntry) -> None:
        self.by_name.setdefault(entry.name, []).append(entry)
        for prov in entry.provides:
            self.by_provides.setdefault(prov, []).append(entry)

    def add_entries(self, entries: Sequence[PackageEntry]) -> None:
        for entry in entries:
            self.add_entry(entry)

    def fetch_index_dir(self, idx_dir: str, base_url: str) -> int:
        """Fetch Packages.xz -> Packages.gz -> Packages from idx_dir and index entries."""
        candidates = [
            (f"{idx_dir}/Packages.xz", "xz"),
            (f"{idx_dir}/Packages.gz", "gz"),
            (f"{idx_dir}/Packages", "plain"),
        ]
        for url, fmt in candidates:
            raw = _http_get_bytes(url)
            if not raw:
                continue
            try:
                if fmt == "gz":
                    text = gzip.decompress(raw).decode("utf-8", errors="replace")
                elif fmt == "xz":
                    text = lzma.decompress(raw).decode("utf-8", errors="replace")
                else:
                    text = raw.decode("utf-8", errors="replace")
            except Exception as exc:
                log.debug("Failed to decompress %s: %s", url, exc)
                continue
            entries = parse_packages_text(text, base_url=base_url)
            self.add_entries(entries)
            log.debug("Indexed %d entries from %s", len(entries), url)
            return len(entries)
        log.debug("No Packages index found at %s", idx_dir)
        return 0

    def update_from_sources(self, sources: Sequence[str], deb_arch: str) -> int:
        """Download and index all remote APT sources."""
        total = 0
        for line in sources:
            parsed = parse_source_line(line)
            if not parsed:
                continue
            base_url, dist_name, components = parsed
            if dist_name == "/":
                log.info("Caching %s / ...", base_url)
                total += self.fetch_index_dir(base_url.rstrip("/"), base_url)
            else:
                for comp in components:
                    log.info("Caching %s %s %s ...", base_url, dist_name, comp)
                    idx_dir = f"{base_url.rstrip('/')}/dists/{dist_name}/{comp}/binary-{deb_arch}"
                    total += self.fetch_index_dir(idx_dir, base_url)
        return total

    def select_best(
        self, pkg_name: str, exact_version: Optional[str] = None
    ) -> Tuple[Optional[PackageEntry], bool]:
        """Return (best PackageEntry, is_virtual) for pkg_name."""
        direct = self.by_name.get(pkg_name, [])
        if direct:
            return self._pick_version(direct, exact_version), False
        virtual = self.by_provides.get(pkg_name, [])
        if virtual:
            return self._pick_version(virtual, exact_version), True
        return None, False

    @staticmethod
    def _pick_version(
        candidates: Sequence[PackageEntry], exact_version: Optional[str]
    ) -> Optional[PackageEntry]:
        """Select the exact or highest-versioned PackageEntry for `name` using debver."""
        if not candidates:
            return None
        if exact_version:
            for c in candidates:
                if c.version == exact_version:
                    return c
            return None
        return max(candidates, key=lambda e: version_sort_key(e.version))


class AptResolver:
    """Recursive dependency resolver and caching .deb downloader."""

    def __init__(
        self,
        index: AptIndex,
        work_dir: Path,
        excluded: Set[str],
        dry_run: bool = False,
    ) -> None:
        self.index = index
        self.work_dir = work_dir
        self.excluded = set(excluded)
        self.dry_run = dry_run
        self.visited: Set[str] = set()
        self.active_debs: List[str] = []
        self._active_set: Set[str] = set()
        self.unresolved: List[str] = []

    def mark_active_deb(self, deb_filename: str) -> None:
        """Record a .deb path in the ordered, deduplicated active extraction list."""
        if deb_filename and deb_filename not in self._active_set:
            self._active_set.add(deb_filename)
            self.active_debs.append(deb_filename)

    def resolve_and_download(self, raw_pkg: str) -> None:
        """Resolve raw_pkg (supports 'name=version' and ':arch') and its transitive deps."""
        if "=" in raw_pkg:
            pkg_name, exact_ver = raw_pkg.split("=", 1)
        else:
            pkg_name, exact_ver = raw_pkg, None
        pkg_name = pkg_name.split(":", 1)[0].strip()
        if not pkg_name:
            return
        if pkg_name in self.excluded or pkg_name in self.visited:
            return

        entry, is_virtual = self.index.select_best(pkg_name, exact_ver)
        self.visited.add(pkg_name)

        if entry is None:
            log.warning("Unresolved package (virtual or missing from repo): %s", raw_pkg)
            self.unresolved.append(raw_pkg)
            return

        if is_virtual:
            log.info("RESOLVED VIRTUAL: %s -> %s (%s)", pkg_name, entry.name, entry.version)
            if entry.name in self.excluded or entry.name in self.visited:
                return
            self.visited.add(entry.name)

        self._acquire_entry(entry)

        for alt_group in entry.depends:
            self._resolve_alt_group(alt_group)

    def _resolve_alt_group(self, alts: List[str]) -> None:
        for alt in alts:
            if alt in self.excluded or alt in self.visited:
                return
        for alt in alts:
            entry, _ = self.index.select_best(alt)
            if entry is not None:
                self.resolve_and_download(alt)
                return
        if alts:
            self.resolve_and_download(alts[0])

    def _acquire_entry(self, entry: PackageEntry) -> None:
        deb_filename = Path(entry.filename).name
        log.info("PACKAGE: %s (%s)", entry.name, entry.version)
        local_dest = self.work_dir / deb_filename
        is_local = not entry.filename.startswith(("http://", "https://", "ftp://"))

        if local_dest.is_file() or (is_local and Path(entry.filename).is_file()):
            log.debug("  CACHED: %s (skipping download)", deb_filename)
        elif self.dry_run:
            log.info("  [dry-run] WOULD DOWNLOAD: %s", entry.filename)
        else:
            log.info("  DOWNLOADING: %s", entry.filename)
            download_file(entry.filename, local_dest)

        self.mark_active_deb(deb_filename)


def acquire_github_releases(ghreleases: Sequence[str], work_dir: Path, dry_run: bool = False) -> List[str]:
    """Fetch matching x86_64/amd64 .deb assets from GitHub release pages."""
    fetched: List[str] = []
    for repo in ghreleases:
        url = f"https://github.com/{repo}/releases/"
        raw = _http_get_bytes(url)
        if not raw:
            log.warning("Could not fetch GitHub releases page: %s", url)
            continue
        html = raw.decode("utf-8", errors="replace")
        deb_links = re.findall(r'href="([^"]+\.deb)"', html)
        chosen = None
        for token in ("x86_64", "amd64", "x64", "linux64"):
            for link in deb_links:
                if token in link:
                    chosen = link
                    break
            if chosen:
                break
        if not chosen:
            log.warning("No matching amd64/x86_64 .deb found on %s", url)
            continue
        full_url = chosen if chosen.startswith("http") else f"https://github.com{chosen}"
        fname = Path(chosen).name
        dest = work_dir / fname
        if not dest.is_file() and not dry_run:
            log.info("Downloading GitHub release asset: %s", full_url)
            download_file(full_url, dest)
        fetched.append(fname)
    return fetched


def acquire_recipe_debs(
    debs: Sequence[str], work_dir: Path, start_dir: Path, dry_run: bool = False
) -> List[Path]:
    """Resolve/copy local .deb files or download remote .deb URLs in ingredients.debs.

    Returns Paths pointing to the readable .deb file on disk (during --dry-run,
    local .deb paths point directly to their original location so they can be
    indexed read-only without copying or creating work_dir).
    """
    acquired: List[Path] = []
    for item in debs:
        deb_name = Path(item).name
        dest = work_dir / deb_name
        if item.startswith(("http://", "https://", "ftp://")):
            if not dest.is_file():
                if dry_run:
                    log.info("[dry-run] WOULD DOWNLOAD deb: %s", item)
                else:
                    log.info("Downloading deb: %s", item)
                    download_file(item, dest)
            acquired.append(dest)
        else:
            src = Path(item)
            if not src.is_file():
                alt_src = start_dir / item
                if alt_src.is_file():
                    src = alt_src
                else:
                    raise FileNotFoundError(f"Local .deb not found: {item}")
            if dry_run:
                acquired.append(src.resolve())
            else:
                if not dest.exists() or src.resolve() != dest.resolve():
                    shutil.copy2(src, dest)
                acquired.append(dest.resolve())
    return acquired


def build_sources_list(recipe: Recipe) -> List[str]:
    """Expand PPAs and sources into a unified list of deb source lines."""
    sources: List[str] = []
    for ppa in recipe.ingredients.ppas:
        sources.append(f"deb http://ppa.launchpad.net/{ppa}/ubuntu/ {recipe.ingredients.dist} main")
    sources.extend(recipe.ingredients.sources)
    return sources
