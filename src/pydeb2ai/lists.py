"""Sections of `data/excludedeblist` and `data/excludelist` that change how the build acts.

Both files are plain text: one entry per line, `#` comments, and `[name]` lines that
start a section (v1.0.57). Most sections only group entries; the ones read here carry a
rule, so the categories live in the data files instead of being repeated in the code:

* `excludedeblist [glibc]`: packages lifted by `bundle_libc` and never bundled by the
  host check (`libc6`, `libc-bin`).
* `excludedeblist [graphics]`: packages the host check never bundles (drivers, glvnd).
* `excludelist [glibc]`: libraries kept under `bundle_libc` and skipped by the host check.
* `excludelist [graphics]` + `[audio]`: libraries always taken from the host.

Each value falls back to a built-in default when the file or section is missing, so a
custom list without sections keeps working.
"""
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional

# src/pydeb2ai/lists.py -> <root>/data, the same place cli._repo_root() uses.
DATA_DIR = Path(__file__).resolve().parents[2] / "data"

# Defaults: the v1.0.53 contents of the sections, used only when a section is missing.
_DEFAULT_GLIBC_DEBS = frozenset({"libc6", "libc-bin"})
_DEFAULT_GRAPHICS_DEBS = frozenset({
    "libdrm2", "libegl1", "libegl-mesa0", "libgbm1", "libgl1", "libgl1-mesa-dri", "libgles2",
    "libglvnd0", "libglx0", "libglx-mesa0", "libopengl0", "mesa-libgallium",
    "mesa-vulkan-drivers",
    # v1.1.3: NVIDIA's driver libraries.
    "libcuda1", "libnvcuvid1", "libnvidia-encode1", "libnvidia-ptxjitcompiler1",
})
_DEFAULT_GLIBC_LIBS = frozenset({
    "ld-linux.so.2", "ld-linux-x86-64.so.2", "libanl.so.1", "libBrokenLocale.so.1", "libc.so.6",
    "libc_malloc_debug.so.0", "libdl.so.2", "libm.so.6", "libmvec.so.1", "libnss_compat.so.2",
    "libnss_dns.so.2", "libnss_files.so.2", "libnss_hesiod.so.2", "libnss_nis.so.2",
    "libnss_nisplus.so.2", "libpthread.so.0", "libresolv.so.2", "librt.so.1",
    "libthread_db.so.1", "libutil.so.1",
})
_DEFAULT_HOST_ONLY_LIBS = frozenset({
    "libGL.so.1", "libEGL.so.1", "libGLdispatch.so.0", "libGLX.so.0", "libOpenGL.so.0",
    "libGLESv2.so.2", "libGLESv1_CM.so.1", "libdrm.so.2", "libglapi.so.0", "libgbm.so.1",
    "libjack.so.0", "libpipewire-0.3.so.0",
    # v1.1.3: NVIDIA's driver libraries.
    "libcuda.so.1", "libnvcuvid.so.1", "libnvidia-encode.so.1", "libnvidia-ptxjitcompiler.so.1",
})


def _section_name(line: str) -> str:
    """`[graphics]` -> `graphics`; any other line -> `""`."""
    if line.startswith("[") and line.endswith("]"):
        return line[1:-1].strip().lower()
    return ""


def parse_list_text(text: str) -> Dict[str, List[str]]:
    """Entries of a list file by section; entries before the first `[name]` go under `""`."""
    sections: Dict[str, List[str]] = {"": []}
    current = ""
    for raw in text.splitlines():
        # Everything after '#' is a comment, whole-line or trailing.
        item = raw.split("#", 1)[0].strip()
        if not item:
            continue
        name = _section_name(item)
        if name:
            current = name
            sections.setdefault(current, [])
        else:
            sections[current].append(item)
    return sections


def read_list_sections(path: Path) -> Dict[str, List[str]]:
    """Entries of the list file at `path` by section (`{"": []}` if it is missing)."""
    if not path.is_file():
        return {"": []}
    return parse_list_text(path.read_text(encoding="utf-8", errors="replace"))


@lru_cache(maxsize=None)
def _sections(file_name: str) -> Dict[str, List[str]]:
    """The shipped `data/<file_name>`, by section (read once per process)."""
    return read_list_sections(DATA_DIR / file_name)


def _section_set(file_name: str, names: tuple, default: FrozenSet[str]) -> FrozenSet[str]:
    """Union of the named sections of a shipped list, or `default` if none of them exists."""
    sections = _sections(file_name)
    if not any(n in sections for n in names):
        return default
    return frozenset(e for n in names for e in sections.get(n, []))


def glibc_debs() -> FrozenSet[str]:
    """`excludedeblist [glibc]`: packages `bundle_libc` bundles and the host check never does."""
    return _section_set("excludedeblist", ("glibc",), _DEFAULT_GLIBC_DEBS)


def host_only_debs() -> FrozenSet[str]:
    """`excludedeblist [graphics]`: packages the host check never bundles."""
    return _section_set("excludedeblist", ("graphics",), _DEFAULT_GRAPHICS_DEBS)


def glibc_libs() -> FrozenSet[str]:
    """`excludelist [glibc]`: libraries kept under `bundle_libc`."""
    return _section_set("excludelist", ("glibc",), _DEFAULT_GLIBC_LIBS)


def host_only_libs() -> FrozenSet[str]:
    """`excludelist [graphics]` + `[audio]`: libraries always taken from the host."""
    return _section_set("excludelist", ("graphics", "audio"), _DEFAULT_HOST_ONLY_LIBS)


def known_extras(app: str, path: Optional[Path] = None) -> List[str]:
    """`data/extras [app]`: the known optional entries a draft of `app` gets (v1.1.24).

    Entries are `name` (a package), `+name` (include_debs), `!name` (exclude) or
    `KEY=value` (env); see the file's header. A missing file or section gives `[]`.
    """
    sections = read_list_sections(path) if path is not None else _sections("extras")
    return list(sections.get(app.strip().lower(), []))
