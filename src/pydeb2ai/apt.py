"""In-memory Debian APT Packages indexer and dependency resolver for pydeb2ai.

Replaces legacy bash/awk/sed cache.txt pipelines with a fast in-memory index:
  - Supports Packages.xz (preferred, smaller download), Packages.gz, and plain Packages
  - Indexes local .deb files directly via `dpkg-deb -f`
  - Compares versions using full Debian Policy §5.6.12 rules (epochs and `~`)
  - Resolves both Pre-Depends and Depends, stripping `:any` / `:arch` qualifiers
  - Resolves virtual packages via `Provides` and picks the first available `|` alternative
  - Honors `data/excludedeblist`, recipe `exclude:`, `bundle_libc:`, `include_debs:`, `pretend:`
  - Downloads the resolved .debs and the Packages indexes several at a time (v1.0.56)
"""

from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
import gzip
import hashlib
import http.client
import json
import logging
import os
import lzma
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Dict, List, Optional, Sequence, Set, Tuple
from urllib.request import Request, urlopen

from .debver import version_sort_key
from .release import ReleaseInfo, ReleaseVerificationError, expected_index_sums, fetch_release
from .lists import glibc_debs
from .recipe import Recipe

log = logging.getLogger("pydeb2ai.apt")

# Core glibc packages unblocked automatically when `bundle_libc: true` is active: the
# `[glibc]` section of data/excludedeblist (v1.0.57, lists.py).
LIBC_DEBS = set(glibc_debs())
# Sent with every HTTP request; some mirrors and the GitHub API refuse requests without a User-
# Agent.
_USER_AGENT = "pydeb2ai/1.0"
# Strips APT source options such as `[arch=amd64 signed-by=...]` from `deb ...` lines.
_BRACKET_OPT_RE = re.compile(r"\[[^\]]*\]")
# Matches version constraints such as `(>= 2.38)` or `(= 6.8.2)` in deb822 relation fields.
_VERSION_CONSTRAINT_RE = re.compile(r"\([^)]*\)")
# URL schemes treated as remote downloads (everything else is a local filesystem path).
REMOTE_URL_PREFIXES = ("http://", "https://", "ftp://")
# Network failures `urlopen()` can raise: URLError/HTTPError/TimeoutError/ConnectionResetError
# are all OSError subclasses, while truncated bodies raise http.client.IncompleteRead.
_NETWORK_ERRORS = (OSError, http.client.HTTPException)
# How many .debs and Packages indexes are downloaded at the same time (v1.0.56, `--jobs`).
# Most .debs are small, so a sequential build spends its time waiting for each request to
# start; 6 connections to one mirror is about what browsers open per host.
DEFAULT_DOWNLOAD_JOBS = 6
# A .deb download that fails with a network error is tried this many more times, after a
# short pause, before the build stops (a reset connection among hundreds is not rare).
DOWNLOAD_RETRIES = 2


