"""Bundle manifest and the `--outdated` check (v1.0.64).

Every build writes `usr/share/pydeb2ai/manifest.json` into the AppDir, so the finished
AppImage records how it was made: the pydeb2ai version, the recipe (path and text), the
architecture, the APT source lines, and every bundled package with its version, the
SHA256 of its `.deb` and where it came from. Other `.deb`s the recipe used (local files,
GitHub releases) are listed by file name.

`pydeb2ai --outdated PATH...` reads those manifests back, from AppImages (the runtime's
`--appimage-extract <file>` writes just that one file into a temporary dir; no FUSE is
needed), AppDirs, manifest files, or every `*.AppImage` in a directory. For each one it
downloads the current indexes of the recorded source lines (once per set of lines) and
lists the bundled packages that now have a newer version, so you know which AppImages to
rebuild after Debian/Ubuntu (security) updates. Packages that left the sources, local
`.deb`s and `name=version` pins are listed apart. Nothing is changed or rebuilt.
"""
import json
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .apt import REMOTE_URL_PREFIXES, AptIndex, PackageEntry
from .debver import compare_versions

log = logging.getLogger(__name__)

MANIFEST_REL = "usr/share/pydeb2ai/manifest.json"
FORMAT = 1
# user:password@ in a URL (a private repository's credentials): never written into the
# AppImage, which is meant to be passed around.
_URL_CREDENTIALS_RE = re.compile(r"((?:https?|ftp)://)[^/\s@]+@")


def redact(text: str) -> str:
    """`text` with the credentials of every URL replaced by `***`."""
    return _URL_CREDENTIALS_RE.sub(r"\1***@", text)


def build_manifest(
    *,
    tool_version: str,
    app: str,
    recipe_path: Optional[Path],
    recipe_text: str,
    arch: str,
    deb_arch: str,
    dist: str,
    sources: Sequence[str],
    entries: Dict[str, PackageEntry],
    active_debs: Sequence[str],
    pins: Dict[str, str],
    bundle_libc: bool,
    app_version: str,
    host_os: str,
) -> dict:
    """Return the manifest of one build as a JSON-ready dict.

    `entries` are the packages the resolver acquired (name -> entry); `active_debs` the
    `.deb` file names extracted into the AppDir, so files without an index entry (local
    `.deb`s, GitHub releases) are listed too. `pins` maps `name` -> `version` of the
    recipe's `name=version` packages.
    """
    packages = []
    known_files = set()
    for name in sorted(entries):
        entry = entries[name]
        remote = entry.filename.startswith(REMOTE_URL_PREFIXES)
        known_files.add(os.path.basename(entry.filename))
        item = {
            "name": entry.name,
            "version": entry.version,
            "source": entry.source or entry.name,
            "sha256": entry.sha256,
            "origin": redact(entry.filename) if remote else "local",
        }
        if name in pins:
            item["pinned"] = pins[name]
        packages.append(item)
    other = [d for d in dict.fromkeys(active_debs) if d not in known_files]
    return {
        "format": FORMAT,
        "generator": f"pydeb2ai {tool_version}",
        "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host_os": host_os,
        "app": app,
        "app_version": app_version,
        "recipe": str(recipe_path) if recipe_path else "",
        "recipe_text": redact(recipe_text),
        "arch": arch,
        "deb_arch": deb_arch,
        "dist": dist,
        "bundle_libc": bundle_libc,
        "sources": [redact(line) for line in sources],
        "packages": packages,
        "other_debs": other,
    }


def write_manifest(appdir: Path, data: dict) -> Path:
    """Write `data` to `<appdir>/usr/share/pydeb2ai/manifest.json` and return its path."""
    path = appdir / MANIFEST_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    log.info("Bundle manifest: %s (%d packages%s)", MANIFEST_REL, len(data.get("packages", [])),
             f", {len(data['other_debs'])} other .deb(s)" if data.get("other_debs") else "")
    return path


# --- reading manifests back -------------------------------------------------------------

def _from_appimage(appimage: Path) -> dict:
    """Extract only the manifest from an AppImage with its runtime's `--appimage-extract`."""
    if not os.access(appimage, os.X_OK):
        raise RuntimeError(f"{appimage} is not executable (chmod +x it)")
    with tempfile.TemporaryDirectory(prefix="pydeb2ai-manifest-") as td:
        env = dict(os.environ)
        env.pop("APPIMAGE_EXTRACT_AND_RUN", None)
        res = subprocess.run(
            [str(appimage.resolve()), "--appimage-extract", MANIFEST_REL],
            cwd=td, env=env, capture_output=True, text=True, timeout=120, check=False,
        )
        found = list(Path(td).glob(f"*/{MANIFEST_REL}"))
        if not found:
            detail = (res.stderr or res.stdout).strip().splitlines()[-1:] or ["no manifest inside"]
            raise RuntimeError(f"{appimage.name}: no {MANIFEST_REL} (built before v1.0.64?): {detail[0]}")
        return json.loads(found[0].read_text(encoding="utf-8"))


