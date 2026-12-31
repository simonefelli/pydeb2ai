"""Signed APT indexes: `InRelease` signature and `Packages` checksums (v1.0.65).

Up to v1.0.64 pydeb2ai checked every `.deb` against the `SHA256:` of the `Packages`
index, but nothing checked the index itself, and most mirrors are plain http. APT closes
that chain with the archive's signature: the suite's `InRelease` file is signed with the
archive key and lists the SHA256 of every `Packages` file. pydeb2ai now does the same,
with the host's own tools and keys:

  1. download `<base>/dists/<suite>/InRelease` (`<base>/InRelease` for a flat repo);
  2. check its signature with `sqv` (what APT itself uses since Debian 13) or `gpgv`
     (older releases) against the source line's `[signed-by=...]` keyring, or else the host's trusted
     keys: `/etc/apt/trusted.gpg(.d)`, `/etc/apt/keyrings` and `/usr/share/keyrings`
     (without the `*removed*` keyrings). Armored `.asc` keys are converted in memory;
  3. take the `SHA256:` list from the signed text gpgv returns, and check every
     `Packages.xz`/`.gz`/plain file of that line against it before it is read.

Outcomes per source line:
  * verified: the indexes are checked, and so (through their `SHA256:`) every `.deb`;
  * not verified, said once per line as INFO: no `sqv`/`gpgv`, no key for the archive on this
    host (Ubuntu's archive on Debian needs `ubuntu-keyring`; a PPA's key goes in
    `/etc/apt/keyrings` with `signed-by=`), no `InRelease` file, or an expired
    `Valid-Until`. The build goes on as before;
  * a bad signature, or an index whose SHA256 differs from the signed list, stops the
    build (`ReleaseVerificationError`): someone or something changed the files.

`--no-verify-release` (or `PYDEB2AI_NO_VERIFY_RELEASE=1`) skips all of it.
"""
import base64
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

log = logging.getLogger(__name__)

# Where the host keeps keys APT trusts. `*removed*` keyrings hold retired keys and are
# never used.
KEYRING_GLOBS = (
    ("/etc/apt", "trusted.gpg"),
    ("/etc/apt/trusted.gpg.d", "*.gpg"),
    ("/etc/apt/trusted.gpg.d", "*.asc"),
    ("/etc/apt/keyrings", "*.gpg"),
    ("/etc/apt/keyrings", "*.asc"),
    ("/usr/share/keyrings", "*.gpg"),
    ("/usr/share/keyrings", "*.asc"),
)
_SIGNED_BY_RE = re.compile(r"\[[^\]]*\bsigned-by=([^\s\]]+)[^\]]*\]")


class ReleaseVerificationError(RuntimeError):
    """A signature is bad, or an index does not match the signed checksums."""


@dataclass
class ReleaseInfo:
    """What the signed `InRelease` of one source line says, or why it was not verified."""

    url: str
    verified: bool = False
    reason: str = ""                          # why not verified ("" when verified)
    key: str = ""                             # fingerprint of the key that signed it
    # Path relative to the release dir (`main/binary-amd64/Packages.xz`) -> SHA256.
    sha256: Dict[str, str] = field(default_factory=dict)
    suite: str = ""


def release_dir(base_url: str, dist: str) -> str:
    """URL of the directory holding InRelease: `<base>/dists/<dist>` or the flat repo root."""
    base = base_url.rstrip("/")
    return base if dist == "/" else f"{base}/dists/{dist}"


def signed_by(line: str) -> List[str]:
    """Keyring paths from a source line's `[signed-by=a,b]` option ([] when none)."""
    m = _SIGNED_BY_RE.search(line)
    return [p for p in m.group(1).split(",") if p] if m else []


def host_keyrings(extra: Sequence[str] = ()) -> List[Path]:
    """Keyring files to verify with: `extra` (signed-by) alone if given, else the host's."""
    if extra:
        return [Path(p) for p in extra if Path(p).is_file()]
    found: List[Path] = []
    for directory, pattern in KEYRING_GLOBS:
        for p in sorted(Path(directory).glob(pattern)):
            if p.is_file() and "removed" not in p.name and p not in found:
                found.append(p)
    return found


