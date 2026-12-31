"""Pinned, checksum-verified downloads of the external build tools (v1.0.52).

pydeb2ai downloads four programs it does not ship: `appimagetool` (SquashFS
packaging), the AppImage type2 runtime that `appimagetool` puts at the head of each
SquashFS AppImage (pinned since v1.0.63; before, `appimagetool` downloaded it from
the moving "continuous" release on every build), the `uruntime` builder and runtime
header (DwarFS packaging), and, up to v1.1.5, the upstream `AppRun` binary of minimal
native recipes (its pins below are kept but no longer downloaded: every AppDir gets a
generated AppRun script since v1.1.6). Before v1.0.52 they came
from moving release names ("continuous", "latest"), were never checked, and a cached
copy was trusted forever, so two builds of the same recipe could use different tools
and a damaged or replaced download went unnoticed. Anylinux-AppImages pins every tool
it downloads to a release and checks its SHA256; pydeb2ai now does the same:

  * each tool has a fixed release URL and SHA256 per architecture (`PINNED_TOOLS`);
  * the cached copy is named after the release and is checked before every use, so a
    damaged cached file is downloaded again;
  * a download whose SHA256 does not match stops the build.

A tool found on PATH or in the working directory is the user's own choice and is not
checked (that is also how to use a newer release: put it there). To move a pin, change
the URL and SHA256 below together.
"""

import hashlib
import logging
from pathlib import Path
from typing import Dict, NamedTuple

from .apt import download_file

log = logging.getLogger("pydeb2ai.tools")


class PinnedTool(NamedTuple):
    """One downloadable file of a pinned tool release."""
    url: str
    sha256: str


_APPIMAGETOOL = "https://github.com/AppImage/appimagetool/releases/download/1.9.1"
_URUNTIME = "https://github.com/VHSgunzo/uruntime/releases/download/v0.8.5"
# The type2 runtime's dated release (the newest tag besides "continuous" in 2026-12).
_RUNTIME_TAG = "20251108"
_RUNTIME = f"https://github.com/AppImage/type2-runtime/releases/download/{_RUNTIME_TAG}"
# AppImageKit is archived; its last "continuous" AppRun binaries no longer change.
_APPRUN = "https://github.com/AppImage/AppImageKit/releases/download/continuous"

# Cache file name -> pinned release file. The release (1.9.1, v0.8.5) is part of the
# cache name, so moving a pin never reuses a file of the old release.
PINNED_TOOLS: Dict[str, PinnedTool] = {
    "appimagetool-1.9.1-x86_64.AppImage": PinnedTool(
        f"{_APPIMAGETOOL}/appimagetool-x86_64.AppImage",
        "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"),
    "appimagetool-1.9.1-aarch64.AppImage": PinnedTool(
        f"{_APPIMAGETOOL}/appimagetool-aarch64.AppImage",
        "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158"),
    f"runtime-{_RUNTIME_TAG}-x86_64": PinnedTool(
        f"{_RUNTIME}/runtime-x86_64",
        "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"),
    f"runtime-{_RUNTIME_TAG}-aarch64": PinnedTool(
        f"{_RUNTIME}/runtime-aarch64",
        "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444"),
    "uruntime-v0.8.5-appimage-dwarfs-x86_64": PinnedTool(
        f"{_URUNTIME}/uruntime-appimage-dwarfs-x86_64",
        "e6998ff08936e2019f7e978bf5b4b215014ab5d4abc68b95f7a27d944bdc5a95"),
    "uruntime-v0.8.5-appimage-dwarfs-lite-x86_64": PinnedTool(
        f"{_URUNTIME}/uruntime-appimage-dwarfs-lite-x86_64",
        "57ae5846262a1d1063f758d9a7ade463e62ad37d5996a67a8a95172572257678"),
    "uruntime-v0.8.5-appimage-dwarfs-aarch64": PinnedTool(
        f"{_URUNTIME}/uruntime-appimage-dwarfs-aarch64",
        "e8647aba80a4622c92ecd55f6ffa18f0909361ca578fb6d681ebd67df62eab51"),
    "uruntime-v0.8.5-appimage-dwarfs-lite-aarch64": PinnedTool(
        f"{_URUNTIME}/uruntime-appimage-dwarfs-lite-aarch64",
        "421e4da1c515f658701f6873e0ef71e87c3c5b5ec3ba94f1b8aaa3b66970e89f"),
    "AppRun-x86_64": PinnedTool(
        f"{_APPRUN}/AppRun-x86_64",
        "f30140a43a0a59e46db21bdefdf749b9e9f2c6946e92afabbacf98b8ae73fb4f"),
    "AppRun-aarch64": PinnedTool(
        f"{_APPRUN}/AppRun-aarch64",
        "072f17c0895a85c490282fe5395c5007e5fc75da727e553b3b8fb680feb11578"),
}


def appimagetool_name(arch: str) -> str:
    """Cache name of the pinned appimagetool for `arch`."""
    return f"appimagetool-1.9.1-{arch}.AppImage"


def runtime_name(arch: str) -> str:
    """Cache name of the pinned AppImage type2 runtime for `arch` (v1.0.63)."""
    return f"runtime-{_RUNTIME_TAG}-{arch}"


def uruntime_name(kind: str, arch: str) -> str:
    """Cache name of the pinned uruntime file; `kind` is `dwarfs` or `dwarfs-lite`."""
    return f"uruntime-v0.8.5-appimage-{kind}-{arch}"


def apprun_name(arch: str) -> str:
    """Cache name of the pinned upstream AppRun binary for `arch`."""
    return f"AppRun-{arch}"


def file_sha256(path: Path) -> str:
    """SHA256 of a file, read in 1 MiB blocks."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_pinned_tool(name: str, cache_dir: Path) -> Path:
    """Return the cached, verified copy of pinned tool `name`, downloading it if needed.

    A cached copy with the wrong SHA256 is downloaded again; a download with the
    wrong SHA256 is deleted and stops the build (RuntimeError), and so does an
    architecture without a pin.
    """
    pin = PINNED_TOOLS.get(name)
    if pin is None:
        raise RuntimeError(
            f"No pinned download for {name} on this architecture; put the tool on PATH "
            "or in the working directory instead."
        )
    cached = cache_dir / name
    if cached.is_file():
        actual = file_sha256(cached)
        if actual == pin.sha256:
            log.debug("Using cached %s (SHA256 OK)", name)
            cached.chmod(0o755)
            return cached.resolve()
        log.warning("Cached %s has the wrong SHA256 (%s); downloading it again", name, actual[:16])
        cached.unlink()
    log.info("Downloading %s (%s)...", name, pin.url)
    download_file(pin.url, cached)
    actual = file_sha256(cached)
    if actual != pin.sha256:
        cached.unlink()
        raise RuntimeError(
            f"{name}: downloaded file has SHA256 {actual}, expected {pin.sha256} ({pin.url}). "
            "The release file changed or the download was damaged; the build stops here."
        )
    cached.chmod(0o755)
    log.info("Verified %s (SHA256 %s...)", name, pin.sha256[:16])
    return cached.resolve()