def read_list_file(path: Path) -> List[str]:
    """Return the non-empty entries of a `#`-commented list file (one entry per line).

    Shared by `data/excludedeblist`, `data/excludelist`, and the `--draft` filters so
    all three parse comments and blank lines identically. Returns `[]` if missing.
    """
    if not path.is_file():
        return []
    entries: List[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        # Everything after '#' is a comment, whole-line or trailing.
        item = raw.split("#", 1)[0].strip()
        # `[name]` lines start a section (v1.0.57, see lists.py); they are not entries.
        if item and not (item.startswith("[") and item.endswith("]")):
            entries.append(item)
    return entries


def _clean_relation_token(token: str) -> str:
    """Strip version constraints and multi-arch qualifiers from one relation token.

    `"libc6 (>= 2.38)"` -> `"libc6"`, `"python3:any"` -> `"python3"`. Version
    constraints are dropped on purpose: one APT suite targets a single ABI, so the
    newest candidate in the index is always the one we want.
    """
    item = _VERSION_CONSTRAINT_RE.sub("", token).strip()
    return item.split(":", 1)[0].strip()


@dataclass
class PackageEntry:
    """Metadata for a single Debian binary package (remote Packages index or local .deb)."""
    name: str
    version: str
    # Full download URL (index base URL + the index's Filename:) or, for a local .deb, its
    # absolute path.
    filename: str
    # Pre-Depends + Depends as OR groups of bare package names (versions stripped).
    depends: List[List[str]] = field(default_factory=list)
    provides: List[str] = field(default_factory=list)
    # Only used by --draft, to list what the app recommends but the draft did not add.
    recommends: List[List[str]] = field(default_factory=list)
    # Source package name (the `Source:` field without its version; defaults to the
    # package name). --draft uses it to find the app's sibling packages (obs-studio ->
    # libobs0t64, obs-plugins) that carry its libraries, plugins and helpers.
    source: str = ""
    # `SHA256:` of the .deb from the Packages index (v1.0.47); empty for local .debs.
    sha256: str = ""
    # `Size:` of the .deb in bytes from the Packages index (v1.0.56, for the download
    # summary); 0 when unknown.
    size: int = 0
    # Raw `Pre-Depends:` + `Depends:` text with its version constraints (v1.0.48), for
    # the host check (hostcheck.py), which compares them with the host's packages.
    relations_raw: str = ""


def parse_dep_field(raw: str) -> List[List[str]]:
    """Parse a Depends/Pre-Depends field into a list of OR-alternative groups.

    Example: "mpv | mplayer, libc6 (>= 2.38), python3:any"
             -> [["mpv", "mplayer"], ["libc6"], ["python3"]]
    """
    groups: List[List[str]] = []
    if not raw:
        return groups
    for part in raw.split(","):
        alts: List[str] = []
        for alt in part.split("|"):
            item = _clean_relation_token(alt)
            if item and item not in alts:
                alts.append(item)
        if alts:
            groups.append(alts)
    return groups


def parse_provides_field(raw: str) -> List[str]:
    """Parse a deb822 Provides field into clean, deduplicated virtual package names."""
    out: List[str] = []
    if not raw:
        return out
    for part in raw.split(","):
        # Versioned provides such as `(= 6.8.2)` are reduced to the bare virtual name.
        item = _clean_relation_token(part)
        if item and item not in out:
            out.append(item)
    return out


def parse_packages_text(text: str, base_url: Optional[str] = None) -> List[PackageEntry]:
    """Parse deb822 `Packages` index content into PackageEntry objects.

    Only retains the fields needed for resolution (`Package`, `Version`, `Filename`,
    `Pre-Depends`, `Depends`, `Provides`, `Recommends`, `SHA256`) to keep memory usage low even on Debian's
    ~70,000-entry `main` index.
    """
    entries: List[PackageEntry] = []
    cur: Dict[str, str] = {}

    def flush() -> None:
        """Commit the accumulated RFC-822 stanza as a PackageEntry."""
        pkg = cur.get("Package", "").strip()
        fname = cur.get("Filename", "").strip()
        if pkg and fname:
            # Filename: is relative to the archive root (pool/main/...), so join it with the
            # source's base URL.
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
                    recommends=parse_dep_field(cur.get("Recommends", "")),
                    # Source: may carry a version in parentheses when it differs from the
                    # binary's ('Source: foo (1.2-3)').
                    source=cur.get("Source", "").split("(", 1)[0].strip() or pkg,
                    sha256=cur.get("SHA256", "").strip().lower(),
                    size=int(cur["Size"]) if cur.get("Size", "").isdigit() else 0,
                    relations_raw=", ".join(
                        r for r in (cur.get("Pre-Depends", "").strip(), cur.get("Depends", "").strip()) if r
                    ),
                )
            )
        cur.clear()

    last_key: Optional[str] = None
    for raw_line in text.splitlines():
        if not raw_line.strip():
            flush()
            last_key = None
            continue
        # RFC-822 / deb822 continuation lines start with space or tab and belong
        # to the previous field header (common for long Depends lists).
        if raw_line[0] in (" ", "\t") and last_key:
            if last_key in ("Depends", "Pre-Depends", "Provides", "Recommends"):
                cur[last_key] = cur.get(last_key, "") + " " + raw_line.strip()
            continue
        if ":" in raw_line:
            k, v = raw_line.split(":", 1)
            k = k.strip()
            last_key = k
            # Keep only the fields the resolver and --draft use; Description and the other
            # fields would only cost memory.
            if k in ("Package", "Source", "Version", "Filename", "Depends", "Pre-Depends", "Provides",
                     "Recommends", "SHA256", "Size"):
                cur[k] = v.strip()
    flush()
    return entries


class ChecksumMismatchError(RuntimeError):
    """A downloaded .deb does not match the SHA256 of its Packages index entry."""


def file_sha256(path: Path) -> str:
    """Hex SHA256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class SourceUnreachableError(RuntimeError):
    """An APT source line (PPA, `sources:` entry) gave no Packages index at all."""


def _http_get_bytes(
    url: str, timeout: int = 60, errors: Optional[List[str]] = None
) -> Optional[bytes]:
    """Fetch raw bytes from an HTTP/HTTPS URL, returning None on network/HTTP error.

    When `errors` is given, the reason of a failure is appended to it.
    """
    req = Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except _NETWORK_ERRORS as exc:
        # Missing indexes (404 on Packages.xz -> try .gz) are expected, so log at DEBUG.
        log.debug("HTTP fetch failed for %s: %s", url, exc)
        if errors is not None:
            errors.append(str(exc))
        return None


def download_file(url: str, dest: Path, timeout: int = 120) -> Path:
    """Download a remote URL to `dest` atomically via a `.part` temporary file.

    Using `.part` + `Path.replace()` guarantees interrupted downloads never leave
    behind a truncated `.deb` or runtime binary that future cached builds would trust.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
            shutil.copyfileobj(resp, out)
        # rename() is atomic on one filesystem: dest is either the old file or the complete new
        # one.
        tmp.replace(dest)
    # Any failure (network, disk full, Ctrl+C) removes the partial file, then re-raises.
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    return dest


def _download_with_retries(url: str, dest: Path, retries: int = DOWNLOAD_RETRIES) -> Path:
    """download_file(), tried `retries` more times after a network error (v1.0.56)."""
    for attempt in range(retries + 1):
        try:
            return download_file(url, dest)
        except _NETWORK_ERRORS as exc:
            if attempt == retries:
                raise
            log.warning("Download of %s failed (%s); trying again", url, exc)
            time.sleep(1 + attempt)
    return dest