def dearmor(text: str) -> bytes:
    """Binary OpenPGP data of an ASCII-armored key block (`.asc`), b"" if there is none."""
    lines = text.strip().splitlines()
    body: List[str] = []
    inside = header_done = False
    for line in lines:
        if line.startswith("-----BEGIN PGP"):
            inside, header_done = True, False
            continue
        if line.startswith("-----END PGP"):
            break
        if not inside:
            continue
        if not header_done:
            # Armor headers ("Version: ...") end at the first empty line; some files have none.
            if not line.strip():
                header_done = True
                continue
            if ":" in line and not line.startswith("="):
                continue
            header_done = True
        if line.startswith("="):  # CRC24 checksum line
            continue
        body.append(line.strip())
    try:
        return base64.b64decode("".join(body))
    except ValueError:
        return b""


def parse_release(text: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return (fields, SHA256 list) of a Release text: `Suite`, `Valid-Until`, ... and
    path -> SHA256 from the `SHA256:` block."""
    fields: Dict[str, str] = {}
    sums: Dict[str, str] = {}
    current = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if line[0] in " \t":
            if current == "SHA256":
                parts = line.split()
                if len(parts) == 3:
                    sums[parts[2]] = parts[0].lower()
            continue
        key, _, value = line.partition(":")
        current = key.strip()
        fields[current] = value.strip()
    return fields, sums


def find_verifier() -> Tuple[str, str]:
    """Return (kind, path) of the signature checker: `sqv` (what APT uses since Debian 13)
    or `gpgv`; ("", "") when neither is installed."""
    for kind in ("sqv", "gpgv"):
        path = shutil.which(kind)
        if path:
            return kind, path
    return "", ""


def verify_inrelease(data: bytes, keyrings: Sequence[Path], tool: str, kind: str = "gpgv") -> Tuple[str, str, str]:
    """Check the clear-signed `data` with `sqv` or `gpgv`.

    Returns (status, signed text, detail): status "good" (detail = signing key
    fingerprint), "bad" (the signature does not match the text: changed after signing),
    "nokey" (none of the keyrings has the signing key) or "unsigned"; for other failures
    (expired key, weak algorithm) "unverified" with the tool's first message as detail.
    """
    if not data.lstrip().startswith(b"-----BEGIN PGP SIGNED MESSAGE-----"):
        return "unsigned", "", ""
    with tempfile.TemporaryDirectory(prefix="pydeb2ai-verify-") as td:
        tdp = Path(td)
        src = tdp / "InRelease"
        src.write_bytes(data)
        out = tdp / "Release"
        env = dict(os.environ, LC_ALL="C", GNUPGHOME=str(tdp))
        rings: List[str] = []
        for i, ring in enumerate(keyrings):
            path = ring
            # gpgv reads binary keyrings only; sqv reads both.
            if ring.suffix == ".asc" and kind == "gpgv":
                binary = dearmor(ring.read_text(errors="replace"))
                if not binary:
                    continue
                path = tdp / f"k{i}.gpg"
                path.write_bytes(binary)
            rings.append(str(path))
        if kind == "sqv":
            args = [tool] + [f"--keyring={r}" for r in rings] + ["--output", str(out), "--cleartext", str(src)]
        else:
            args = [tool, "--status-fd", "1"]
            for r in rings:
                args += ["--keyring", r]
            args += ["--output", str(out), str(src)]
        res = subprocess.run(args, capture_output=True, text=True, env=env, timeout=60, check=False)
        text = out.read_text(encoding="utf-8", errors="replace") if out.is_file() else ""
        # The two tools report differently: sqv prints the signer's fingerprint on stdout
        # and explains a failure in plain text on stderr; gpgv writes machine-readable
        # "[GNUPG:] ..." status lines to the --status-fd (stdout here).
        if kind == "sqv":
            if res.returncode == 0 and text:
                return "good", text, (res.stdout.split() or [""])[0]
            msg = res.stderr
            if "manipulated" in msg or "bad signature" in msg.lower():
                return "bad", "", ""
            if "Missing key" in msg:
                return "nokey", "", ""
        else:
            status = res.stdout
            if "[GNUPG:] BADSIG" in status:
                return "bad", "", ""
            if res.returncode == 0 and "[GNUPG:] GOODSIG" in status and text:
                # VALIDSIG names the signing key's fingerprint.
                m = re.search(r"\[GNUPG:\] VALIDSIG (\S+)", status)
                return "good", text, m.group(1) if m else ""
            if "NO_PUBKEY" in status:
                return "nokey", "", ""
            msg = res.stderr
        first = next((line.strip() for line in msg.splitlines() if line.strip()), f"exit code {res.returncode}")
        return "unverified", "", first[:200]


def fetch_release(line: str, base_url: str, dist: str, http_get, now: Optional[datetime] = None) -> ReleaseInfo:
    """Download and verify the InRelease of one source line (`http_get(url) -> bytes|None`)."""
    url = f"{release_dir(base_url, dist)}/InRelease"
    info = ReleaseInfo(url=url)
    kind, tool = find_verifier()
    if not tool:
        info.reason = "neither sqv nor gpgv is installed (Debian packages sqv, gpgv)"
        return info
    data = http_get(url)
    if not data:
        info.reason = "no InRelease file"
        return info
    keyrings = host_keyrings(signed_by(line))
    if not keyrings:
        info.reason = ("its signed-by keyring is missing" if signed_by(line)
                       else "no APT keyrings on this host")
        return info
    status, text, key = verify_inrelease(data, keyrings, tool, kind)
    if status == "bad":
        raise ReleaseVerificationError(
            f"{url}: the signature is BAD. The file was changed after the archive signed it "
            "(a broken mirror or proxy, or tampering); the build stops here.")
    if status == "nokey":
        hint = ""
        if "ubuntu" in base_url and not signed_by(line):
            hint = " (for Ubuntu's archive: sudo apt install ubuntu-keyring)"
        elif "ppa.launchpadcontent.net" in base_url:
            hint = " (put the PPA's key in /etc/apt/keyrings and add [signed-by=...] to the line)"
        info.reason = f"no key for its signature on this host{hint}"
        return info
    if status == "unsigned":
        info.reason = "InRelease is not signed"
        return info
    if status == "unverified":
        info.reason = f"{kind} could not check the signature ({key})"
        return info
    # Only the text the tool returned as signed is parsed, never the downloaded file
    # itself, so lines added outside the signature cannot slip in a checksum.
    fields, sums = parse_release(text)
    info.suite = fields.get("Suite", "") or fields.get("Codename", "")
    valid_until = fields.get("Valid-Until", "")
    if valid_until:
        try:
            until = parsedate_to_datetime(valid_until)
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until < (now or datetime.now(timezone.utc)):
                info.reason = f"its Valid-Until ({valid_until}) has passed: the mirror is out of date"
                return info
        except (TypeError, ValueError):
            pass
    info.verified = True
    info.key = key
    info.sha256 = sums
    return info


def expected_index_sums(info: ReleaseInfo, idx_dirs: Sequence[str]) -> Dict[str, str]:
    """Map the full URL of every Packages file under `idx_dirs` to its signed SHA256."""
    # The signed list names files relative to the InRelease's dir
    # (`main/binary-amd64/Packages.xz`); turn each index dir's URL into that form.
    base = info.url[: -len("/InRelease")]
    out: Dict[str, str] = {}
    for idx_dir in idx_dirs:
        rel_dir = idx_dir[len(base):].lstrip("/") if idx_dir.startswith(base) else ""
        for name in ("Packages.xz", "Packages.gz", "Packages"):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if rel in info.sha256:
                out[f"{idx_dir}/{name}"] = info.sha256[rel]
    return out