def load_manifests(paths: Iterable[str]) -> List[Tuple[str, Optional[dict], str]]:
    """Return (label, manifest or None, error) for each path.

    A path may be an AppImage, an AppDir, a manifest `.json` file, or a directory of
    AppImages (each `*.AppImage` in it, not recursive).
    """
    out: List[Tuple[str, Optional[dict], str]] = []
    for raw in paths:
        path = Path(raw).expanduser()
        targets: List[Path] = []
        if path.is_dir() and (path / MANIFEST_REL).is_file():
            targets = [path / MANIFEST_REL]
        elif path.is_dir():
            targets = sorted(p for p in path.glob("*.AppImage") if p.is_file())
            if not targets:
                out.append((str(path), None, "no AppImages or manifest in this directory"))
                continue
        else:
            targets = [path]
        for target in targets:
            label = str(target if target.name != "manifest.json" else path)
            try:
                if not target.is_file():
                    raise RuntimeError("no such file")
                if target.suffix == ".json":
                    data = json.loads(target.read_text(encoding="utf-8"))
                else:
                    data = _from_appimage(target)
                if not isinstance(data, dict) or "packages" not in data:
                    raise RuntimeError("not a pydeb2ai manifest")
                out.append((label, data, ""))
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                out.append((label, None, str(exc)))
    return out


@dataclass
class OutdatedReport:
    """What `--outdated` found for one manifest."""

    label: str
    app: str = ""
    built: str = ""
    recipe: str = ""
    error: str = ""
    newer: List[Tuple[str, str, str]] = field(default_factory=list)       # name, old, new
    pinned: List[Tuple[str, str, str]] = field(default_factory=list)      # name, pin, newest
    gone: List[Tuple[str, str]] = field(default_factory=list)             # name, version
    unchecked: List[str] = field(default_factory=list)                    # local / other .debs
    checked: int = 0


def compare_manifest(data: dict, index: AptIndex) -> OutdatedReport:
    """Compare the bundled package versions of `data` with `index`."""
    report = OutdatedReport(label="", app=data.get("app", ""), built=data.get("built", ""),
                            recipe=data.get("recipe", ""))
    for pkg in data.get("packages", []):
        name, version = pkg.get("name", ""), pkg.get("version", "")
        if pkg.get("origin") == "local":
            report.unchecked.append(f"{name} {version} (local .deb)")
            continue
        best, _virtual = index.select_best(name)
        report.checked += 1
        if best is None:
            report.gone.append((name, version))
        elif compare_versions(best.version, version) > 0:
            if pkg.get("pinned"):
                report.pinned.append((name, version, best.version))
            else:
                report.newer.append((name, version, best.version))
    report.unchecked.extend(f"{d} (not from an APT source)" for d in data.get("other_debs", []))
    return report


def check_outdated(paths: Sequence[str], jobs: int) -> List[OutdatedReport]:
    """Load every manifest under `paths` and compare it with its sources' current indexes."""
    indexes: Dict[Tuple[Tuple[str, ...], str], AptIndex] = {}
    reports: List[OutdatedReport] = []
    for label, data, error in load_manifests(paths):
        if data is None:
            reports.append(OutdatedReport(label=label, error=error))
            continue
        sources = tuple(data.get("sources", []))
        if not sources:
            report = compare_manifest(data, AptIndex())
            report.label = label
            report.error = "no APT sources recorded (local .debs only), nothing to compare"
            reports.append(report)
            continue
        key = (sources, data.get("deb_arch", "amd64"))
        if key not in indexes:
            index = AptIndex()
            try:
                index.update_from_sources(list(sources), deb_arch=key[1], jobs=jobs)
            except Exception as exc:  # unreachable source: report it, go on with the rest
                reports.append(OutdatedReport(label=label, app=data.get("app", ""), error=str(exc)))
                continue
            indexes[key] = index
        report = compare_manifest(data, indexes[key])
        report.label = label
        reports.append(report)
    return reports


def log_outdated(reports: Sequence[OutdatedReport]) -> int:
    """Log the `--outdated` results; return how many AppImages need a rebuild."""
    stale = 0
    for r in reports:
        name = f"{r.app} ({r.label})" if r.app else r.label
        if r.error and not r.checked:
            log.warning("%s: %s", name, r.error)
            continue
        if r.newer:
            stale += 1
            items = ", ".join(f"{n} {old} -> {new}" for n, old, new in r.newer)
            log.warning("%s: %d of %d bundled packages have newer versions; rebuild%s: %s",
                        name, len(r.newer), r.checked,
                        f" with `pydeb2ai {r.recipe}`" if r.recipe else "", items)
        else:
            log.info("%s: up to date (%d packages checked, built %s)", name, r.checked, r.built or "?")
        if r.pinned:
            log.info("%s: pinned by the recipe although newer versions exist: %s", name,
                     ", ".join(f"{n} {old} (newest {new})" for n, old, new in r.pinned))
        if r.gone:
            log.info("%s: no longer in the recorded sources (renamed or removed): %s", name,
                     ", ".join(f"{n} {v}" for n, v in r.gone))
        if r.unchecked:
            log.info("%s: not checked: %s", name, ", ".join(r.unchecked))
    return stale