def _format_mib(size: int) -> str:
    """Byte count as `12.3 MiB` for the download summary."""
    return f"{size / (1 << 20):.1f} MiB"


def load_excludedeblist(
    list_path: Path, bundle_libc: bool, include_debs: Sequence[str]
) -> Set[str]:
    """Load `data/excludedeblist`, honoring `bundle_libc` and recipe `include_debs` overrides.

    Logs an INFO line when an override actively unblocks an excluded package, and
    a DEBUG notice if an `include_debs` entry wasn't excluded in the first place.
    """
    excluded: Set[str] = set()
    keep = set(include_debs)
    if not list_path.is_file():
        log.warning("excludedeblist not found at %s", list_path)
        return excluded

    # include_debs entries that really unblocked something, to report the others as no-ops.
    matched_keep = set()
    for pkg in read_list_file(list_path):
        # Never block libc6 / libc-bin when bundling the target distro's glibc.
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
    """Extract control metadata from a local `.deb` file using `dpkg-deb -f`."""
    res = subprocess.run(
        [
            "dpkg-deb",
            "-f",
            str(deb_path),
            "Package",
            "Source",
            "Version",
            "Depends",
            "Pre-Depends",
            "Provides",
            "Recommends",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        log.warning("Could not read metadata from %s: %s", deb_path.name, res.stderr.strip())
        return None
    # dpkg-deb -f prints 'Field: value' lines; drop empty lines so the stanza is not split in
    # two (v1.0.2 fix).
    stanza = "\n".join(line for line in res.stdout.splitlines() if line.strip())
    if not stanza:
        log.warning("Empty control metadata from %s", deb_path.name)
        return None
    # Synthesize a Filename: line pointing to the resolved local path so the resolver
    # treats cached local .debs uniformly alongside remote pool URLs.
    entries = parse_packages_text(f"{stanza}\nFilename: {deb_path.resolve()}\n")
    if not entries:
        log.warning("Failed to parse control metadata from %s", deb_path.name)
        return None
    return entries[0]


def deb_arch_from_system(arch: str) -> str:
    """Map a Linux uname/AppImage arch (e.g. `x86_64`) to its Debian name (`amd64`)."""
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
    """Parse an APT `deb [opts] URL dist comp1 comp2...` source line.

    Returns None for comments, blank lines, `deb-src` entries, or `file:` URLs.
    """
    clean = line.strip()
    if not clean or clean.startswith("#"):
        return None
    if not clean.startswith("deb "):
        return None
    rest = clean[4:].strip()
    # Options such as [arch=amd64 signed-by=...] are dropped: the architecture comes from the
    # build and index signatures are not checked.
    rest = _BRACKET_OPT_RE.sub("", rest).strip()
    parts = rest.split()
    if len(parts) < 2:
        return None
    base_url = parts[0]
    # file: repositories are not supported; local .debs go in ingredients.debs instead.
    if base_url.startswith("file:"):
        return None
    dist_name = parts[1]
    components = parts[2:]
    return base_url, dist_name, components


def read_index_dir(
    idx_dir: str, base_url: str, expected: Optional[Dict[str, str]] = None
) -> Tuple[Optional[List[PackageEntry]], str]:
    """Download and parse `Packages.xz` -> `Packages.gz` -> `Packages` from `idx_dir`.

    Tries `.xz` first because modern Debian/Ubuntu repos publish `.xz` and it is
    substantially smaller than `.gz` (avoiding extra 404 round-trips on security/updates).
    Returns (entries, "") or (None, reason). It touches no shared state, so several
    index directories can be read at the same time (v1.0.56).

    `expected` (v1.0.65) maps file URLs to the SHA256 the signed InRelease lists: such a
    file must match, or ReleaseVerificationError stops the build; files the list does not
    name are skipped when it names another one of the directory.
    """
    candidates = [
        (f"{idx_dir}/Packages.xz", "xz"),
        (f"{idx_dir}/Packages.gz", "gz"),
        (f"{idx_dir}/Packages", "plain"),
    ]
    errors: List[str] = []
    # The first index that downloads and decompresses wins; failures are collected so an
    # unreachable source can say why.
    signed = {url for url, _fmt in candidates if expected and url in expected}
    for url, fmt in candidates:
        if signed and url not in signed:
            continue
        raw = _http_get_bytes(url, errors=errors)
        if raw is None:
            continue
        if url in signed:
            got = hashlib.sha256(raw).hexdigest()
            if got != expected[url]:
                # v1.1.8: while a mirror syncs, InRelease can already be new and the
                # Packages file still old (deb.debian.org's trixie-backports on
                # 2026-12-25). APT reads indexes by hash for this reason, and Debian and
                # Ubuntu publish them so (Acquire-By-Hash: yes); try that copy once.
                by_hash = f"{url.rsplit('/', 1)[0]}/by-hash/SHA256/{expected[url]}"
                again = _http_get_bytes(by_hash, errors=[])
                if again is not None and hashlib.sha256(again).hexdigest() == expected[url]:
                    log.info("%s did not match the signed InRelease (the mirror is syncing); "
                             "used its by-hash copy", url)
                    raw, got = again, expected[url]
            if got != expected[url]:
                raise ReleaseVerificationError(
                    f"{url}: SHA256 {got} differs from the signed InRelease ({expected[url]}); "
                    "the mirror or the connection returned another file. The build stops here.")
        try:
            if fmt == "gz":
                text = gzip.decompress(raw).decode("utf-8", errors="replace")
            elif fmt == "xz":
                text = lzma.decompress(raw).decode("utf-8", errors="replace")
            else:
                text = raw.decode("utf-8", errors="replace")
        except Exception as exc:
            log.debug("Failed to decompress %s: %s", url, exc)
            errors.append(f"cannot decompress {url.rsplit('/', 1)[-1]}: {exc}")
            continue
        entries = parse_packages_text(text, base_url=base_url)
        log.debug("Indexed %d entries from %s", len(entries), url)
        return entries, ""
    return None, (errors[-1] if errors else "no Packages index")


def _log_release_results(plan, releases) -> None:
    """One INFO line for the verified source lines, one per line that could not be verified."""
    good = [line for (line, *_rest), rel in zip(plan, releases) if rel is not None and rel.verified]
    if good:
        log.info("Signed indexes: InRelease signature OK for %d of %d source line(s); their "
                 "Packages files are checked against it", len(good), len(plan))
    for (line, *_rest), rel in zip(plan, releases):
        if rel is not None and not rel.verified:
            log.info("Signed indexes: not verified, %s: %s", rel.reason, line.strip())


def _run_parallel(func, items: Sequence, jobs: int) -> List:
    """Return `[func(item) for item in items]`, running up to `jobs` calls at once.

    Results keep the order of `items`. The first exception stops the rest: calls not yet
    started are cancelled, running ones are waited for, then the exception is raised.
    """
    jobs = max(1, min(jobs, len(items)))
    if jobs == 1:
        return [func(item) for item in items]
    pool = ThreadPoolExecutor(max_workers=jobs, thread_name_prefix="pydeb2ai-dl")
    try:
        futures = [pool.submit(func, item) for item in items]
        done, _pending = wait(futures, return_when=FIRST_EXCEPTION)
        for fut in futures:
            if fut in done and fut.exception() is not None:
                raise fut.exception()
        return [fut.result() for fut in futures]
    finally:
        # On an error (or Ctrl+C) drop the queued calls; the running ones finish their
        # current file first (download_file() never leaves a partial .deb behind).
        pool.shutdown(wait=True, cancel_futures=True)


class AptIndex:
    """In-memory index of Debian binary packages and virtual `Provides` mappings."""

    def __init__(self) -> None:
        """Start with an empty index; sources and local .debs are added later."""
        # One name can have several entries: the same package from several sources (main
        # archive, PPA, updates) at different versions.
        self.by_name: Dict[str, List[PackageEntry]] = {}
        self.by_provides: Dict[str, List[PackageEntry]] = {}
        # (idx_dir, reason) of every index directory where no Packages file could be read.
        self.missing_indexes: List[Tuple[str, str]] = []
        # The InRelease check of every source line read (v1.0.65).
        self.releases: List[ReleaseInfo] = []

    def add_entry(self, entry: PackageEntry) -> None:
        """Register `entry` under its real package name and any virtual names it provides."""
        self.by_name.setdefault(entry.name, []).append(entry)
        for prov in entry.provides:
            self.by_provides.setdefault(prov, []).append(entry)

    def add_entries(self, entries: Sequence[PackageEntry]) -> None:
        """Bulk-register multiple PackageEntry objects."""
        for entry in entries:
            self.add_entry(entry)

    def fetch_index_dir(self, idx_dir: str, base_url: str) -> int:
        """Fetch the Packages index of `idx_dir` (see read_index_dir()) and index it.

        Returns the number of entries added; an index that cannot be read is recorded in
        `missing_indexes` and counts 0.
        """
        entries, reason = read_index_dir(idx_dir, base_url)
        return self._register_index(idx_dir, entries, reason)

    def _register_index(
        self, idx_dir: str, entries: Optional[List[PackageEntry]], reason: str
    ) -> int:
        """Add the entries read from `idx_dir`, or record why it gave none."""
        if entries is None:
            log.debug("No Packages index found at %s (%s)", idx_dir, reason)
            self.missing_indexes.append((idx_dir, reason))
            return 0
        self.add_entries(entries)
        return len(entries)

    def update_from_sources(
        self, sources: Sequence[str], deb_arch: str, jobs: int = DEFAULT_DOWNLOAD_JOBS,
        verify: Optional[bool] = None,
    ) -> int:
        """Download and index all remote APT source lines for `deb_arch`.

        A source line none of whose index directories can be read (host down, proxy
        refusal, PPA name typo, PPA without builds for the dist) raises
        SourceUnreachableError once every line has been tried: going on would silently
        resolve its packages from the other sources, e.g. the main archive's older
        version instead of the PPA's. A line where only some components are missing
        logs a WARNING and the build continues.

        The index directories of all lines are downloaded `jobs` at a time (v1.0.56), then
        added in source-line order, so the result is the same as reading them one by one.

        Since v1.0.65 each line's InRelease is checked first (`release.py`): a verified
        line's Packages files must match the signed SHA256 list. `verify=None` follows
        `PYDEB2AI_NO_VERIFY_RELEASE`; False skips the check.
        """
        if verify is None:
            verify = os.environ.get("PYDEB2AI_NO_VERIFY_RELEASE", "").lower() not in ("1", "true", "yes")
        # (source line, its index directories, base URL) of every usable line.
        plan: List[Tuple[str, List[str], str]] = []
        for line in sources:
            parsed = parse_source_line(line)
            if not parsed:
                continue
            base_url, dist_name, components = parsed
            if dist_name == "/":
                # Flat APT repository layout (e.g. third-party repos with Packages at root).
                idx_dirs = [base_url.rstrip("/")]
                log.info("Caching %s / ...", base_url)
            else:
                idx_dirs = [
                    f"{base_url.rstrip('/')}/dists/{dist_name}/{comp}/binary-{deb_arch}"
                    for comp in components
                ]
                for comp in components:
                    log.info("Caching %s %s %s ...", base_url, dist_name, comp)
            plan.append((line, idx_dirs, base_url, dist_name))

        # The signed InRelease of every line first (v1.0.65), several at a time.
        releases: List[Optional[ReleaseInfo]] = [None] * len(plan)
        if verify and plan:
            releases = _run_parallel(
                lambda job: fetch_release(job[0], job[2], job[3], _http_get_bytes), plan, jobs)
            self.releases.extend(r for r in releases if r is not None)
            _log_release_results(plan, releases)

        # Download every index directory, several at a time; results keep plan order.
        todo = []
        for (_line, idx_dirs, base_url, _dist), rel in zip(plan, releases):
            sums = expected_index_sums(rel, idx_dirs) if rel is not None and rel.verified else None
            todo.extend((idx_dir, base_url, sums) if sums else (idx_dir, base_url) for idx_dir in idx_dirs)
        results = _run_parallel(lambda job: read_index_dir(*job), todo, jobs)

        total = 0
        failed: List[Tuple[str, List[Tuple[str, str]]]] = []
        pos = 0
        for line, idx_dirs, _base_url, _dist in plan:
            missing: List[Tuple[str, str]] = []
            # Index every component; missing_indexes grows with each one that has no Packages
            # file.
            for idx_dir in idx_dirs:
                entries, reason = results[pos]
                pos += 1
                before = len(self.missing_indexes)
                total += self._register_index(idx_dir, entries, reason)
                missing.extend(self.missing_indexes[before:])
            # Not one component could be read: the whole line is unreachable (raised after all
            # lines are tried, so every broken line is reported at once).
            if idx_dirs and len(missing) == len(idx_dirs):
                failed.append((line.strip(), missing))
            else:
                for idx_dir, reason in missing:
                    log.warning("No Packages index at %s (%s); continuing without it", idx_dir, reason)
        if failed:
            raise SourceUnreachableError(_unreachable_message(failed))
        return total

    def select_best(
        self, pkg_name: str, exact_version: Optional[str] = None
    ) -> Tuple[Optional[PackageEntry], bool]:
        """Return `(best PackageEntry, is_virtual)` for `pkg_name`.

        Prefers exact package names over virtual `Provides` providers, matching APT.
        """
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
        """Select the exact pinned version or the highest Debian version using `debver`."""
        if not candidates:
            return None
        # A recipe pin ('name=version') must match exactly, otherwise the package counts as
        # unresolved.
        if exact_version:
            for c in candidates:
                if c.version == exact_version:
                    return c
            return None
        return max(candidates, key=lambda e: version_sort_key(e.version))


class AptResolver:
    """Recursive dependency resolver and caching `.deb` downloader.

    Maintains `active_debs` as an ordered, deduplicated list of `.deb` filenames
    belonging to the current build so stale `.deb`s sitting in `work_dir` from an
    older recipe never leak into the freshly built AppDir.

    Since v1.0.56 resolving only queues the `.deb`s that are not cached yet;
    `download_pending()` then downloads them several at a time. Nothing in the
    resolution needs the files themselves (Depends come from the index).
    """

    def __init__(
        self,
        index: AptIndex,
        work_dir: Path,
        excluded: Set[str],
        dry_run: bool = False,
        shared_cache: Optional[Path] = None,
    ) -> None:
        """`excluded` are the packages left to the host (exclude lists and the recipe's
        `exclude:`/`pretend:`); `dry_run` resolves without downloading anything.

        `shared_cache` (v1.0.64) is a directory of SHA256-checked .debs shared by every
        recipe (`~/.cache/pydeb2ai/debs`): a .deb another app's build already downloaded
        is linked from there instead of downloaded again, and new downloads are added."""
        self.index = index
        self.shared_cache = shared_cache
        # .debs taken from the shared cache instead of downloaded (v1.0.64).
        self.from_shared = 0
        self.work_dir = work_dir
        self.excluded = set(excluded)
        self.dry_run = dry_run
        # Package names (real and virtual) already handled, so each is resolved once and
        # dependency cycles end.
        self.visited: Set[str] = set()
        self.active_debs: List[str] = []
        self._active_set: Set[str] = set()
        # Names no source provides, reported at the end of the APT phase.
        self.unresolved: List[str] = []
        # Remote .debs whose SHA256 matched the Packages index (v1.0.47).
        self.verified = 0
        # Every package entry acquired for this build, by package name (v1.0.48 host check).
        self.entries: Dict[str, PackageEntry] = {}
        # Remote .debs still to download, in resolution order (v1.0.56): (entry, dest, check).
        self.pending: List[Tuple[PackageEntry, Path, bool]] = []
        self._pending_dests: Set[Path] = set()

    def mark_active_deb(self, deb_filename: str) -> None:
        """Record a `.deb` filename in the ordered, deduplicated active extraction list."""
        if deb_filename and deb_filename not in self._active_set:
            self._active_set.add(deb_filename)
            self.active_debs.append(deb_filename)

    def resolve_and_download(self, raw_pkg: str) -> None:
        """Resolve `raw_pkg` (supports `name=version` and `:arch`) and its transitive deps.

        The `.deb`s that are not cached yet are queued; call `download_pending()` to fetch them.
        """
        if "=" in raw_pkg:
            pkg_name, exact_ver = raw_pkg.split("=", 1)
        else:
            pkg_name, exact_ver = raw_pkg, None
        # Drop an ':arch' qualifier: the build's own architecture is used.
        pkg_name = pkg_name.split(":", 1)[0].strip()
        if not pkg_name:
            return
        # Left to the host, or already done.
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
            # Guard against downloading/recursing twice if the real provider was already handled.
            if entry.name in self.excluded or entry.name in self.visited:
                return
            self.visited.add(entry.name)

        self._acquire_entry(entry)

        # Depth-first traversal of Pre-Depends + Depends OR-groups.
        for alt_group in entry.depends:
            self._resolve_alt_group(alt_group)

    def _resolve_alt_group(self, alts: List[str]) -> None:
        """Satisfy an OR-alternative group (`a | b | c`).

        If ANY alternative is already excluded (assumed supplied by host) or already
        visited, the group is considered satisfied—matching pkg2appimage/APT semantics.
        """
        for alt in alts:
            if alt in self.excluded or alt in self.visited:
                return
        # Take the first alternative the index can provide, like APT does.
        for alt in alts:
            entry, _ = self.index.select_best(alt)
            if entry is not None:
                self.resolve_and_download(alt)
                return
        # None found in index: emit the unresolved warning against the primary alternative.
        if alts:
            self.resolve_and_download(alts[0])

    def _acquire_entry(self, entry: PackageEntry) -> None:
        """Queue `entry` for download into `work_dir` unless it is cached, and mark it active."""
        deb_filename = Path(entry.filename).name
        log.info("PACKAGE: %s (%s)", entry.name, entry.version)
        local_dest = self.work_dir / deb_filename
        # Local .debs (ingredients.debs) are used where they are; remote ones are cached in
        # work_dir and reused by later builds.
        is_local = not entry.filename.startswith(REMOTE_URL_PREFIXES)

        # Remote .debs are checked against the index's SHA256 (v1.0.47): a cached file
        # that does not match (truncated by hand, or an older build with the same file
        # name) is downloaded again; a fresh download that does not match stops the build.
        check = bool(entry.sha256) and not is_local and not self.dry_run
        if check and local_dest.is_file() and file_sha256(local_dest) != entry.sha256:
            log.warning("  Cached %s does not match the index's SHA256; downloading it again",
                        deb_filename)
            local_dest.unlink()

        # Not in this app's directory yet: another recipe's build may have it (v1.0.64).
        if check and not local_dest.is_file() and self._take_from_shared(entry, local_dest):
            self.from_shared += 1
        elif check and local_dest.is_file():
            self._add_to_shared(local_dest)

        if local_dest.is_file() or (is_local and Path(entry.filename).is_file()):
            log.debug("  CACHED: %s (skipping download)", deb_filename)
        elif self.dry_run:
            log.info("  [dry-run] WOULD DOWNLOAD: %s", entry.filename)
        elif local_dest not in self._pending_dests:
            # Downloaded (and SHA256-checked) later by download_pending().
            self._pending_dests.add(local_dest)
            self.pending.append((entry, local_dest, check))
        if check:
            self.verified += 1

        # Remember the entry for the host check, and mark the .deb as part of this build so
        # stale files in work_dir are never extracted.
        self.entries[entry.name] = entry
        self.mark_active_deb(deb_filename)

    def _take_from_shared(self, entry: PackageEntry, dest: Path) -> bool:
        """Link (or copy) `entry`'s .deb from the shared cache to `dest` if it matches."""
        if self.shared_cache is None:
            return False
        cached = self.shared_cache / dest.name
        if not cached.is_file():
            return False
        if file_sha256(cached) != entry.sha256:
            log.debug("  Shared cache copy of %s does not match the index; ignoring it", dest.name)
            try:
                cached.unlink()
            except OSError:
                pass
            return False
        _link_or_copy(cached, dest)
        # The modification time marks the last use, for prune_shared_cache().
        try:
            os.utime(cached)
        except OSError:
            pass
        log.debug("  SHARED CACHE: %s", dest.name)
        return True

    def _add_to_shared(self, path: Path) -> None:
        """Put a SHA256-checked .deb into the shared cache (hard link when possible)."""
        if self.shared_cache is None:
            return
        target = self.shared_cache / path.name
        try:
            if target.is_file():
                return
            self.shared_cache.mkdir(parents=True, exist_ok=True)
            _link_or_copy(path, target)
        except OSError as exc:
            log.debug("  Could not add %s to the shared cache: %s", path.name, exc)

    def download_pending(self, jobs: int = DEFAULT_DOWNLOAD_JOBS) -> int:
        """Download every queued `.deb`, `jobs` at a time; return how many were downloaded.

        Each file is checked against the index's SHA256 as soon as it arrives: a mismatch
        removes it and raises ChecksumMismatchError, and a network error that persists
        after DOWNLOAD_RETRIES more tries is raised too. Either stops the queue (files not
        started yet are skipped; the next build downloads them).
        """
        todo, self.pending = self.pending, []
        self._pending_dests.clear()
        if not todo:
            return 0
        total_bytes = sum(entry.size for entry, _dest, _check in todo)
        jobs = max(1, min(jobs, len(todo)))
        log.info("Downloading %d .deb(s)%s, %d at a time...", len(todo),
                 f" ({_format_mib(total_bytes)})" if total_bytes else "", jobs)
        started = time.monotonic()
        counter = {"done": 0}

        def fetch(job: Tuple[PackageEntry, Path, bool]) -> None:
            """Download one queued .deb and check its SHA256 (runs in a worker thread)."""
            entry, dest, check = job
            _download_with_retries(entry.filename, dest)
            if check:
                got = file_sha256(dest)
                if got != entry.sha256:
                    dest.unlink()
                    raise ChecksumMismatchError(
                        f"{dest.name}: SHA256 {got} does not match the Packages index "
                        f"({entry.sha256}); the mirror or the connection returned a different "
                        f"file. Try again later or use another mirror."
                    )
            if check:
                self._add_to_shared(dest)
            # The GIL makes this increment safe enough for a progress counter.
            counter["done"] += 1
            log.info("  DOWNLOADED [%d/%d]: %s", counter["done"], len(todo), entry.filename)

        _run_parallel(fetch, todo, jobs)
        secs = time.monotonic() - started
        log.info("Downloaded %d .deb(s)%s in %.1f s", len(todo),
                 f" ({_format_mib(total_bytes)})" if total_bytes else "", secs)
        return len(todo)

    def keep_excluded(self, pkg_name: str) -> None:
        """Bundle `pkg_name` after all, although an exclude list names it (host check).

        Its own dependencies are resolved as usual, so excluded ones stay excluded.
        """
        # It was never visited (excluded packages are skipped before that), so resolving it now
        # downloads it and walks its dependencies.
        self.excluded.discard(pkg_name)
        self.resolve_and_download(pkg_name)


def _link_or_copy(src: Path, dest: Path) -> None:
    """Hard-link `src` to `dest` (same file system), else copy it; atomic either way."""
    tmp = dest.with_name(dest.name + f".part{os.getpid()}")
    try:
        if tmp.exists():
            tmp.unlink()
        try:
            os.link(src, tmp)
        except OSError:
            shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()


SHARED_CACHE_MAX_DAYS = 90


def prune_shared_cache(cache: Path, max_days: int = SHARED_CACHE_MAX_DAYS) -> Tuple[int, int]:
    """Delete shared-cache .debs no build used for `max_days` days; return (files, bytes)."""
    if not cache.is_dir():
        return 0, 0
    limit = time.time() - max_days * 86400
    files = size = 0
    for path in cache.glob("*.deb"):
        try:
            st = path.stat()
            if st.st_mtime < limit:
                path.unlink()
                files += 1
                size += st.st_size
        except OSError:
            continue
    return files, size


def _shared_cache_files(cache: Path) -> List[Path]:
    """The files `--clean-deb-cache` deletes: cached .debs and left-over `.part` files."""
    if not cache.is_dir():
        return []
    return sorted(p for p in cache.iterdir()
                  if p.is_file() and not p.is_symlink()
                  and (p.name.endswith(".deb") or ".deb.part" in p.name))


def shared_cache_usage(cache: Path) -> Tuple[int, int, int]:
    """Return (files, bytes, bytes freed at once) of the shared .deb cache (v1.1.15).

    A cached .deb is usually a hard link to the copy in an app's `./<app>/`; its
    space only comes back when both are gone, so "freed at once" counts files
    with a single link.
    """
    files = size = freed = 0
    for path in _shared_cache_files(cache):
        try:
            st = path.stat()
        except OSError:
            continue
        files += 1
        size += st.st_size
        if st.st_nlink <= 1:
            freed += st.st_size
    return files, size, freed


def clean_shared_cache(cache: Path) -> Tuple[int, int]:
    """Delete every cached .deb (and `.part` file) in the shared cache; return (files, bytes) (v1.1.15).

    Only those files are removed, never the directory itself or anything else in it,
    so a mistaken `--deb-cache` path cannot lose other files.
    """
    files = size = 0
    for path in _shared_cache_files(cache):
        try:
            st = path.stat()
            path.unlink()
        except OSError:
            continue
        files += 1
        size += st.st_size
    return files, size


# Asset-name tokens tried in priority order when picking an amd64 `.deb` from a release.
_GH_ARCH_TOKENS = ("x86_64", "amd64", "x64", "linux64")


def _pick_amd64_deb(urls: Sequence[str]) -> Optional[str]:
    """Return the first `.deb` URL matching the highest-priority amd64 token, or None."""
    debs = [u for u in urls if u.endswith(".deb")]
    for token in _GH_ARCH_TOKENS:
        for url in debs:
            if token in Path(url).name:
                return url
    return None


def _github_release_deb_urls(repo: str) -> List[str]:
    """List `.deb` asset URLs for `owner/repo`, newest release first.

    Uses the public REST API first: since 2022 the HTML `/releases` page lazy-loads
    its asset lists ("expanded_assets"), so the HTML usually contains no `.deb` links
    at all. The HTML page is still scraped as a fallback when the API is rate-limited
    (60 unauthenticated requests/hour) or unreachable.
    """
    api_url = f"https://api.github.com/repos/{repo}/releases?per_page=10"
    raw = _http_get_bytes(api_url)
    if raw:
        try:
            releases = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            releases = []
        urls: List[str] = []
        if isinstance(releases, list):
            for rel in releases:
                for asset in (rel or {}).get("assets") or []:
                    url = (asset or {}).get("browser_download_url") or ""
                    if url.endswith(".deb"):
                        urls.append(url)
                # Stop at the newest release that actually ships an amd64 .deb.
                if _pick_amd64_deb(urls):
                    return urls
        if urls:
            return urls
    html_url = f"https://github.com/{repo}/releases/"
    raw = _http_get_bytes(html_url)
    if not raw:
        return []
    html = raw.decode("utf-8", errors="replace")
    # Fallback: scrape .deb links from the HTML releases page (may list none, see above).
    links = re.findall(r'href="([^"]+\.deb)"', html)
    return [link if link.startswith("http") else f"https://github.com{link}" for link in links]


def acquire_github_releases(ghreleases: Sequence[str], work_dir: Path, dry_run: bool = False) -> List[str]:
    """Download the newest amd64/x86_64 `.deb` asset of each `owner/repo` in `ghreleases`."""
    fetched: List[str] = []
    for repo in ghreleases:
        chosen = _pick_amd64_deb(_github_release_deb_urls(repo))
        if not chosen:
            log.warning("No matching amd64/x86_64 .deb found in GitHub releases of %s", repo)
            continue
        fname = Path(chosen).name
        dest = work_dir / fname
        # Release assets are cached in work_dir by file name; a new release has a new name.
        if dest.is_file():
            log.debug("GitHub release asset already cached: %s", fname)
        elif dry_run:
            log.info("[dry-run] WOULD DOWNLOAD GitHub release asset: %s", chosen)
        else:
            log.info("Downloading GitHub release asset: %s", chosen)
            download_file(chosen, dest)
        fetched.append(fname)
    return fetched


def acquire_recipe_debs(
    debs: Sequence[str], work_dir: Path, start_dir: Path, dry_run: bool = False
) -> List[Path]:
    """Resolve/copy local `.deb` files or download remote `.deb` URLs in `ingredients.debs`.

    During `--dry-run`, local `.deb` paths point directly to their original location
    so they can be inspected read-only without copying or creating `work_dir`.
    """
    acquired: List[Path] = []
    for item in debs:
        deb_name = Path(item).name
        dest = work_dir / deb_name
        if item.startswith(REMOTE_URL_PREFIXES):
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
                # A relative path is also tried from the directory pydeb2ai was started in.
                alt_src = start_dir / item
                if alt_src.is_file():
                    src = alt_src
                else:
                    raise FileNotFoundError(f"Local .deb not found: {item}")
            if dry_run:
                acquired.append(src.resolve())
            else:
                # Copy into work_dir unless the file already is the one in work_dir.
                if not dest.exists() or src.resolve() != dest.resolve():
                    shutil.copy2(src, dest)
                acquired.append(dest.resolve())
    return acquired


def _unreachable_message(failed: Sequence[Tuple[str, Sequence[Tuple[str, str]]]]) -> str:
    """Explain which APT source lines gave no index, why, and what to check."""
    lines = [f"{len(failed)} APT source(s) unreachable, stopping so no package comes from the wrong archive:"]
    ppa_hint = False
    for line, missing in failed:
        reasons = sorted({reason for _, reason in missing})
        lines.append(f"  {line}  ->  {'; '.join(reasons)}")
        ppa_hint = ppa_hint or "ppa.launchpadcontent.net" in line
    lines.append("  Check the network/proxy and the URL; an HTTP 403 or 404 usually means a wrong name or dist.")
    if ppa_hint:
        lines.append(
            "  For a PPA, check `ppas:` spelling (owner/name) and that the PPA publishes for this dist "
            "(https://launchpad.net/~OWNER/+archive/ubuntu/NAME/+packages)."
        )
    lines.append("  Remove or comment out the line in the recipe to build without it.")
    return "\n".join(lines)


def build_sources_list(recipe: Recipe) -> List[str]:
    """Expand Ubuntu PPAs (`ingredients.ppas`) and raw `ingredients.sources` into `deb ...` lines.

    PPAs are served over HTTPS from `ppa.launchpadcontent.net`, Launchpad's canonical
    PPA host since 2022 (the legacy `http://ppa.launchpad.net` name is plain HTTP).
    """
    sources: List[str] = []
    for ppa in recipe.ingredients.ppas:
        # 'owner/name' -> the PPA's archive for the recipe's dist; PPAs only publish a main
        # component.
        sources.append(f"deb https://ppa.launchpadcontent.net/{ppa}/ubuntu/ {recipe.ingredients.dist} main")
    sources.extend(recipe.ingredients.sources)
    return sources
