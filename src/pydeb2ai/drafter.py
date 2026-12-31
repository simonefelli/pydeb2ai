"""Automatic YAML recipe drafter for pydeb2ai (`--draft PKG`).

Queries the Debian/Ubuntu APT `Packages` indexes (through `pydeb2ai.apt`) for a
target package, walks its dependency tree and writes a starter recipe that already
holds the fixes the verified recipes needed by hand. In order:

  1. Sources and `bundle_libc`: the target suite's standard archive lines (plus
     `--source` lines); `bundle_libc: true` when the target suite is newer than the
     host's (`--host` or /etc/os-release) or from the other distribution.
  2. Dependency tree: toolkits and runtimes (Qt5/Qt6/QtWebEngine/QML, KDE
     Frameworks, GTK2/3/4, Python 3, GStreamer, PipeWire) decide the extra packages
     and `env:` lines (plugin paths, platform theme, Sonnet, GStreamer plugins).
  3. Package inspection (skipped with `--no-inspect`): the root `.deb` and the
     sibling packages built from the same source are downloaded and scanned for
     compiled-in `/usr` paths (`binpatch_files:`), `dlopen()`ed library names
     (extra packages), helper programs outside the bin dirs (`wrap_bins:`), QML
     imports, Python imports, and `/proc/self/exe` or Qt's applicationDirPath
     (`loader_in_bin: true`).
  4. Pruning: Mesa and GnuPG excludes, skipped Recommends listed as comments.

Every addition is logged as `Draft: <what> (<why>)`, and the text is checked by
parsing it with the real recipe loader before it is returned.
"""

from collections import deque
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import re
import shlex
import tempfile
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .appdir import PRUNE_DOC_DIRS, _desktop_rank, extract_deb
from .lists import known_extras
from .apt import REMOTE_URL_PREFIXES, AptIndex, PackageEntry, deb_arch_from_system, download_file, read_list_file
from .recipe import load_recipe_text
from .report import python_module_package as _python_module_package, scan_python_imports, utf16_usr_strings

log = logging.getLogger("pydeb2ai.drafter")

# Release order used to decide whether a target suite is NEWER than the host
# (which forces `bundle_libc: true`). Aliases share their codename's rank.
DEBIAN_SUITE_RANK: Dict[str, int] = {
    "buster": 10,
    "bullseye": 11,
    "bookworm": 12,
    "trixie": 13,
    "forky": 14,
    "duke": 15,
    "testing": 14,
    "sid": 99,
    "unstable": 99,
    "experimental": 100,
}

UBUNTU_SUITE_RANK: Dict[str, int] = {
    "focal": 2004,
    "jammy": 2204,
    "noble": 2404,
    "oracular": 2410,
    "plucky": 2504,
    "questing": 2510,
    "resolute": 2604,
    "stonking": 2610,
}

# Suites without -security/-updates/-backports pockets (only the main archive exists).
_ROLLING_OR_TESTING_SUITES = {"forky", "duke", "testing", "sid", "unstable", "experimental"}

_ARCH_MULTIARCH_TRIPLET: Dict[str, str] = {
    "amd64": "x86_64-linux-gnu",
    "arm64": "aarch64-linux-gnu",
    "i386": "i386-linux-gnu",
    "armhf": "arm-linux-gnueabihf",
}

# Always excluded for GUI apps so the AppImage uses the host GPU driver stack.
_MESA_EXCLUDES = (
    "mesa-libgallium",
    "libegl-mesa0",
    "libglx-mesa0",
)

# Pulled in by apt/gpgme-style dependency chains but never needed at app runtime.
_GNUPG_EXCLUDES = (
    "gnupg",
    "gnupg-l10n",
    "gpg",
    "gpg-agent",
    "gpgconf",
    "gpgsm",
    "dirmngr",
    "pinentry-curses",
)


@dataclass
class DraftResult:
    """Structured result returned by draft_recipe_from_index()."""

    app: str
    requested_package: str
    resolved_package: str
    version: str
    dist: str
    host_dist: str
    bundle_libc: bool
    detected_toolkits: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    yaml_text: str = ""


def detect_host_dist(os_release_path: Path = Path("/etc/os-release")) -> str:
    """Detect the host Debian suite codename from /etc/os-release (default: 'trixie')."""
    if os_release_path.is_file():
        text = os_release_path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith("VERSION_CODENAME="):
                codename = line.split("=", 1)[1].strip().strip('"').strip("'").lower()
                if codename:
                    return codename
    return "trixie"


def needs_bundle_libc(dist: str, host_dist: str) -> bool:
    """Return True when target `dist` is newer than or from a different distro than `host_dist`."""
    d = dist.strip().lower()
    h = host_dist.strip().lower()
    if not d or not h or d == h:
        return False
    rd = DEBIAN_SUITE_RANK.get(d)
    rh = DEBIAN_SUITE_RANK.get(h)
    if rd is not None and rh is not None:
        return rd > rh
    ud = UBUNTU_SUITE_RANK.get(d)
    uh = UBUNTU_SUITE_RANK.get(h)
    if ud is not None and uh is not None:
        return ud > uh
    return True


def default_sources_for_dist(
    dist: str,
    extra_sources: Optional[Sequence[str]] = None,
    deb_arch: str = "amd64",
) -> List[str]:
    """Return standard Debian or Ubuntu APT deb lines for `dist`, plus any extra user sources."""
    d = dist.strip().lower()
    if d in UBUNTU_SUITE_RANK:
        if deb_arch in ("amd64", "i386"):
            sources = [
                f"deb http://archive.ubuntu.com/ubuntu {d} main restricted universe multiverse",
                f"deb http://archive.ubuntu.com/ubuntu {d}-updates main restricted universe multiverse",
                f"deb http://security.ubuntu.com/ubuntu {d}-security main restricted universe multiverse",
            ]
        else:
            sources = [
                f"deb http://ports.ubuntu.com/ubuntu-ports {d} main restricted universe multiverse",
                f"deb http://ports.ubuntu.com/ubuntu-ports {d}-updates main restricted universe multiverse",
                f"deb http://ports.ubuntu.com/ubuntu-ports {d}-security main restricted universe multiverse",
            ]
    elif d in _ROLLING_OR_TESTING_SUITES:
        sources = [
            f"deb https://deb.debian.org/debian {d} main contrib non-free non-free-firmware",
        ]
    else:
        sources = [
            f"deb https://deb.debian.org/debian {d} main contrib non-free non-free-firmware",
            f"deb https://security.debian.org/debian-security {d}-security main contrib non-free non-free-firmware",
            f"deb https://deb.debian.org/debian {d}-updates main contrib non-free non-free-firmware",
            f"deb https://deb.debian.org/debian {d}-backports main contrib non-free non-free-firmware",
        ]
    if extra_sources:
        for src in extra_sources:
            s = src.strip()
            if s and s not in sources:
                sources.append(s)
    return sources


def _detect_transitional_target(index: AptIndex, entry: PackageEntry) -> Optional[PackageEntry]:
    """If `entry` is a single-dep transitional wrapper (e.g. hardinfo -> hardinfo2), return target."""
    if len(entry.depends) != 1 or len(entry.depends[0]) != 1:
        return None
    dep_name = entry.depends[0][0]
    if dep_name == entry.name:
        return None
    # Typical Debian transitional patterns: foo -> foo2, foo -> foo-gtk, etc.
    if dep_name.startswith(entry.name) or entry.name.startswith(dep_name):
        target, _ = index.select_best(dep_name)
        if target is not None and len(target.depends) > 1:
            return target
    return None


def _collect_transitive_deps(index: AptIndex, root_entry: PackageEntry) -> Set[str]:
    """BFS over AptIndex to collect all reachable package names (unfiltered).

    Mirrors `AptResolver._resolve_alt_group`: an OR-group is satisfied by any
    alternative already seen, otherwise by its first alternative present in the index.
    """
    visited: Set[str] = {root_entry.name}
    queue: deque[PackageEntry] = deque([root_entry])

    while queue:
        cur = queue.popleft()
        for alt_group in cur.depends:
            chosen: Optional[PackageEntry] = None
            for alt in alt_group:
                if alt in visited:
                    chosen = None
                    break
                cand, _ = index.select_best(alt)
                if cand is not None:
                    chosen = cand
                    break
            if chosen is not None and chosen.name not in visited:
                visited.add(chosen.name)
                queue.append(chosen)
    return visited


def _dedupe(items: Sequence[str]) -> List[str]:
    """Remove duplicates while keeping first-seen order (stable YAML output)."""
    return list(dict.fromkeys(items))


def _load_list_entries(path: Optional[Path]) -> Optional[Set[str]]:
    """Load a data/ list file as a set, or None when unavailable (disables filtering)."""
    if path is None or not path.is_file():
        return None
    return set(read_list_file(path))


# Absolute `/usr/share/<x>` or `/usr/lib/<x>` strings compiled into binaries; their
# presence means the app will not find its data inside the AppDir without relocation.
# `/usr/lib/debug/...` is skipped: Ubuntu/Debian binaries built with dwz carry a
# `.gnu_debugaltlink` to `/usr/lib/debug/.dwz/<triplet>/<pkg>.debug`, which only a
# debugger reads. Audacity 3.7.7 had nothing else, yet every one of its 60+ libraries
# matched and the draft listed them all in binpatch_files.
_SHARED_LIB_DIRS = frozenset(
    ["usr/lib", "lib"] + [f"{d}/{t}" for d in ("usr/lib", "lib")
                          for t in ("x86_64-linux-gnu", "aarch64-linux-gnu", "i386-linux-gnu",
                                    "arm-linux-gnueabihf")]
)

_USR16 = "/usr/".encode("utf-16-le")
_USR32 = "/usr/".encode("utf-32-le")


def _utf32_usr_paths(data: bytes) -> Set[str]:
    """The `/usr/...` paths stored as UTF-32LE strings in `data` (v1.1.23)."""
    out: Set[str] = set()
    start = data.find(_USR32)
    while start >= 0:
        end = start + len(_USR32)
        while end + 3 < len(data) and data[end + 1:end + 4] == b"\x00\x00\x00" \
                and 0x21 <= data[end] < 0x7f and chr(data[end]) not in "\"'<>|;,":
            end += 4
        path = data[start:end:4].decode("ascii").rstrip("/")
        if len(path) > len("/usr"):
            out.add(path)
        start = data.find(_USR32, end)
    return out
_HARDCODED_USR_RE = re.compile(rb"/usr/(?:share/|lib/(?!debug/)|libexec/)[A-Za-z0-9._+-]+")

# Host system data that a bundle never carries: relocating these strings would make the
# app look for them inside the AppDir and find nothing. darktable 5.4.1's geotagging
# module reads /usr/share/zoneinfo/zone.tab (then /usr/lib/zoneinfo/zone.tab) for its
# time zone list; the strings sit in 16-byte .rodata constants, so the scan also sees
# overlapping fragments such as `/usr/share/zoneineinfo` and `/usr/lib/zoneinf`, hence
# the short `zonei` prefix. A file whose only hits are these is not listed.
_HOST_DATA_USR_RE = re.compile(r"/usr/(?:share|lib)/zonei")

# v1.1.3: a NUL-terminated bare "/usr/share" in an ELF file, and the hits that alone do
# not make a file worth relocating (see inspect_extracted_deb).
_BARE_USR_SHARE_RE = re.compile(rb"(?<![A-Za-z0-9._/+-])/usr/share\x00")
# v1.1.4: the same for "/usr/libexec": Ptyxis 48 starts its helper as
# g_build_filename("/usr/libexec", "ptyxis-agent"), and the unrelocated path made it
# stop at start ("Failed to spawn ptyxis-agent ... No such file or directory").
_BARE_USR_LIBEXEC_RE = re.compile(rb"(?<![A-Za-z0-9._/+-])/usr/libexec\x00")
_NO_RELOCATION_HITS = frozenset({"/usr/share/locale", "/usr/share/doc"})
# v1.1.25 (xyscan): a program's built-in help in a dir below its doc dir,
# "/usr/share/doc/xyscan/docs" ("Cannot find the directory holding the help files").
_OWN_DOC_DATA_RE = re.compile(rb"(?<![A-Za-z0-9._/+-])/(usr/share/doc/[A-Za-z0-9._+-]+/[A-Za-z0-9._+-]+)/?\x00")
# v1.1.23: a bare "/usr" or "/usr/" prefix a program joins its data path to: GtkCrypto
# builds "/usr/" + "share/gtkcrypto/gtkcrypto.ui", Powermanga "/usr" + "/share/games/powermanga".
_BARE_USR_RE = re.compile(rb"(?<![A-Za-z0-9._/+-])/usr/?\x00")
_SHARE_SUFFIX_RE = re.compile(rb"\x00/?share/([A-Za-z0-9_.+-]+)(?:/([A-Za-z0-9_.+-]+))?")
_SHARED_SHARE_DIRS = frozenset({"locale", "icons", "pixmaps", "applications", "doc", "man",
                                "fonts", "mime", "themes", "sounds", "glib-2.0", "dbus-1",
                                "metainfo", "appdata", "info", "games", "X11", "zoneinfo"})

# Library sonames named as strings in the app's own ELF files. A library the app
# loads with dlopen() at runtime is never a package dependency, so it is missing from
# the AppDir unless the recipe lists it: Audacity 3.7.7 opens `libavformat.so.%d`
# (FFmpeg import/export, trying each supported major version) and `libmp3lame.so.0`
# (MP3 export). Also searched as UTF-32LE, the wchar_t encoding of wxWidgets' L"..."
# literals, where Audacity keeps `libmp3lame.so.0`.
_SONAME_RE = re.compile(rb"\blib[A-Za-z0-9_.+-]+?\.so\.(?:[0-9]+|%d)\b")
_UTF32_RUN_RE = re.compile(rb"(?:[\x21-\x7e]\x00\x00\x00){8,}")

# How a program finds its own executable: reading the `/proc/self/exe` link (Blender's
# Python home, GIMP, OBS's libobs) or Qt's QCoreApplication::applicationDirPath() /
# applicationFilePath() (Krita's prefix, plugin and resource dirs), seen in an ELF file
# as the mangled imported symbol. Under bundle_libc that executable is the bundled
# ld-linux, so such an app gets `loader_in_bin: true` in its draft. SDL's
# SDL_GetBasePath() reads the same link (v1.1.22: Blupimania and Planet Blupi load
# `<base>../share/blupimania/...` and said "Game not correctly installed").
# v1.1.23 (Glob2): `char proc[] = "/proc/self/exe"` is stored as two 8-byte immediates
# in the code ("/proc/se", "elf/exe\0"), so no whole string names it.
_SELF_EXE_RE = re.compile(rb"/proc/self/exe|/proc/se[\s\S]{1,24}?elf/exe\x00|applicationDirPath"
                          rb"|applicationFilePath|SDL_GetBasePath")

# Programs an app runs from its own executable's directory (Qt's applicationDirPath() +
# a bare name), never through PATH, mapped to the package that ships them. Shotcut
# 26.01 builds `<dir>/ffmpeg` and `<dir>/ffprobe` this way (convert, reverse, screen
# capture, subtitles, media details) but its Debian package does not depend on FFmpeg,
# so on Debian the host's /usr/bin/ffmpeg answers and in an AppImage nothing does.
# Matched only as whole NUL-terminated strings in files that look up their own
# executable (_SELF_EXE_RE); a table, because a bare word in .rodata that happens to be
# a package name ("file", "time", "black") is far more often something else.
_SIBLING_PROGRAM_PACKAGES = {
    "ffmpeg": "ffmpeg",
    "ffprobe": "ffmpeg",
    "mediainfo": "mediainfo",
}
_SIBLING_PROGRAM_RE = re.compile(
    rb"(?<=\x00)(" + b"|".join(re.escape(n.encode()) for n in _SIBLING_PROGRAM_PACKAGES) + rb")(?=\x00)"
)

# gnuplot's own variables for its helper programs (gnuplot_qt, gnuplot_x11), its `help`
# text, PostScript prologues, lua/tikz terminal and the load path of its bundled .gp files.
_GNUPLOT_ENV = {
    "GNUPLOT_DRIVER_DIR": "$HERE/usr/lib/gnuplot",
    "GNUHELP": "$HERE/usr/share/gnuplot/gnuplot.gih",
    "GNUPLOT_PS_DIR": "$HERE/usr/share/gnuplot/gnuplot/{series}/PostScript",
    "GNUPLOT_LUA_DIR": "$HERE/usr/share/gnuplot/gnuplot/{series}/lua",
    "GNUPLOT_LIB": "$HERE/usr/share/gnuplot/gnuplot/{series}",
}
_GNUPLOT_WHY = "gnuplot finds its helpers and data through its GNUPLOT_* variables"

# Apps whose hardcoded /usr paths need no relocation (v1.1.6): they find their files from
# their own executable's path, or read them from their own variables, which the draft sets.
# Relocating them made AppRun change into usr/, and relative file names broke.
_SELF_LOCATING_APPS: Dict[str, "tuple[Dict[str, str], str]"] = {
    "neovim": ({}, "Neovim finds its runtime from its own path ($VIM, $VIMRUNTIME)"),
    "lmms": ({"LMMS_PLUGIN_DIR": "$HERE/usr/lib/{triplet}/lmms/"},
             "LMMS finds its data from its own path and its plugins through LMMS_PLUGIN_DIR"),
    "octave": ({"OCTAVE_HOME": "$HERE/usr"}, "Octave reads its install prefix from OCTAVE_HOME"),
    # v1.1.7: relocated, vifm opened its panes in AppDir/usr (its start folder is the
    # current one); VIFM_APPDIR_ROOT is vifm's own AppImage support for its data dir.
    "vifm": ({"VIFM_APPDIR_ROOT": "$HERE"}, "vifm reads its data dir from VIFM_APPDIR_ROOT"),
    # v1.1.8: with its /usr/lib/qmmp paths relocated, qmmp still found no UI plugin and
    # quit ("no user interface found"); QMMP_PLUGINS is its own override.
    "qmmp": ({"QMMP_PLUGINS": "$HERE/usr/lib/qmmp/plugins"}, "qmmp finds its plugins through QMMP_PLUGINS"),
    # v1.1.24: relocated, the AppRun's cd into usr/ made new output files with relative
    # names land inside the AppImage: gnuplot's `set output "x.png"` and htmldoc's
    # `htmldoc -f a.pdf a.html` (which still reported success). Both read their data dirs
    # from their own variables, as the verified recipes do. `{series}` is the package's
    # upstream major.minor version (gnuplot 6.0.2 keeps its files in .../gnuplot/6.0).
    "gnuplot": (_GNUPLOT_ENV, _GNUPLOT_WHY),
    "gnuplot-qt": (_GNUPLOT_ENV, _GNUPLOT_WHY),
    "gnuplot-x11": (_GNUPLOT_ENV, _GNUPLOT_WHY),
    "gnuplot-nox": (_GNUPLOT_ENV, _GNUPLOT_WHY),
    "htmldoc": ({"HTMLDOC_DATA": "$HERE/usr/share/htmldoc", "HTMLDOC_HELP": "$HERE/usr/share/doc/htmldoc"},
                "htmldoc reads its data and help dirs from HTMLDOC_DATA and HTMLDOC_HELP"),
}

# Apps that read their own program folder from a variable (v1.1.22): app -> (env, why).
# Kodi finds kodi-xrandr and system/libsse4-*.so from its executable's folder, which under
# bundle_libc is the loader's folder usr/lib/<triplet>/, so it ran ".../kodi-xrandr: not
# found" and VAAPI's deinterlacing lost its SSE4 copy; KODI_BIN_HOME is its own override.
_BIN_HOME_APPS: Dict[str, "tuple[Dict[str, str], str]"] = {
    "kodi": ({"KODI_BIN_HOME": "$HERE/usr/lib/{triplet}/kodi"},
             "Kodi finds its helper programs through KODI_BIN_HOME"),
    # v1.1.25: Simutrans looks for its data next to its executable only when that is in a
    # "games" folder; under loader_in_bin it is usr/bin ("Absolutely no base installation found").
    "simutrans": ({"SIMUTRANS_BASEDIR": "$HERE/usr/share/games/simutrans"},
                  "Simutrans reads its data folder from SIMUTRANS_BASEDIR"),
}

# Apps that look for their data from their own executable's folder up (v1.1.19): app ->
# (data dir in the AppDir, why). Endless Sky walks up from its executable until a folder
# holds credits.txt and only special-cases /usr; relocated, its executable is the loader
# in usr/bin or usr/games/endless-sky, so links in usr/ to the data files let it stop there
# ("Unable to find the resource directories!" before).
_DATA_BESIDE_EXE_APPS: Dict[str, "tuple[str, str]"] = {
    "endless-sky": ("usr/share/games/endless-sky",
                    "Endless Sky looks for its data from its own executable's folder up"),
}


# Qt SQL drivers the app asks for by name (`QSqlDatabase::addDatabase("QSQLITE")`). The
# drivers are plugins in their own packages that libqt6sql6 only recommends, so without
# them Qt logs "QSqlDatabase: can not load requested driver 'QSQLITE', available
# drivers:" and the feature is gone (Shotcut's thumbnail cache). Maps the driver name to
# the package suffix: libqt6sql6-sqlite, libqt5sql5-psql, ...
_QT_SQL_DRIVERS = {"QSQLITE": "sqlite", "QPSQL": "psql", "QMYSQL": "mysql", "QODBC": "odbc", "QIBASE": "ibase"}
_QT_SQL_DRIVER_RE = re.compile(rb"\b(" + b"|".join(n.encode() for n in _QT_SQL_DRIVERS) + rb")\b")
# The same names as UTF-16 strings (v1.1.12, Kaidan): `QStringLiteral("QSQLITE")` is stored
# as UTF-16LE, which the plain byte pattern above never matches.
_QT_SQL_DRIVER_UTF16_RE = re.compile(
    rb"(?<![A-Za-z0-9]\x00)(" + b"|".join(n.encode("utf-16-le") for n in _QT_SQL_DRIVERS)
    + rb")(?![A-Za-z0-9]\x00)")


def _upstream_series(version: str) -> str:
    """Major.minor of a Debian version: `1:6.0.2+dfsg1-1` -> `6.0` (for `{series}` paths)."""
    upstream = version.split(":", 1)[-1].rsplit("-", 1)[0]
    m = re.match(r"(\d+)(?:\.(\d+))?", upstream)
    if not m:
        return upstream
    return m.group(1) + "." + (m.group(2) or "0")


def _find_sonames(data: bytes) -> Set[str]:
    """Return library sonames named in `data`, as plain or UTF-32LE strings."""
    found = {m.group().decode("ascii") for m in _SONAME_RE.finditer(data)}
    for run in _UTF32_RUN_RE.finditer(data):
        text = run.group().decode("utf-32-le").encode("ascii")
        found.update(m.group().decode("ascii") for m in _SONAME_RE.finditer(text))
    return found


# dlopen() targets that are useless on their own: libvlc does nothing without VLC's
# plugin tree (dozens of vlc-plugin-* packages). OBS's optional VLC source names it.
_DLOPEN_SKIP_PACKAGES = frozenset({"libvlc5"})
# ROCm's HIP runtime (libamdhip64-N) pulls in libamd-comgr and all of LLVM (~200 MB),
# and is useless without GPU kernels, which Debian/Ubuntu builds do not ship
# (Blender's Cycles names libamdhip64.so.6/.7 but has no HIP kernels).
_DLOPEN_SKIP_PREFIXES = ("libamdhip64",)


def _runtime_library_packages(
    index: AptIndex,
    sonames: Sequence[str],
    deps: Set[str],
    excl_debs: Optional[Set[str]],
    excl_libs: Optional[Set[str]],
) -> List[str]:
    """Map sonames the app names but does not depend on to their packages in `index`.

    Debian names a shared-library package after its soname: `libmp3lame.so.0` is
    `libmp3lame0`, `libfoo2.so.3` is `libfoo2-3`, plus the `t64` suffix of the 64-bit
    time_t transition. `libavformat.so.%d` (any major version) picks the newest
    `libavformatNN` in the index. Sonames already covered by the dependency tree, and
    host libraries that the exclude lists leave to the host (libasound, libGL, ...),
    are skipped, so the result is only what the app would dlopen() and not find.
    """
    names = set(index.by_name)
    out: List[str] = []
    for soname in sonames:
        m = re.fullmatch(r"(lib[A-Za-z0-9_.+-]+?)\.so\.([0-9]+|%d)", soname)
        if not m or (excl_libs is not None and soname in excl_libs):
            continue
        stem, major = m.group(1).lower(), m.group(2)
        sep = "-" if stem[-1].isdigit() else ""
        if major == "%d":
            family = re.compile(re.escape(stem + sep) + r"([0-9]+)(?:t64)?")
            versions = [(int(fm.group(1)), n) for n in names if (fm := family.fullmatch(n))]
            if not versions or any(n in deps for _, n in versions):
                continue
            pkg = max(versions)[1]
        else:
            pkg = next((c for c in (f"{stem}{sep}{major}", f"{stem}{sep}{major}t64") if c in names), "")
            if not pkg:
                # v1.1.25 (MeshLab's filter plugins): Debian's other package names for a
                # soname, `libmuparser.so.2` in libmuparser2v5 (C++ ABI suffix) and
                # `libqhull_r.so.8` in libqhull-r8.0 (`_` -> `-`, full version).
                nstem = stem.replace("_", "-")
                nsep = "-" if nstem[-1].isdigit() else ""
                family = re.compile(re.escape(nstem + nsep + major) + r"(?:\.[0-9]+)*(?:t64|v5|c2a?|gf|ldbl)?")
                pkg = min((n for n in names if family.fullmatch(n)), key=len, default="")
            if not pkg or pkg in deps:
                continue
        if excl_debs is not None and pkg in excl_debs:
            continue
        if pkg in _DLOPEN_SKIP_PACKAGES or pkg.startswith(_DLOPEN_SKIP_PREFIXES):
            continue
        if pkg not in out:
            out.append(pkg)
    return out
# Interpreted launchers (gjs/Python/shell) in usr/bin often build their data paths
# from a bare `/usr/share` prefix, e.g. Foliate's `build_filenamev(['/usr/share',
# pkg.name, ...])`, so for scripts any `/usr/share` or `/usr/lib` component counts.
# v1.1.8: also `/usr/libexec/<name>`, which counts only when the package ships it (see
# inspect_extracted_deb): a launcher script that runs `exec /usr/libexec/<app>/<app>`.
# v1.1.16: a bare `prefix=/usr` (`prefix="/usr"`) that the script joins its paths to:
# Coot's launcher runs `${exec_prefix}/libexec/coot-1` ("/usr/libexec/coot-1: not found").
_HARDCODED_USR_SCRIPT_RE = re.compile(
    rb"/usr/(?:share|lib)(?![A-Za-z0-9._+-])|/usr/(?:share|lib|libexec)/[A-Za-z0-9._+-]+"
    rb"""|(?<=[A-Za-z_]=)/usr(?=["']?\s)|(?<=[A-Za-z_]=["'])/usr(?=["'])""")
# A whole Python string literal holding a /usr/share or /usr/lib path (v1.1.8).
# v1.1.15: a Python launcher's own-dir test, `== "/usr/bin"` (Flowblade).
_PY_OWN_BIN_TEST_RE = re.compile(rb"""==\s*["']/usr/(?:bin|games)["']""")
_PY_USR_LITERAL_RE = re.compile(r"""(["'])(/usr/(?:share|lib)/[A-Za-z0-9._+-]+(?:/[A-Za-z0-9._+-]+)*)\1""")


def python_literal_script_lines(module: str, paths: Sequence[str]) -> List[str]:
    """`script:` lines turning `"/usr/share/x"` in `module` into a path from its own dir (v1.1.8).

    The literal becomes `__import__("os").path.join(<the module's dir>, "../../../../share/x")`,
    an absolute path inside the AppImage wherever it is mounted, so it works both when
    the app opens it directly (Secrets) and when it joins it to its own dir (Catfish).
    """
    depth = len(Path(module).parent.parts) - 1  # module dir -> usr/
    up = "/".join([".."] * depth)
    out: List[str] = []
    for path in paths:
        rel = f"{up}/{path[len('/usr/'):]}"
        expr = ('__import__("os").path.join(__import__("os").path.dirname('
                '__import__("os").path.realpath(__file__)), "' + rel + '")')
        pat = path.replace(".", "\\.")
        # Both quote styles; '"'"' is a single quote inside the single-quoted program.
        # v1.1.18 (eric): a raw-string prefix goes too (`r"/usr/..."` became `r__import__`).
        # v1.1.20 (IDJC): triple quotes first, or `"""/usr/x"""` kept two of each.
        out.append(f"sed -i -e 's|\\(\\b[rR]\\)\\?\"\"\"{pat}\"\"\"|{expr}|g' "
                   f"-e 's|\\(\\b[rR]\\)\\?'\"'''\"'{pat}'\"'''\"'|{expr}|g' "
                   f"-e 's|\\(\\b[rR]\\)\\?\"{pat}\"|{expr}|g' "
                   f"-e 's|\\(\\b[rR]\\)\\?'\"'\"'{pat}'\"'\"'|{expr}|g' {module}")
    return out


# Helper scripts under usr/lib (Wine's usr/lib/wine/wineserver, v1.1.4): full paths only.
_HARDCODED_USR_HELPER_SCRIPT_RE = re.compile(rb"/usr/(?:share|lib|libexec)/[A-Za-z0-9._+-]+")
# v1.1.14 (xvier): a program that starts a sibling program of its own package by its full
# path (`/usr/games/xvier_prog`) found nothing on a host without the package.
_HARDCODED_USR_PROG_RE = re.compile(rb"/usr/(?:bin|sbin|games)/[A-Za-z0-9._+-]+(?![A-Za-z0-9._+/-])")


@dataclass
class DebInspection:
    """Results from inspecting an extracted root .deb package."""

    hardcoded_usr_paths: List[str] = field(default_factory=list)
    desktop_icons: List[str] = field(default_factory=list)
    # The packages' usr/share/applications/*.desktop files (none: a command-line program, v1.1.2).
    desktop_files: List[str] = field(default_factory=list)
    # ELF helper programs under usr/libexec/ that the app starts as separate processes.
    libexec_helpers: List[str] = field(default_factory=list)
    # Library sonames named in the app's ELF files (dlopen() candidates), e.g.
    # `libmp3lame.so.0`, or `libavformat.so.%d` for "any major version".
    sonames: List[str] = field(default_factory=list)
    # Dynamically linked programs outside the bin dirs and usr/libexec that the app
    # starts by their full path (OBS's obs-plugins/obs-ffmpeg/obs-ffmpeg-mux, GIMP's
    # plug-ins/<name>/<name>).
    other_helpers: List[str] = field(default_factory=list)
    # QML module ids the app's .qml files import (`QtQuick.Controls`, `org.kde.kirigami`).
    qml_imports: List[str] = field(default_factory=list)
    # AppDir-relative file -> the hardcoded /usr strings found in it (for draft comments).
    usr_strings: Dict[str, List[str]] = field(default_factory=dict)
    # Top-level modules the app's own .py files import -> the first file importing each:
    # unindented imports (always run) and indented ones (inside functions or try blocks,
    # so usually optional).
    python_imports: Dict[str, str] = field(default_factory=dict)
    python_optional_imports: Dict[str, str] = field(default_factory=dict)
    # AppDir-relative ELF files that look up their own executable (see _SELF_EXE_RE).
    self_exe_files: List[str] = field(default_factory=list)
    # usr/bin shell scripts that run `java` (v1.1.22, pixelmed-webstart-apps' launchers):
    # their package may depend on no Java runtime.
    java_launchers: List[str] = field(default_factory=list)
    # Bare program names (see _SIBLING_PROGRAM_PACKAGES) that those files run from their
    # own directory -> the first file naming each.
    sibling_programs: Dict[str, str] = field(default_factory=dict)
    # Qt SQL driver names (`QSQLITE`) in the app's ELF files -> the first file naming each.
    qt_sql_drivers: Dict[str, str] = field(default_factory=dict)
    # The ELF program a launcher script runs as root through pkexec (GParted's
    # usr/libexec/gpartedbin, GSmartControl's usr/sbin/gsmartcontrol), "" when none (v1.1.3).
    root_program: str = ""
    # polkit action files the package installs (v1.1.11): privileged helpers the host
    # must have installed, which an AppImage cannot provide.
    polkit_actions: List[str] = field(default_factory=list)
    # The window class the build should write as StartupWMClass= ("" when none, v1.1.10).
    startup_wm_class: str = ""
    # The .desktop file id when it is an app ID (org.gnome.Notes), v1.1.21.
    desktop_app_id: str = ""
    # The app's own Python modules naming a path the package ships, as a quoted string
    # literal (v1.1.8): module -> the paths. The draft rewrites them in `script:`.
    python_data_paths: Dict[str, List[str]] = field(default_factory=dict)
    # Files the app reads or writes outside /usr, which the AppImage cannot redirect
    # (v1.1.9): a config file its package ships in /etc (Srain's /etc/srain/builtin.cfg)
    # or a /var/games state dir that only the package's install creates (Slash'EM) ->
    # the first ELF file naming it. The draft warns about them.
    host_state_paths: Dict[str, str] = field(default_factory=dict)
    # GObject Introspection namespaces the app needs, as "Adw-1" -> the first file asking
    # for it (v1.1.12): `gi.require_version()` in its Python code, `gi://Gtk?version=4.0`
    # in GJS code, and the dependencies written in its own .typelib files.
    gi_namespaces: Dict[str, str] = field(default_factory=dict)
    # The same, asked for only inside a function or `try:` block (an optional feature:
    # Liferea's tray icon tries AyatanaAppIndicator3, then AppIndicator3).
    gi_optional_namespaces: Dict[str, str] = field(default_factory=dict)

    def merge(self, other: "DebInspection") -> None:
        """Add another package's findings (the app's sibling packages) to this one."""
        for name in ("hardcoded_usr_paths", "desktop_icons", "desktop_files", "libexec_helpers", "other_helpers",
                     "self_exe_files", "java_launchers"):
            mine = getattr(self, name)
            mine.extend(x for x in getattr(other, name) if x not in mine)
        self.sonames = sorted(set(self.sonames) | set(other.sonames))
        self.qml_imports = sorted(set(self.qml_imports) | set(other.qml_imports))
        for k, v in other.python_imports.items():
            self.python_imports.setdefault(k, v)
            self.python_optional_imports.pop(k, None)
        for k, v in other.python_optional_imports.items():
            if k not in self.python_imports:
                self.python_optional_imports.setdefault(k, v)
        for k, v in other.usr_strings.items():
            self.usr_strings.setdefault(k, v)
        for k, v in other.sibling_programs.items():
            self.sibling_programs.setdefault(k, v)
        for k, v in other.qt_sql_drivers.items():
            self.qt_sql_drivers.setdefault(k, v)
        for k, v in other.gi_namespaces.items():
            self.gi_namespaces.setdefault(k, v)
        for k, v in other.gi_optional_namespaces.items():
            self.gi_optional_namespaces.setdefault(k, v)
        for k in self.gi_namespaces:
            self.gi_optional_namespaces.pop(k, None)
        if not self.root_program:
            self.root_program = other.root_program
        for k, v in other.python_data_paths.items():
            self.python_data_paths.setdefault(k, v)
        for k, v in other.host_state_paths.items():
            self.host_state_paths.setdefault(k, v)


# Programs that start another program as root; a launcher script naming one of them
# runs the app through it (GParted's `gparted`, GSmartControl's `gsmartcontrol-root`).
_ROOT_SU_RE = re.compile(rb"\b(?:pkexec|su-to-root|gksu|kdesu|beesu)\b")
_ROOT_TARGET_RE = re.compile(rb"/usr/(?:s?bin|games|libexec)/[A-Za-z0-9._+/-]+")


def _root_program_of(root_dir: Path, exec_value: str) -> str:
    """AppDir-relative ELF program the .desktop `Exec=` launcher runs as root, or "".

    The launcher must be a shell script in the package that calls pkexec (or another
    su helper) and names a bundled ELF program by its /usr path: `/usr/libexec/gpartedbin`
    in GParted's `gparted`, `EXEC_BIN="/usr/sbin/gsmartcontrol"` in `gsmartcontrol-root`.
    """
    from .appdir import clean_exec_value  # local import: appdir imports nothing from here

    prog = clean_exec_value(exec_value).split(" ", 1)[0]
    if not prog or prog == "env":
        return ""
    for sub in ("usr/bin", "usr/sbin"):
        script = root_dir / sub / prog
        if not script.is_file():
            continue
        try:
            data = script.read_bytes()
        except OSError:
            return ""
        if not data.startswith(b"#!") or not _ROOT_SU_RE.search(data):
            return ""
        for m in _ROOT_TARGET_RE.finditer(data):
            rel = m.group().decode("ascii", "replace").lstrip("/")
            cand = root_dir / rel
            if cand == script or not cand.is_file():
                continue
            try:
                with cand.open("rb") as fh:
                    if fh.read(4) == b"\x7fELF":
                        return rel
            except OSError:
                continue
        return ""
    return ""


_QML_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)", re.M)
# Where AppRun and auto_wrap_bins already put programs on PATH / wrap them.
_BIN_DIR_PREFIXES = ("usr/bin/", "usr/sbin/", "usr/games/", "bin/", "sbin/")


# /var/games/<name>: a game's score and lock files, created by its package's install
# scripts, never shipped in the .deb (v1.1.9, Slash'EM: "/var/games/slashem/perm_lock:
# No such file or directory").
_VAR_GAMES_RE = re.compile(rb"/var/games/[A-Za-z0-9._+-]+")
# /etc dirs of the system or of shared libraries, never an app's own config.
_ETC_SKIP_DIRS = frozenset({
    "X11", "xdg", "dbus-1", "alternatives", "apparmor.d", "bash_completion.d", "cron.d",
    "cron.daily", "default", "init.d", "logrotate.d", "menu", "menu-methods", "modprobe.d",
    "profile.d", "sudoers.d", "systemd", "udev", "ld.so.conf.d", "fonts", "sensors.d",
    "polkit-1", "security", "pam.d", "gss", "ssl", "ca-certificates", "dpkg",
})


def _app_etc_files(root_dir: Path) -> List[str]:
    """The package's own config files under /etc (`/etc/srain/builtin.cfg`), v1.1.9."""
    etc = root_dir / "etc"
    out: List[str] = []
    if not etc.is_dir():
        return out
    for p in sorted(etc.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(root_dir)
        if len(rel.parts) < 3 or rel.parts[1] in _ETC_SKIP_DIRS:
            continue
        out.append("/" + rel.as_posix())
    return out


def _host_state_hits(data: bytes, etc_files: Sequence[str]) -> List[str]:
    """The /etc config files and /var/games dirs an ELF file names (see host_state_paths)."""
    found = {m.group().decode("ascii", "replace") for m in _VAR_GAMES_RE.finditer(data)}
    # Slash'EM names both "/var/games/slash" (a prefix it extends) and "/var/games/slashem".
    hits = sorted(h for h in found if not any(o != h and o.startswith(h) for o in found))
    bare_etc = b"/etc\0" in data
    for path in etc_files:
        rel = path[len("/etc/"):]
        # Named in full, or as a bare "/etc" joined at run time to "<dir>" and the file
        # name (Srain: sysconfdir "/etc" + "srain" + "builtin.cfg").
        if path.encode() in data or (bare_etc and Path(rel).name.encode() + b"\0" in data):
            hits.append(path)
    return hits


# `gi.require_version("Adw", "1")` (PyGObject) and `gi://Gtk?version=4.0` (GJS modules).
_GI_REQUIRE_RE = re.compile(r"""^([ \t]*).*?require_version\(\s*["']([A-Za-z][A-Za-z0-9]*)["']\s*,\s*["']([0-9][0-9.]*)["']""", re.M)
_GJS_GI_URI_RE = re.compile(r"""gi://([A-Za-z][A-Za-z0-9]*)\?version=([0-9][0-9.]*)""")
# Perl's `Glib::Object::Introspection->setup(basename => 'Notify', version => '0.7', ...)`
# (Auto Multiple Choice asks for libnotify this way, v1.1.21).
_PERL_GI_SETUP_RE = re.compile(
    r"""basename\s*=>\s*["']([A-Za-z][A-Za-z0-9]*)["']\s*,\s*version\s*=>\s*["']([0-9][0-9.]*)["']""")
_GI_DEP_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-([0-9][0-9.]*)$")


def typelib_dependencies(data: bytes) -> List[str]:
    """The namespaces a compiled .typelib depends on ("Adw-1", "Gtk-4.0"), from its header.

    A typelib header is the 16-byte magic "GOBJ\\nMETADATA\\r\\n\\032", then version, counts
    and offsets; the offset of the "|"-separated dependency string is at byte 36.
    """
    if not data.startswith(b"GOBJ\nMETADATA") or len(data) < 40:
        return []
    offset = int.from_bytes(data[36:40], "little")
    if not 0 < offset < len(data):
        return []
    end = data.find(b"\x00", offset)
    if end < 0:
        return []
    deps = data[offset:end].decode("ascii", "replace").split("|")
    return [d for d in deps if _GI_DEP_RE.match(d)]


def scan_gi_namespaces(root_dir: Path) -> Tuple[Dict[str, str], Dict[str, str]]:
    """GObject Introspection namespaces the app's own files ask for: (always, optional).

    See DebInspection.gi_namespaces: a `require_version()` call on an indented line (in a
    function or `try:` block) counts as optional, like an indented Python import.
    """
    found: Dict[str, str] = {}
    optional: Dict[str, str] = {}
    own: Set[str] = set()
    for typelib in sorted(root_dir.glob("usr/lib/**/girepository-1.0/*.typelib")):
        if not typelib.is_file():
            continue
        own.add(typelib.stem)
        try:
            deps = typelib_dependencies(typelib.read_bytes())
        except OSError:
            continue
        for dep in deps:
            found.setdefault(dep, typelib.relative_to(root_dir).as_posix())
    files = [p for p in sorted(root_dir.rglob("*")) if p.suffix in (".py", ".js", ".pm", ".pl")]
    usr_bin = root_dir / "usr/bin"
    if usr_bin.is_dir():
        files += sorted(p for p in usr_bin.iterdir() if p.suffix not in (".py", ".js"))
    for path in files:
        if not path.is_file() or path.is_symlink():
            continue
        try:
            with path.open("rb") as fh:
                head = fh.read(2)
            if path.suffix not in (".py", ".js", ".pm", ".pl") and head != b"#!":
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = path.relative_to(root_dir).as_posix()
        for m in _GI_REQUIRE_RE.finditer(text):
            (optional if m.group(1) else found).setdefault(f"{m.group(2)}-{m.group(3)}", rel)
        for m in _GJS_GI_URI_RE.finditer(text):
            found.setdefault(f"{m.group(1)}-{m.group(2)}", rel)
        if "Introspection" in text:
            for m in _PERL_GI_SETUP_RE.finditer(text):
                found.setdefault(f"{m.group(1)}-{m.group(2)}", rel)
    found = {ns: f for ns, f in found.items() if ns not in own}
    return found, {ns: f for ns, f in optional.items() if ns not in own and ns not in found}


# GI namespaces every PyGObject/GJS install has (gir1.2-glib-2.0, pulled in by python3-gi
# and gjs), and those Debian ships under another package name than gir1.2-<ns>-<version>.
_GI_CORE_NAMESPACES = {"GLib", "GObject", "Gio", "GModule", "GLibUnix", "GioUnix", "GIRepository",
                       "cairo", "xlib", "xfixes", "xft", "xrandr", "fontconfig", "freetype2", "win32", "DBus",
                       "DBusGLib"}
_GI_PACKAGE_STEMS = {
    "Gdk": "gtk", "GdkX11": "gtk", "GdkWayland": "gtk", "Gsk": "gtk",
    "Pango": "pango", "PangoCairo": "pango", "PangoFT2": "pango", "PangoOT": "pango", "PangoXft": "pango",
    "Gst": "gstreamer", "GstBase": "gstreamer", "GstController": "gstreamer", "GstNet": "gstreamer",
    "GstCheck": "gstreamer",
    "GstAllocators": "gst-plugins-base", "GstApp": "gst-plugins-base", "GstAudio": "gst-plugins-base",
    "GstGL": "gst-plugins-base", "GstPbutils": "gst-plugins-base", "GstRtp": "gst-plugins-base",
    "GstRtsp": "gst-plugins-base", "GstSdp": "gst-plugins-base", "GstTag": "gst-plugins-base",
    "GstVideo": "gst-plugins-base",
    "JavaScriptCore": "javascriptcoregtk", "WebKit2WebExtension": "webkit2", "WebKitWebProcessExtension": "webkit",
}


def gi_namespace_packages(namespace: str) -> List[str]:
    """Package names that may ship the typelib of `namespace` ("Adw-1" -> gir1.2-adw-1), best first."""
    m = _GI_DEP_RE.match(namespace)
    if not m or m.group(1) in _GI_CORE_NAMESPACES:
        return []
    name, version = m.group(1), m.group(2)
    stems = []
    if name in _GI_PACKAGE_STEMS:
        stems.append(_GI_PACKAGE_STEMS[name])
    stems.append(name.lower())
    return [f"gir1.2-{stem}-{version}" for stem in dict.fromkeys(stems)]


def inspect_extracted_deb(root_dir: Path, pkg_name: str) -> DebInspection:
    """Scan extracted root .deb for hardcoded /usr/share or /usr/lib paths in ELF binaries/modules and usr/bin scripts."""
    matched_paths: List[str] = []
    usr_strings: Dict[str, List[str]] = {}
    desktop_icons: List[str] = []
    desktop_files: List[str] = []
    found: Set[str] = set()
    self_exe_files: List[str] = []
    sibling_programs: Dict[str, str] = {}
    qt_sql_drivers: Dict[str, str] = {}
    host_state_paths: Dict[str, str] = {}
    etc_files = _app_etc_files(root_dir)

    candidates: List[Path] = []
    usr_bin = root_dir / "usr/bin"
    if usr_bin.is_dir():
        for p in sorted(usr_bin.iterdir()):
            if p.is_file() and not p.is_symlink():
                candidates.append(p)
    # v1.1.18 (Kupfer): usr/bin/kupfer is a link to usr/share/kupfer/kupfer-activate.sh,
    # a shell launcher with `PYTHONDIR="/usr/share/kupfer"` and `PYTHON="/usr/bin/python3"`.
    # A launcher script that a usr/bin or usr/games link points to elsewhere in the
    # package is checked like a helper script (full paths it ships).
    linked_launchers: Set[Path] = set()
    for sub in ("usr/bin", "usr/games"):
        sub_dir = root_dir / sub
        if not sub_dir.is_dir():
            continue
        for p in sorted(sub_dir.iterdir()):
            if not p.is_symlink():
                continue
            try:
                root_real = root_dir.resolve()
                target = root_dir / p.resolve().relative_to(root_real)
                target.relative_to(root_dir / "usr/share")
            except (OSError, ValueError, RuntimeError):
                continue
            try:
                with target.open("rb") as fh:
                    head = fh.read(2)
            except OSError:
                continue
            if head == b"#!" and target.is_file() and target not in linked_launchers:
                linked_launchers.add(target)
                candidates.append(target)
    # The same for a launcher script a .desktop file starts by its path outside the bin
    # dirs (Fracatux's `Exec=/usr/share/fracatux/run_fracatux`, which `cd`s to its dir).
    for desktop in sorted(root_dir.glob("usr/share/applications/*.desktop")):
        try:
            dtext = desktop.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(r"^Exec=\s*\"?(/usr/share/[^\s\"]+)", dtext, re.MULTILINE):
            target = root_dir / m.group(1).lstrip("/")
            try:
                with target.open("rb") as fh:
                    head = fh.read(2)
            except OSError:
                continue
            if head == b"#!" and target.is_file() and not target.is_symlink() and target not in linked_launchers:
                linked_launchers.add(target)
                candidates.append(target)
    # ELF programs in the other program dirs (v1.1.3): GSmartControl's usr/sbin/gsmartcontrol
    # reads its UI from /usr/share/gsmartcontrol, Wesnoth's usr/games/wesnoth-1.18 its data
    # from /usr/share/games/wesnoth, GParted's usr/libexec/gpartedbin is the real program.
    for sub in ("usr/sbin", "usr/games", "usr/libexec"):
        sub_dir = root_dir / sub
        if not sub_dir.is_dir():
            continue
        for p in sorted(sub_dir.rglob("*")):
            if not p.is_file() or p.is_symlink() or "glycin-loaders" in p.parts:
                continue
            try:
                with p.open("rb") as fh:
                    head = fh.read(4)
            except OSError:
                continue
            # v1.1.8: launcher scripts too. Luanti's usr/games/luanti is a shell script
            # ending in `exec /usr/libexec/luanti/luanti`, and the AppImage stopped with
            # "exec: /usr/libexec/luanti/luanti: not found".
            if head == b"\x7fELF" or (head[:2] == b"#!" and os.access(p, os.X_OK)):
                candidates.append(p)

    # Every ELF file under usr/lib: the app's plugins and private libraries, and, for
    # the app's sibling packages, its shared libraries (OBS's libobs.so.30 has its
    # plugin and data dirs compiled in as /usr/lib/x86_64-linux-gnu/obs-plugins and
    # /usr/share/obs; obs-plugins/obs-ffmpeg.so starts obs-ffmpeg-mux by its /usr path).
    # Only the app's own packages are inspected, never its dependencies.
    other_helpers: List[str] = []
    usr_lib = root_dir / "usr/lib"
    if usr_lib.is_dir():
        for p in sorted(usr_lib.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            rel = p.relative_to(root_dir).as_posix()
            if rel.startswith("usr/lib/debug/"):
                continue
            try:
                with p.open("rb") as fh:
                    head = fh.read(4)
            except OSError:
                continue
            if head[:2] == b"#!":
                # An executable helper script (Wine's usr/lib/wine/wineserver runs
                # /usr/lib/wine/wineserver64, v1.1.4); Python modules are skipped.
                if os.access(p, os.X_OK) and not any(
                        part.startswith("python") or part.endswith("-packages")
                        for part in p.relative_to(root_dir).parts):
                    candidates.append(p)
                continue
            if head != b"\x7fELF":
                continue
            candidates.append(p)
            if _is_helper_program(p) and "glycin-loaders" not in p.parts:
                other_helpers.append(rel)

    # The app's own Perl modules (v1.1.7, frozen-bubble): Games/FrozenBubble/Config.pm has
    # `$FPATH = '/usr/share/games/frozen-bubble'`, and the game stopped with "the
    # datafiles seem to be missing!". Checked like helper scripts: full paths only, and
    # only paths the package itself ships.
    perl_modules: List[Path] = []
    for perl_dir in [root_dir / "usr/share/perl5", *sorted(root_dir.glob("usr/lib/*/perl5"))]:
        if perl_dir.is_dir():
            perl_modules.extend(p for p in sorted(perl_dir.rglob("*.pm"))
                                if p.is_file() and not p.is_symlink())
    candidates.extend(perl_modules)

    # The app's own Python modules (v1.1.8, Secrets): gsecrets/const.py has
    # `PKGDATADIR = "/usr/share/secrets"` and the app stopped with "Failed to open file
    # /usr/share/secrets/resources.gresource"; Catfish's defs.py has the same, joined to
    # the module's own dir. A same-length binpatch (`././share/secrets`) suits only the
    # first, so the draft rewrites such string literals in `script:` into absolute paths
    # built from the module's own location, which suits both. Only full paths the
    # package itself ships count.
    # v1.1.12 (Pitivi): also the app's private module dirs under usr/lib, such as
    # usr/lib/x86_64-linux-gnu/pitivi/python/pitivi/configure.py with
    # `PKGDATADIR = '/usr/share/pitivi'` (the app stopped with "Error opening file
    # /usr/share/pitivi/ui/...").
    python_data_paths: Dict[str, List[str]] = {}
    for py_dir in sorted(root_dir.glob("usr/lib/python3*/dist-packages")) + sorted(
            root_dir.glob("usr/share/*")) + sorted(
            d for d in root_dir.glob("usr/lib/*") if not d.name.startswith("python")):
        if not py_dir.is_dir():
            continue
        for py in sorted(py_dir.rglob("*.py")):
            if not py.is_file() or py.is_symlink() or "__pycache__" in py.parts:
                continue
            # v1.1.10 (Hatari): an example under usr/share/doc named the app's data dir,
            # and the sed line for it failed the build because prune_docs: true (which
            # the draft always sets) removes that dir before script: runs.
            rel_py = py.relative_to(root_dir).as_posix()
            if any(rel_py == d or rel_py.startswith(d + "/") for d in PRUNE_DOC_DIRS):
                continue
            try:
                text = py.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            paths = sorted({m.group(2) for m in _PY_USR_LITERAL_RE.finditer(text)
                            if (root_dir / m.group(2).lstrip("/")).exists()
                            and not _HOST_DATA_USR_RE.match(m.group(2))})
            if paths:
                python_data_paths[py.relative_to(root_dir).as_posix()] = paths
    module_files = set(perl_modules)

    for cand in candidates:
        try:
            data = cand.read_bytes()
        except OSError:
            continue
        if cand in module_files:
            pattern = _HARDCODED_USR_HELPER_SCRIPT_RE
        elif data.startswith(b"\x7fELF"):
            pattern = _HARDCODED_USR_RE
        elif data.startswith(b"#!") and cand.parent != usr_bin and (
                cand in linked_launchers or usr_lib in cand.parents
                or any(root_dir / sub in cand.parents for sub in ("usr/sbin", "usr/games", "usr/libexec"))):
            # A helper script under usr/lib (v1.1.4) or a launcher script in usr/sbin,
            # usr/games or usr/libexec (v1.1.8): only full paths, checked below.
            pattern = _HARDCODED_USR_HELPER_SCRIPT_RE
        elif (data.startswith(b"#!") and cand.parent == usr_bin
              and b"python" in data.split(b"\n", 1)[0] and _PY_OWN_BIN_TEST_RE.search(data)):
            # v1.1.15 (Flowblade): a Python launcher that compares its own dir with
            # "/usr/bin" to find its modules; binpatch made that "././/bin", which never
            # matched. The build's relocate_python_usr_literals rewrites its paths instead.
            continue
        elif data.startswith(b"#!") and cand.parent == usr_bin:
            # A script launcher such as Foliate's `#!/usr/bin/gjs -m` reads its
            # resources from compiled-in absolute paths just like an ELF binary
            # ("Failed to open file /usr/share/<app>/<app>.gresource"); patching it
            # is safe because AppRun picks the interpreter by basename.
            pattern = _HARDCODED_USR_SCRIPT_RE
        else:
            continue
        hits = sorted({m.group().decode("ascii", "replace") for m in pattern.finditer(data)})
        if pattern is _HARDCODED_USR_RE and _USR16 in data:
            # Qt's QStringLiteral stores paths as UTF-16 (Lomiri Clock, v1.1.17); binpatch
            # relocates those that name a bundled file.
            hits16 = {m.group().decode("ascii", "replace")
                      for chunk in utf16_usr_strings(data) for m in pattern.finditer(chunk)}
            hits = sorted(set(hits) | {h for h in hits16 if (root_dir / h.lstrip("/")).exists()})
        if pattern is _HARDCODED_USR_RE and _USR32 in data:
            # wchar_t strings (wxWidgets' wxT(), Einstein's L"/usr/share/einstein/res", v1.1.23):
            # the build's binpatch relocates them, so the draft lists the file too.
            hits = sorted(set(hits) | {h for h in _utf32_usr_paths(data) if (root_dir / h.lstrip("/")).exists()})
        hits = [h for h in hits if not _HOST_DATA_USR_RE.match(h)]
        if pattern is _HARDCODED_USR_HELPER_SCRIPT_RE:
            # A helper script outside usr/bin (or a Perl module) counts only for paths its
            # own package ships.
            hits = [h for h in hits if (root_dir / h.lstrip("/")).exists()]
        # A /usr/libexec/<name> path counts only for a helper the package itself ships
        # (v1.1.4); a host helper such as polkit's must keep its real path.
        hits = [h for h in hits
                if not h.startswith("/usr/libexec/") or (root_dir / h.lstrip("/")).exists()]
        if pattern is _HARDCODED_USR_RE and _BARE_USR_SHARE_RE.search(data):
            # A bare "/usr/share" the program joins its own name to (GSmartControl 2.0's
            # data dir, v1.1.3).
            hits = sorted(set(hits) | {"/usr/share"})
        if pattern is _HARDCODED_USR_RE or (pattern is _HARDCODED_USR_SCRIPT_RE
                                            and b"python" not in data.split(b"\n", 1)[0]):
            # A sibling program the package ships, named by its full path (v1.1.14);
            # since v1.1.19 in shell launchers too (DavMail's `exec /usr/bin/davmail-server`).
            own = "/" + cand.relative_to(root_dir).as_posix()
            progs = {m.group().decode("ascii", "replace") for m in _HARDCODED_USR_PROG_RE.finditer(data)}
            # A shell launcher's own program may come from another package (DavMail's
            # davmail-server); the build keeps a /usr/bin path the AppDir lacks as a host
            # command, so every such path counts there.
            progs = {h for h in progs if h != own and h != "/usr/bin/env"
                     and (pattern is _HARDCODED_USR_SCRIPT_RE or (root_dir / h.lstrip("/")).is_file())}
            if progs:
                hits = sorted(set(hits) | progs)
        if pattern is _HARDCODED_USR_RE and _BARE_USR_RE.search(data):
            # The program's own data dir by its name (Powermanga's "/share/games/powermanga"
            # is stored as inline code, so no whole string names it).
            name_b = cand.name.encode()
            if (b"share/" + name_b in data or (b"/share/games/" in data and root_dir / "usr/games" in cand.parents)
                    or (b"share/" in data and any((root_dir / d / cand.name).is_dir()
                                                  for d in ("usr/share", "usr/share/games")))):
                hits = sorted(set(hits) | {"/usr"})
            for m in _SHARE_SUFFIX_RE.finditer(data):
                first = m.group(1).decode("ascii", "replace")
                second = (m.group(2) or b"").decode("ascii", "replace")
                own = (first not in _SHARED_SHARE_DIRS and (root_dir / "usr/share" / first).exists()) or (
                    first == "games" and second and (root_dir / "usr/share/games" / second).exists())
                if own:
                    hits = sorted(set(hits) | {"/usr"})
                    break
        if (pattern is _HARDCODED_USR_RE and (root_dir / "usr/libexec").is_dir()
                and _BARE_USR_LIBEXEC_RE.search(data)):
            # A bare "/usr/libexec" joined to the name of a helper the package ships (v1.1.4).
            hits = sorted(set(hits) | {"/usr/libexec"})
        if (hits and (pattern is _HARDCODED_USR_SCRIPT_RE
                      or (pattern is _HARDCODED_USR_HELPER_SCRIPT_RE and cand not in module_files
                          and root_dir / "usr/games" in cand.parents))
                and b"python" in data.split(b"\n", 1)[0]
                and all((root_dir / h.lstrip("/")).exists() for h in hits)):
            # v1.1.23 (pyRacerz, SolarWolf): the same for a Python launcher in usr/games;
            # its `././` paths broke once the game changed into $HOME or its data dir.
            # v1.1.18 (Video Downloader): a Python launcher's data paths are rewritten by
            # the build's relocate_python_usr_literals; a binpatch first turned
            # `'.' + "/usr/share/x"` into "/.././/share/x", which never matched.
            log.debug("Not binpatching Python launcher %s: the build rewrites its paths",
                      cand.relative_to(root_dir).as_posix())
            hits = []
        if hits and pattern is _HARDCODED_USR_RE and b"\x00APPDIR\x00" in data:
            # v1.1.18 (FreedroidRPG): an AppImage-aware program puts $APPDIR in front of
            # its compiled-in /usr paths itself; binpatch made that "$APPDIR././/share".
            log.debug("Not binpatching %s: it reads $APPDIR itself", cand.relative_to(root_dir).as_posix())
            hits = []
        if hits and all(h in _NO_RELOCATION_HITS for h in hits) and not any(
                (root_dir / m.group(1).decode("ascii", "replace")).is_dir()
                for m in _OWN_DOC_DATA_RE.finditer(data)):
            # Only translations and docs (HandBrake's ghb, GParted's gpartedbin): relocating
            # would make AppRun cd into usr/, and that became HandBrake's default "Save As"
            # folder (v1.1.3).
            log.debug("Not relocating %s: it only names %s", cand.relative_to(root_dir).as_posix(),
                      ", ".join(hits))
            hits = []
        if hits:
            rel_cand = cand.relative_to(root_dir).as_posix()
            matched_paths.append(rel_cand)
            usr_strings[rel_cand] = hits
        if pattern is _HARDCODED_USR_RE:
            found.update(_find_sonames(data))
            rel_elf = cand.relative_to(root_dir).as_posix()
            if _SELF_EXE_RE.search(data):
                # A static program (GearHead, v1.1.15) runs without the loader, so
                # /proc/self/exe is already the program itself: no loader_in_bin.
                if not _is_static_elf(cand):
                    self_exe_files.append(rel_elf)
                for m in _SIBLING_PROGRAM_RE.finditer(data):
                    sibling_programs.setdefault(m.group(1).decode("ascii"), rel_elf)
            for m in _QT_SQL_DRIVER_RE.finditer(data):
                qt_sql_drivers.setdefault(m.group(1).decode("ascii"), rel_elf)
            for m in _QT_SQL_DRIVER_UTF16_RE.finditer(data):
                qt_sql_drivers.setdefault(m.group(1).decode("utf-16-le"), rel_elf)
            for hit in _host_state_hits(data, etc_files):
                host_state_paths.setdefault(hit, rel_elf)

    apps_dir = root_dir / "usr/share/applications"
    root_program = ""
    if apps_dir.is_dir():
        for desk in sorted(apps_dir.rglob("*.desktop")):
            if not desk.is_file():
                continue
            desktop_files.append(desk.relative_to(root_dir).as_posix())
            for line in desk.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Icon="):
                    icon = line.split("=", 1)[1].strip()
                    if icon and icon not in desktop_icons:
                        desktop_icons.append(icon)
                elif line.startswith("Exec=") and not root_program:
                    root_program = _root_program_of(root_dir, line[5:])

    # Helpers in usr/libexec/ are exec'd by the app itself, bypassing AppRun, so under
    # bundle_libc they need wrap_bins: (e.g. gthumb 4's libexec/gthumb/video-thumbnailer
    # failed with "libexiv2.so.28: cannot open shared object file"). glycin loaders are
    # skipped: the automatic bwrap shim already runs them through the bundled loader.
    libexec_helpers: List[str] = []
    usr_libexec = root_dir / "usr/libexec"
    if usr_libexec.is_dir():
        for p in sorted(usr_libexec.rglob("*")):
            if not p.is_file() or p.is_symlink() or "glycin-loaders" in p.parts:
                continue
            try:
                with p.open("rb") as fh:
                    is_elf = fh.read(4) == b"\x7fELF"
            except OSError:
                continue
            if is_elf:
                libexec_helpers.append(p.relative_to(root_dir).as_posix())

    qml_imports: Set[str] = set()
    for qml in sorted(root_dir.rglob("*.qml")):
        if qml.is_file() and not qml.is_symlink():
            text = qml.read_text(encoding="utf-8", errors="replace")
            qml_imports.update(m.group(1) for m in _QML_IMPORT_RE.finditer(text))

    py_always, py_optional = scan_python_imports(root_dir)
    gi_namespaces, gi_optional_namespaces = scan_gi_namespaces(root_dir)

    return DebInspection(
        hardcoded_usr_paths=matched_paths,
        desktop_icons=desktop_icons,
        desktop_files=desktop_files,
        libexec_helpers=libexec_helpers,
        sonames=sorted(found),
        other_helpers=other_helpers,
        qml_imports=sorted(qml_imports),
        root_program=root_program,
        startup_wm_class=guess_startup_wm_class(root_dir, desktop_files, pkg_name),
        desktop_app_id=desktop_app_id_for_wm_class(root_dir, desktop_files, pkg_name),
        polkit_actions=sorted(p.name for p in (root_dir / "usr/share/polkit-1/actions").glob("*.policy")),
        usr_strings=usr_strings,
        python_imports=py_always,
        python_optional_imports=py_optional,
        self_exe_files=self_exe_files,
        java_launchers=_java_launchers(root_dir),
        sibling_programs=sibling_programs,
        python_data_paths=python_data_paths,
        qt_sql_drivers=qt_sql_drivers,
        host_state_paths=host_state_paths,
        gi_namespaces=gi_namespaces,
        gi_optional_namespaces=gi_optional_namespaces,
    )


# Packages whose part of the app runs as a separate D-Bus daemon (v1.1.13). The session
# or system bus starts only the host's copy: a bundled one is never found by D-Bus, so
# on a host without the package that part fails (GNOME Contacts: "Couldn't load EDS
# SourceRegistry"; Plasma System Monitor: no ksystemstats). Values say what the daemon does.
_DBUS_DAEMON_PACKAGES = {
    "evolution-data-server": "contacts and calendars",
    "geoclue-2.0": "location",
    "gnome-keyring": "the password keyring",
    "gnome-online-accounts": "online accounts",
    "ksystemstats": "system statistics",
    "localsearch": "file search",
    "tracker-miner-fs": "file search",
    # v1.1.16: GNOME Activity Journal, "Cannot connect to zeitgeist daemon".
    "zeitgeist-core": "the activity log",
}


def dbus_daemon_note(deps: Set[str]) -> str:
    """The draft note naming the D-Bus daemon packages in `deps`, or "" (v1.1.13)."""
    found = sorted(p for p in deps if p in _DBUS_DAEMON_PACKAGES)
    if not found:
        return ""
    names = ", ".join(f"{p} ({_DBUS_DAEMON_PACKAGES[p]})" for p in found)
    return ("D-Bus services the app uses run as their own daemons, which D-Bus starts only "
            f"from the host: {names}. Hosts without these packages lose that part "
            "(GNOME and KDE desktops usually have them).")


# Exec= programs that start something else: their name says nothing about the window.
_WM_CLASS_SKIP_PROGRAMS = frozenset({
    "sh", "bash", "dash", "env", "pkexec", "sudo", "python", "python3", "perl", "java",
    "gjs", "wine", "flatpak", "xdg-open", "x-terminal-emulator", "xterm", "gapplication",
})


def guess_startup_wm_class(root_dir: Path, desktop_files: Sequence[str], pkg_name: str) -> str:
    """The `startup_wm_class:` a draft should set, or "" (v1.1.10).

    Docks match a window to its launcher by `StartupWMClass=` and otherwise by the
    .desktop file's name, which AppImage integrators change. Qt (xcb) and GTK name a
    window's WM_CLASS instance after the program (argv[0] or g_get_prgname()), so the
    Exec= program's name matches, compared without case as docks do. In the second
    hard-app round 13 of 29 builds warned that no window matched (KTouch's
    org.kde.ktouch.desktop, window ktouch/ktouch); 11 had no StartupWMClass= and a file
    name other than the program's. Only that case is guessed: a file that has the key,
    or whose name already equals the program's, is left alone, and so are launchers
    run through a shell, an interpreter or pkexec, and terminal programs.
    """
    paths = [root_dir / f for f in desktop_files]
    paths = [p for p in paths if p.is_file()]
    if not paths:
        return ""
    desk = sorted(paths, key=lambda p: _desktop_rank(p, pkg_name))[0]
    exec_line = ""
    for line in desk.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("[") and line != "[Desktop Entry]":
            break  # [Desktop Action ...] groups have their own Exec=
        if line.startswith("StartupWMClass="):
            return ""
        if line.lower() == "terminal=true":
            return ""
        if line.startswith("Exec=") and not exec_line:
            exec_line = line[5:].strip()
    try:
        words = shlex.split(exec_line)
    except ValueError:
        words = exec_line.split()
    if not words:
        return ""
    prog = os.path.basename(words[0])
    if (not prog or prog in _WM_CLASS_SKIP_PROGRAMS or prog.startswith("python")
            or not re.fullmatch(r"[A-Za-z0-9._+-]+", prog)):
        return ""
    desktop_id = desk.name[:-len(".desktop")]
    if prog.lower() == desktop_id.lower():
        return ""
    return prog


_APP_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+){2,}")


def desktop_app_id_for_wm_class(root_dir: Path, desktop_files: Sequence[str], pkg_name: str) -> str:
    """The main .desktop file's id when it is an app ID with no StartupWMClass=, else "" (v1.1.21).

    GTK 4 apps name their windows after their GApplication ID, which is the .desktop
    file's name: GNOME Notes (bijiben) shows `org.gnome.Notes`, GNOME Mines
    `org.gnome.Mines`, Déjà Dup `org.gnome.DejaDup`. The draft used the program's
    name there (`bijiben`), so docks lost the icon once an integrator renamed the file.
    """
    paths = [p for p in (root_dir / f for f in desktop_files) if p.is_file()]
    if not paths:
        return ""
    desk = sorted(paths, key=lambda p: _desktop_rank(p, pkg_name))[0]
    desktop_id = desk.name[:-len(".desktop")]
    if not _APP_ID_RE.fullmatch(desktop_id):
        return ""
    for line in desk.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("[") and line != "[Desktop Entry]":
            break
        if line.startswith("StartupWMClass=") or line.lower() == "terminal=true":
            return ""
    return desktop_id


def _is_helper_program(path: Path) -> bool:
    """True for a dynamically linked, executable program (not a shared library).

    glibc's libc.so.6 is executable and has a program interpreter too, so anything
    named like a library (`.so` in its name) is never a program here.
    """
    from .report import read_elf_info

    if ".so" in path.name:
        return False
    try:
        if not path.stat().st_mode & 0o111:
            return False
    except OSError:
        return False
    info = read_elf_info(path)
    return info is not None and info.has_interp


# A shell line that runs the `java` program (`exec java ...`, `java -jar ...`,
# `"$JAVA" ...` is not matched: such scripts look for a runtime themselves).
_JAVA_CALL_RE = re.compile(rb"(?m)^[ \t]*(?:exec[ \t]+)?(?:/usr/bin/)?java[ \t]")


def _java_launchers(root_dir: Path) -> List[str]:
    """usr/bin shell scripts of the package that run `java` (v1.1.22)."""
    usr_bin = root_dir / "usr/bin"
    found: List[str] = []
    if not usr_bin.is_dir():
        return found
    for p in sorted(usr_bin.iterdir()):
        if not p.is_file() or p.is_symlink():
            continue
        try:
            head = p.read_bytes()[:65536]
        except OSError:
            continue
        if head.startswith(b"#!") and b"sh" in head.split(b"\n", 1)[0] and _JAVA_CALL_RE.search(head):
            found.append(p.relative_to(root_dir).as_posix())
    return found


def inspect_root_deb_entry(entry: PackageEntry) -> Optional[DebInspection]:
    """Download `entry` into a temporary directory, extract it, and inspect its ELF/desktop files."""
    if not entry.filename:
        return None
    with tempfile.TemporaryDirectory(prefix="pydeb2ai_draft_") as td:
        td_path = Path(td)
        if entry.filename.startswith(REMOTE_URL_PREFIXES):
            deb_path = td_path / Path(entry.filename).name
            log.info("Inspecting root .deb: %s", entry.filename)
            download_file(entry.filename, deb_path)
        else:
            deb_path = Path(entry.filename)
            if not deb_path.is_file():
                return None
            log.info("Inspecting local root .deb: %s", deb_path.name)
        extract_dir = td_path / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        extract_deb(deb_path, extract_dir)
        return inspect_extracted_deb(extract_dir, entry.name)


def _is_static_elf(path: Path) -> bool:
    """True for an ELF program without a PT_INTERP (needs no loader); False when unsure."""
    import struct
    try:
        with path.open("rb") as fh:
            head = fh.read(64)
            if len(head) < 64 or head[:4] != b"\x7fELF" or head[4] != 2 or head[5] != 1:
                return False  # only 64-bit little-endian programs are checked
            phoff, = struct.unpack_from("<Q", head, 0x20)
            phentsize, phnum = struct.unpack_from("<HH", head, 0x36)
            if not phnum or phentsize < 4:
                return False
            fh.seek(phoff)
            table = fh.read(phentsize * phnum)
    except OSError:
        return False
    if len(table) < phentsize * phnum:
        return False
    types = {struct.unpack_from("<I", table, i * phentsize)[0] for i in range(phnum)}
    return 1 in types and not types & {2, 3}  # PT_LOAD, no PT_DYNAMIC / PT_INTERP


def app_source_packages(index: AptIndex, entry: PackageEntry, deps: Set[str],
                        data: bool = False) -> List[str]:
    """The app's sibling packages worth inspecting: same source package, installed.

    That is the packages built from the app's source (`Source:` field) that the draft
    bundles, as dependencies or as Recommends it adds: OBS's `libobs0t64` and
    `obs-plugins`, GIMP's `libgimp-3.0-0`. Architecture-independent (`_all.deb`) data
    packages hold no programs and are skipped, as are -dev/-dbg/-doc packages. With
    `data=True` it returns those `_all.deb` siblings instead, up to 20 MB (v1.1.21: Auto
    Multiple Choice's Perl code, which asks for the Notify typelib, is in
    auto-multiple-choice-common).
    """
    src = entry.source or entry.name
    recommended = {alt for group in entry.recommends for alt in group}
    out: List[str] = []
    for name in sorted(deps | recommended):
        if name == entry.name or name.endswith(("-dev", "-dbg", "-dbgsym", "-doc")):
            continue
        sib, _ = index.select_best(name)
        if sib is None or sib.name != name or (sib.source or sib.name) != src:
            continue
        if sib.filename.endswith("_all.deb") != data:
            continue
        if data and sib.size > 20 * 1024 * 1024:
            continue
        out.append(name)
    return out


def _collapse_helper_targets(paths: Sequence[str]) -> List[str]:
    """Collapse helper programs into `wrap_bins:` globs.

    Two or more programs in one directory become `dir/*`; two or more directories under
    one parent that each hold a single program become `parent/*/*` (GIMP's
    `plug-ins/<name>/<name>`). `wrap_bins:` globs only wrap ELF programs, so scripts in
    the same directories are left alone.
    """
    by_dir: Dict[str, List[str]] = {}
    for p in paths:
        by_dir.setdefault(Path(p).parent.as_posix(), []).append(p)
    singles_by_parent: Dict[str, List[str]] = {}
    out: List[str] = []
    for d, items in sorted(by_dir.items()):
        if len(items) == 1:
            singles_by_parent.setdefault(Path(d).parent.as_posix(), []).append(items[0])
        else:
            out.append(f"{d}/*")
    for parent, items in sorted(singles_by_parent.items()):
        if len(items) > 1 and parent not in _SHARED_LIB_DIRS:
            out.append(f"{parent}/*/*")
        else:
            out.extend(items)
    return out


def _qml_module_packages(
    index: AptIndex, imports: Sequence[str], deps: Set[str], qt_major: int
) -> List[str]:
    """Map QML imports to `qml6-module-*` (Qt6) or `qml-module-*` (Qt5) packages.

    Debian names QML module packages after the module id: `QtQuick.Controls` ->
    `qml6-module-qtquick-controls`, `org.kde.kirigami` -> `qml6-module-org-kde-kirigami`.
    When the full id has no package the last component is dropped (`QtQml.Models` ->
    `qml6-module-qtqml`). Krita 6.0.1 imports QtQuick.Controls, .Layouts, .Shapes and
    .Window without depending on their packages ('module "QtQuick.Controls" plugin
    "qtquickcontrols2plugin" not found'). The app's own modules match no package.
    """
    prefix = "qml6-module-" if qt_major == 6 else "qml-module-"
    names = set(index.by_name)
    out: List[str] = []
    for module in imports:
        parts = module.lower().split(".")
        while parts:
            cand = prefix + "-".join(parts)
            if cand in names:
                if cand not in deps and cand not in out:
                    out.append(cand)
                break
            parts.pop()
    return out


def _collapse_relocation_targets(paths: Sequence[str]) -> List[str]:
    """Collapse multiple .so files in the same directory into a clean `dir/*.so` glob.

    Never in the shared library dirs (usr/lib, usr/lib/<triplet>): a glob there would
    also patch the bundled glibc and every other bundled library.
    """
    by_dir: Dict[str, List[str]] = {}
    others: List[str] = []
    for p in paths:
        pp = Path(p)
        if pp.suffix == ".so" and pp.parent.as_posix() not in _SHARED_LIB_DIRS:
            by_dir.setdefault(pp.parent.as_posix(), []).append(p)
        else:
            others.append(p)
    out = list(others)
    for d, items in sorted(by_dir.items()):
        if len(items) > 1:
            out.append(f"{d}/*.so")
        else:
            out.extend(items)
    return out


def draft_recipe_from_index(
    index: AptIndex,
    package_name: str,
    dist: str,
    host_dist: str,
    sources: Sequence[str],
    deb_arch: str = "amd64",
    excludedeblist_path: Optional[Path] = None,
    excludelist_path: Optional[Path] = None,
    inspection: Optional[DebInspection] = None,
    extras_path: Optional[Path] = None,
) -> DraftResult:
    """Analyze `package_name` in `index` and generate a validated starter YAML recipe.

    `extras_path` replaces the shipped `data/extras` (tests); see `_apply_known_extras`.
    """
    req_pkg = package_name.strip().lower()
    entry, is_virtual = index.select_best(req_pkg)
    if entry is None:
        raise RuntimeError(
            f"Package '{package_name}' not found in '{dist}' ({deb_arch}) APT index."
        )

    notes: List[str] = []
    if is_virtual:
        notes.append(f"Virtual package '{package_name}' resolved to '{entry.name}'.")

    transitional = _detect_transitional_target(index, entry)
    if transitional is not None:
        notes.append(
            f"Transitional package '{entry.name}' ({entry.version}) points to "
            f"'{transitional.name}' ({transitional.version})."
        )
        entry = transitional

    target_pkg = entry.name
    bundle_libc = needs_bundle_libc(dist, host_dist)
    triplet = _ARCH_MULTIARCH_TRIPLET.get(deb_arch, "x86_64-linux-gnu")

    deps = _collect_transitive_deps(index, entry)

    # Detect toolkits and runtimes from the transitive dependency graph
    has_qt6 = any(p.startswith(("libqt6core6", "libqt6gui6", "libqt6widgets6")) for p in deps)
    has_qt6_webengine = any(p.startswith("libqt6webenginecore") for p in deps)
    has_qt5 = any(p.startswith(("libqt5core5", "libqt5gui5", "libqt5widgets5")) for p in deps)
    if has_qt6 and has_qt5:
        # v1.1.7 (k4dirstat): a Qt5 app can pull in Qt6 through a library (polkit-qt6,
        # QCA) and was then drafted as a Qt6 app, so AppRun pointed QT_PLUGIN_PATH at the
        # qt6 plugins only and Qt5 stopped with "Could not find the Qt platform plugin
        # xcb". The app's own direct dependencies decide.
        direct = {alt for group in entry.depends for alt in group}
        qt5_direct = any(d.startswith(("libqt5core5", "libqt5gui5", "libqt5widgets5")) for d in direct)
        qt6_direct = any(d.startswith(("libqt6core6", "libqt6gui6", "libqt6widgets6")) for d in direct)
        if qt5_direct and not qt6_direct:
            has_qt6 = False
            has_qt6_webengine = False
            notes.append("Qt5 app: Qt6 is in the dependency tree only through libraries, "
                         "so the draft treats it as Qt5.")
    has_gtk4 = any(p.startswith("libgtk-4-") for p in deps)
    has_gtk3 = any(p.startswith("libgtk-3-") for p in deps)
    has_gtk2 = any(p.startswith("libgtk2.0-") for p in deps)
    has_python3 = any(p in ("python3", "python3-minimal") or p.startswith("libpython3.") for p in deps)
    has_cpp = "libstdc++6" in deps
    has_pipewire = any(p.startswith("libpipewire-0.3-") for p in deps)
    gst_plugin_pkgs = sorted(p for p in deps if p.startswith("gstreamer1.0-plugins-"))
    has_gstreamer = bool(gst_plugin_pkgs) or any(p.startswith("libgstreamer1.0-") for p in deps)
    has_gui = has_qt6 or has_qt5 or has_gtk4 or has_gtk3 or has_gtk2

    detected: List[str] = []
    if has_qt6:
        detected.append("Qt6")
    if has_qt6_webengine:
        detected.append("QtWebEngine")
    if has_qt5:
        detected.append("Qt5")
    if has_gtk4:
        detected.append("GTK4")
    if has_gtk3:
        detected.append("GTK3")
    if has_gtk2:
        detected.append("GTK2")
    if has_python3:
        detected.append("Python3")
    if has_cpp:
        detected.append("C++")
    if has_pipewire:
        detected.append("PipeWire")
    if has_gstreamer:
        detected.append("GStreamer")

    packages: List[str] = [target_pkg]
    env: Dict[str, str] = {}
    include_debs: List[str] = []
    include_libs: List[str] = []
    exclude: List[str] = []

    def _in_index(pkg: str) -> bool:
        """True when the target suite's index has `pkg` (directly or as a virtual name)."""
        e, _ = index.select_best(pkg)
        return e is not None

    # Toolkit-specific packages & environment variables
    if has_qt6:
        # No QT_PLUGIN_PATH / QML_IMPORT_PATH / QtWebEngine paths any more (v1.0.59): the
        # build writes a Qt6 qt.conf and sets the bundled plugin and QML dirs itself
        # (appdir.configure_qt_conf, qt6_env_defaults). Before, an app with a QML UI
        # (Kdenlive's splash and welcome screens) failed with "plugin
        # qtquickcontrols2plugin not found" unless the draft set QML_IMPORT_PATH.
        # Always add the SVG image plugin when available: Qt6 icon themes are SVG, and
        # without it toolbar icons silently disappear even if libqt6svg6 is a dependency.
        if _in_index("qt6-svg-plugins"):
            packages.append("qt6-svg-plugins")
        # WebP/TIFF/ICNS... decoders are a separate package that Qt apps rarely depend on;
        # Kdenlive's splash is a WebP ("splash-background.webp: Unsupported image format").
        if _in_index("qt6-image-formats-plugins"):
            packages.append("qt6-image-formats-plugins")
        # KDE Frameworks apps draw Breeze icons recoloured for the active colour scheme
        # only through the KDE platform theme. The host's platform theme cannot load
        # under bundle_libc (and may not exist), so without it a dark scheme shows dark
        # toolbar icons on a dark background (Kdenlive's first-run default).
        if "libkf6iconthemes6" in deps and _in_index("plasma-integration"):
            packages.append("plasma-integration")
            env["QT_QPA_PLATFORMTHEME"] = "kde"
            # The KDE platform theme makes Qt Quick apps use the `org.kde.desktop` style,
            # whose QML module is a separate package (v1.1.8): Haruna showed no window,
            # "module \"org.kde.desktop\" is not installed".
            if "libqt6qml6" in deps and _in_index("qml6-module-org-kde-desktop"):
                packages.append("qml6-module-org-kde-desktop")
        # KDE's spell checker (Sonnet) loads its hunspell/aspell backends as plugins from a
        # separate, only-Recommended package; without it Kate & co. log "Sonnet: No speller
        # backends available!" and spell checking is off. Dictionaries come from the host.
        if "libkf6sonnetcore6" in deps and _in_index("sonnet6-plugins"):
            packages.append("sonnet6-plugins")
        # Deepin's DTK widgets draw with the `chameleon` style from dde-qt6integration, a
        # Recommends of libdtk6widget6; without any bundled style Deepin Log Viewer
        # crashed at start in QStyle::proxy() (v1.1.14).
        if "libdtk6widget6" in deps and _in_index("dde-qt6integration"):
            packages.append("dde-qt6integration")
        if has_qt6_webengine:
            # The process, resources and locales are found through qt.conf and the
            # build's defaults; Chromium's sandbox cannot work inside the AppImage mount.
            env["QTWEBENGINE_DISABLE_SANDBOX"] = "1"
    elif has_qt5:
        env["QT_PLUGIN_PATH"] = f"$HERE/usr/lib/{triplet}/qt5/plugins"
        # v1.1.15: always, as for Qt6 (qt6-svg-plugins): qFlipper's QML images are SVG
        # ("Unsupported image format") and it depends on no Qt SVG package; icon themes
        # are SVG too. libqt5svg5 ships the svg imageformat and iconengine plugins.
        if _in_index("libqt5svg5"):
            packages.append("libqt5svg5")
        if "libkf5sonnetcore5" in deps and _in_index("sonnet-plugins"):
            packages.append("sonnet-plugins")
        if "libdtkwidget5" in deps and _in_index("dde-qt5integration"):
            packages.append("dde-qt5integration")

    if has_gtk4:
        if _in_index("libgtk-4-common"):
            packages.append("libgtk-4-common")
        if _in_index("glib-networking"):
            packages.append("glib-networking")
            if bundle_libc:
                include_debs.append("glib-networking")

    if (has_gtk3 or has_gtk4) and _in_index("librsvg2-common"):
        packages.append("librsvg2-common")

    if has_gtk2 and _in_index("gtk2-engines-pixbuf"):
        packages.append("gtk2-engines-pixbuf")
        if not bundle_libc:
            include_debs.extend(["gtk2-engines-pixbuf", "libcairo2"])

    if has_python3 and bundle_libc:
        for py_pkg in ("python3", "python3-minimal"):
            if _in_index(py_pkg):
                packages.append(py_pkg)
        include_debs.extend(["python3", "python3-minimal", "libpython3-stdlib"])

    # An app that links libgstreamer directly but pulls in no plugin packages (they are
    # only Recommends, e.g. gthumb 4) cannot play media once bundled: under bundle_libc the
    # bundled GStreamer may not use the host's plugins. Add the common playback set:
    # playbin (base), demuxers/effects (good), decoders (libav), GL sinks (gl), audio
    # output (pulseaudio, also served by PipeWire) and the toolkit's video sink.
    links_gstreamer = any(alt.startswith("libgstreamer") for group in entry.depends for alt in group)
    # v1.1.8: native builds too, whenever libgstreamer ends up bundled. The bundled
    # libgstreamer looks for plugins only next to itself, in the AppDir, where it finds its
    # core elements and nothing else, so the host's plugins are never used: Lollypop
    # (GStreamer through Python GI, no direct link) quit at start because `playbin` was
    # missing.
    # v1.1.15: cross-release builds too. Cozy and GNOME Music (GStreamer through Python GI,
    # resolute on trixie) stopped with "scaletempo is None" and "player is None": under
    # bundle_libc AppRun's GST_PLUGIN_SYSTEM_PATH_1_0 hides the host's plugins as well.
    # Java launchers with no Java runtime in the dependency tree (v1.1.22,
    # pixelmed-webstart-apps: "java: not found", on its own distro too).
    if (inspection is not None and inspection.java_launchers
            and not any(p.startswith(("default-jre", "openjdk-")) or p == "java-runtime"
                        for p in deps)
            and _in_index("default-jre")):
        packages.append("default-jre")
        notes.append("Java runtime added (default-jre): the app's launchers run java but "
                     "it depends on no runtime.")
        log.info("Draft: added default-jre (java run by %s)", ", ".join(inspection.java_launchers[:3]))
    if has_gui and not gst_plugin_pkgs and (links_gstreamer or has_gstreamer):
        playback = [
            "gstreamer1.0-plugins-base",
            "gstreamer1.0-plugins-good",
            "gstreamer1.0-libav",
            "gstreamer1.0-gl",
            "gstreamer1.0-pulseaudio",
        ]
        if has_gtk4:
            playback.append("gstreamer1.0-gtk4")
        elif has_gtk3:
            playback.append("gstreamer1.0-gtk3")
        added = [p for p in playback if _in_index(p)]
        if added:
            packages.extend(added)
            # Filtered against data/excludedeblist below, so only the blocked ones remain.
            include_debs.extend(added)
            notes.append("GStreamer playback plugins added (the app uses libgstreamer but depends on no plugins).")
            if not bundle_libc:
                # Native recipes spell out the GST_* defaults (see below).
                gst_plugin_pkgs = added

    # libgweather-4's location database is its own package on Ubuntu (gweather-locations,
    # only Recommended); without it PicPlanner aborted at start, "assertion failed: (db)"
    # (v1.1.16).
    if (any(d.startswith("libgweather-4") for d in deps) and "gweather-locations" not in deps
            and _in_index("gweather-locations")):
        packages.append("gweather-locations")
        notes.append("gweather-locations added (libgweather's location database, only Recommended).")

    if gst_plugin_pkgs:
        packages.extend(p for p in gst_plugin_pkgs if p not in packages)
        include_debs.extend(p for p in gst_plugin_pkgs if p not in include_debs)
    # Under bundle_libc the build sets these GST_* defaults itself (cli.py ->
    # gstreamer_env_defaults()), so only native recipes need them spelled out.
    if gst_plugin_pkgs and not bundle_libc:
        env["GST_PLUGIN_SYSTEM_PATH_1_0"] = f"$HERE/usr/lib/{triplet}/gstreamer-1.0"
        env["GST_PLUGIN_SCANNER_1_0"] = (
            f"$HERE/usr/lib/{triplet}/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"
        )
        env["GST_REGISTRY_1_0"] = f"/tmp/{target_pkg}-gst-registry.bin"

    # Libraries the app loads with dlopen() are not dependencies, so add their packages.
    if inspection and inspection.sonames:
        runtime_pkgs = _runtime_library_packages(
            index,
            inspection.sonames,
            deps,
            _load_list_entries(excludedeblist_path),
            _load_list_entries(excludelist_path),
        )
        if runtime_pkgs:
            packages.extend(runtime_pkgs)
            notes.append(
                "Runtime-loaded (dlopen) libraries added: " + ", ".join(runtime_pkgs) + "."
            )

    # No cross-release ABI overrides (libstdc++, pango, fontconfig, harfbuzz, wayland,
    # libgpg-error) since v1.0.48: the build's host check bundles exactly the packages
    # and libraries the building host has too old (hostcheck.py), and logs why.
    if bundle_libc:
        notes.append(
            "Host libraries the bundle needs newer versions of are kept by the build's host "
            "check (v1.0.48); no include_debs/include_libs needed for them."
        )

    # Prune bloat packages if present in tree (or standard GUI Mesa exclusions)
    if has_gui or any(p in deps for p in _MESA_EXCLUDES):
        exclude.extend(_MESA_EXCLUDES)
    if any(p in deps for p in _GNUPG_EXCLUDES):
        exclude.extend(_GNUPG_EXCLUDES)
    if "procps" in deps:
        exclude.append("procps")
    if "systemd" in deps:
        exclude.append("systemd")
    if "dbus-user-session" in deps:
        exclude.append("dbus-user-session")
    if "pkexec" in deps:
        exclude.append("pkexec")
        if not (inspection and inspection.root_program):
            notes.append(
                "Uses pkexec (excluded); launch the AppImage with 'sudo -E' if root privileges are required."
            )
    if "polkitd" in deps:
        exclude.append("polkitd")

    # QML modules the app imports but does not depend on (Krita 6: QtQuick.Controls,
    # .Layouts, .Shapes, .Window). Only for apps that use QML at all.
    if inspection and inspection.qml_imports and any(p.startswith(("libqt6qml6", "libqt5qml5")) for p in deps):
        qml_pkgs = _qml_module_packages(index, inspection.qml_imports, deps, 6 if has_qt6 else 5)
        qml_pkgs = [p for p in qml_pkgs if p not in packages]
        if qml_pkgs:
            packages.extend(qml_pkgs)
            notes.append("QML modules the app imports but does not depend on: " + ", ".join(qml_pkgs) + ".")

    # Qt SQL drivers the app names (v1.0.62): SQLite is a file-based store the app uses
    # by itself (Shotcut's thumbnail cache), so its driver is added; server drivers
    # (PostgreSQL, MySQL, ODBC, InterBase) only matter when the user points the app at a
    # server, so they are suggested as commented-out packages.
    sql_suggested: List[str] = []
    sql_drivers: Dict[str, str] = dict(inspection.qt_sql_drivers) if inspection else {}
    # Qt Help (v1.1.5) keeps its help collections (.qhc) in SQLite databases: without the
    # driver Octave's documentation viewer said "Could not setup the data required for the
    # documentation viewer. Maybe the Qt SQlite module is missing?".
    help_lib = next((p for p in deps if p in ("libqt6help6", "libqt5help5", "libqt5help5t64")), None)
    if help_lib and "QSQLITE" not in sql_drivers:
        sql_drivers["QSQLITE"] = help_lib
    if sql_drivers:
        sql_lib = "libqt6sql6" if has_qt6 else "libqt5sql5"
        if any(p == sql_lib or p == f"{sql_lib}t64" for p in deps):
            for drv in sorted(sql_drivers, key=lambda d: d != "QSQLITE"):
                pkg = f"{sql_lib}-{_QT_SQL_DRIVERS[drv]}"
                if pkg in deps or pkg in packages or not _in_index(pkg):
                    continue
                if drv == "QSQLITE":
                    packages.append(pkg)
                    log.info("Draft: added %s (Qt SQL driver %s named by %s)", pkg, drv, sql_drivers[drv])
                else:
                    sql_suggested.append(pkg)
                    log.info("Draft: suggested %s (Qt SQL driver %s named by %s)", pkg, drv, sql_drivers[drv])

    # Programs the app runs from its own directory (v1.0.62, Shotcut's ffmpeg/ffprobe).
    sibling_pkgs: List[str] = []
    if inspection and inspection.sibling_programs:
        for prog in sorted(inspection.sibling_programs):
            pkg = _SIBLING_PROGRAM_PACKAGES[prog]
            if pkg in deps or pkg in packages or pkg in sibling_pkgs or not _in_index(pkg):
                continue
            sibling_pkgs.append(pkg)
            log.info("Draft: added %s (%s runs `%s` from its own directory)", pkg, inspection.sibling_programs[prog], prog)
    if sibling_pkgs:
        packages.extend(sibling_pkgs)
        notes.append("Programs the app runs from its own directory added: " + ", ".join(sibling_pkgs) + ".")

    # Recommends built from the app's own source package carry parts of the app itself
    # (OBS's obs-plugins: PipeWire screen capture, ALSA and JACK), so they are added.
    app_src = entry.source or entry.name
    same_source: List[str] = []
    for group in entry.recommends:
        for alt in group:
            alt_entry, _ = index.select_best(alt)
            if alt_entry is not None and alt_entry.name == alt and (alt_entry.source or alt) == app_src:
                if alt not in packages and alt not in same_source:
                    same_source.append(alt)
                break
    if same_source:
        packages.extend(same_source)
        notes.append(
            f"Recommends built from the app's source package '{app_src}' added: " + ", ".join(same_source) + "."
        )

    # A package with no Depends at all whose program comes from what it recommends
    # (FreeDM, v1.1.17: a game data package with a launcher script that runs whichever
    # Doom engine is installed, `Recommends: dsda-doom | doom-engine`). Without the
    # engine the AppDir held no program and appimagetool could not tell its
    # architecture. The first available choice of each Recommends group is added.
    if not entry.depends and entry.recommends:
        runtime_recs: List[str] = []
        for group in entry.recommends:
            pick = next((alt for alt in group if _in_index(alt)), "")
            if pick and pick not in packages and pick not in runtime_recs:
                runtime_recs.append(pick)
        if runtime_recs:
            packages.extend(runtime_recs)
            notes.append("The app depends on nothing, so what it recommends is added "
                         "(it provides the program): " + ", ".join(runtime_recs) + ".")

    # LV2 hosts (v1.1.5): an app that loads LV2 plugins through lilv often only recommends
    # the plugin packages, and they are its features: every EasyEffects effect is one of
    # lsp-plugins-lv2, mda-lv2, zam-plugins. Recommends that provide `lv2-plugin` are added
    # (AppRun points LV2_PATH at the bundled usr/lib/lv2). Every LV2 alternative of a `|`
    # group is added, not only the first: the app loads plugins by URI, so the alternatives
    # are different features (EasyEffects' Bass Enhancer is Calf's, in
    # `lsp-plugins-lv2 | lsp-plugins | calf-plugins`).
    lv2_plugins: List[str] = []
    if any(d.startswith("liblilv-0") for d in deps):
        for group in entry.recommends:
            for alt in group:
                alt_entry, _ = index.select_best(alt)
                if alt_entry is not None and alt_entry.name == alt and "lv2-plugin" in alt_entry.provides:
                    if alt not in packages and alt not in same_source and alt not in lv2_plugins:
                        lv2_plugins.append(alt)
    if lv2_plugins:
        packages.extend(lv2_plugins)
        notes.append("LV2 plugins recommended by the app added: " + ", ".join(lv2_plugins) + ".")

    # Game data a Doom-style engine only recommends (v1.1.23, Chocolate Doom): without an
    # IWAD it stops with "No IWAD file was found". Recommends that provide a `*-wad`
    # package (freedoom provides doom-wad) are added, the first of each group.
    wad_recs: List[str] = []
    for group in entry.recommends:
        for alt in group:
            alt_entry, _ = index.select_best(alt)
            if alt_entry is not None and alt_entry.name == alt and any(
                    pv.endswith("-wad") for pv in alt_entry.provides):
                if alt not in packages and alt not in wad_recs:
                    wad_recs.append(alt)
                break
    if wad_recs:
        packages.extend(wad_recs)
        notes.append("Game data recommended by the engine added: " + ", ".join(wad_recs) + ".")

    # Engine plugins (v1.1.7, lxmusic): an app built on a separate engine it depends on
    # may only recommend the engine's plugins, and some are not optional. lxmusic starts
    # the XMMS2 daemon (xmms2-core), which quits without an output plugin
    # (xmms2-plugin-alsa is a Recommends), and lxmusic with it. Recommends with "-plugin"
    # in the name that are built from the same source package as one of the app's direct
    # dependencies (xmms2-plugin-* and xmms2-core both come from xmms2) are added.
    engine_plugins: List[str] = []
    direct_srcs: Set[str] = set()
    for group in entry.depends:
        for alt in group:
            dep_entry, _ = index.select_best(alt)
            if dep_entry is not None:
                if (dep_entry.source or dep_entry.name) != app_src:
                    direct_srcs.add(dep_entry.source or dep_entry.name)
                break
    if direct_srcs:
        for group in entry.recommends:
            for alt in group:
                if "-plugin" not in alt:
                    continue
                alt_entry, _ = index.select_best(alt)
                if (alt_entry is not None and alt_entry.name == alt
                        and (alt_entry.source or alt) in direct_srcs
                        and alt not in packages and alt not in same_source
                        and alt not in lv2_plugins and alt not in engine_plugins):
                    engine_plugins.append(alt)
                    break
    # v1.1.19 (Kontact): a direct dependency library may recommend the plugins built from
    # its own source: libkpim6grantleetheme6 recommends libgrantleetheme-plugins, and
    # without them Kontact's summary page stayed empty ("Plugin library
    # 'kde_grantlee_plugin' not found").
    lib_plugins: List[str] = []
    for group in entry.depends:
        for alt in group:
            dep_entry, _ = index.select_best(alt)
            if dep_entry is None:
                continue
            dep_src = dep_entry.source or dep_entry.name
            for rgroup in dep_entry.recommends:
                for ralt in rgroup:
                    if "-plugin" not in ralt:
                        continue
                    r_entry, _ = index.select_best(ralt)
                    if (r_entry is not None and r_entry.name == ralt
                            and (r_entry.source or ralt) == dep_src
                            and ralt not in packages and ralt not in same_source
                            and ralt not in lv2_plugins and ralt not in engine_plugins
                            and ralt not in lib_plugins):
                        lib_plugins.append(ralt)
                        break
            break
    if lib_plugins:
        packages.extend(lib_plugins)
        notes.append("Plugins that the app's libraries recommend, built from the same source, added: "
                     + ", ".join(lib_plugins) + ".")
    if engine_plugins:
        packages.extend(engine_plugins)
        notes.append("Plugins of an engine the app depends on, which it only recommends, added: "
                     + ", ".join(engine_plugins) + ".")

    # Python modules the app recommends are what its Python scripts import (Inkscape's
    # extensions need python3-lxml, -numpy, -scour, ...). The bundled Python cannot use
    # the host's modules, so add them.
    py_recommends: List[str] = []
    if has_python3:
        for group in entry.recommends:
            pick = next((alt for alt in group if alt.startswith("python3-") and _in_index(alt)), "")
            if pick and pick not in packages and pick not in py_recommends:
                py_recommends.append(pick)
    if py_recommends:
        packages.extend(py_recommends)
        notes.append("Python modules recommended by the app added: " + ", ".join(py_recommends) + ".")

    # Embedded or bundled Python cannot use the host's modules either, and apps that
    # embed Python (Blender) often do not depend on the modules their scripts import:
    # glTF export needs numpy, the downloader requests. Unindented imports run at load
    # time, so their python3-<module> packages are added; indented ones (inside a
    # function or try block, e.g. Blender's zstandard and OpenImageIO) are listed as
    # commented-out suggestions.
    py_module_pkgs: List[str] = []
    py_optional_pkgs: List[str] = []
    if has_python3 and inspection:
        for mods, out in ((inspection.python_imports, py_module_pkgs),
                          (inspection.python_optional_imports, py_optional_pkgs)):
            for mod in sorted(mods):
                pkg = _python_module_package(mod)
                if pkg in deps or pkg in packages or pkg in py_module_pkgs or pkg in out:
                    continue
                if pkg == "python3-pyqt6" and "python3-pyqt5" in deps:
                    # v1.1.23 (Krop): it tries PyQt6 first and falls back to the PyQt5 its
                    # package depends on; with PyQt6 added, Qt6 found no xcb plugin in the
                    # Qt5 QT_PLUGIN_PATH. The package's own Qt version is kept.
                    log.info("Draft: not adding python3-pyqt6 (`%s` imported by %s): the app "
                             "depends on python3-pyqt5", mod, mods[mod])
                    continue
                if _in_index(pkg) and index.select_best(pkg)[0].name == pkg:
                    out.append(pkg)
                    log.info("Draft: %s %s (`%s` imported by %s)",
                             "added" if out is py_module_pkgs else "suggested", pkg, mod, mods[mod])
    if py_module_pkgs:
        packages.extend(py_module_pkgs)
        notes.append("Python modules the app's scripts import added: " + ", ".join(py_module_pkgs) + ".")

    # GObject typelibs the app asks for (v1.1.12, Graphs): Ubuntu's graphs depends on
    # libadwaita but not on gir1.2-adw-1, so even on Ubuntu it stops with "Namespace Adw
    # not available". A typelib package that is neither a dependency nor already added,
    # and that the index has, is added.
    # Namespaces asked for only in a function or `try:` block are listed as
    # commented-out suggestions, like optional Python imports.
    gi_pkgs: List[str] = []
    gi_optional_pkgs: List[str] = []
    if inspection:
        for found, out in ((inspection.gi_namespaces, gi_pkgs),
                           (inspection.gi_optional_namespaces, gi_optional_pkgs)):
            for ns in sorted(found):
                cands = gi_namespace_packages(ns)
                if not cands or any(c in deps or c in packages or c in gi_pkgs or c in out for c in cands):
                    continue
                pick = next((c for c in cands if _in_index(c) and index.select_best(c)[0].name == c), "")
                if pick:
                    out.append(pick)
                    log.info("Draft: %s %s (namespace %s asked for by %s)",
                             "added" if out is gi_pkgs else "suggested", pick, ns, found[ns])
    if gi_pkgs:
        packages.extend(gi_pkgs)
        notes.append("GObject typelibs the app asks for added: " + ", ".join(gi_pkgs) + ".")
    daemon_note = dbus_daemon_note(deps)
    if daemon_note:
        notes.append(daemon_note)

    # Optional packages, excludes and variables the finished recipes add (v1.1.24).
    extras_note = _apply_known_extras(
        known_extras(target_pkg, extras_path), packages, include_debs, exclude, env, deps, triplet, _in_index)
    if extras_note:
        notes.append(extras_note)

    packages = _dedupe(packages)
    # Recommends the draft did not add (Kdenlive: frei0r-plugins, mediainfo, swh-plugins)
    # are listed as commented-out packages, so they are one uncomment away.
    skipped_recommends: List[str] = []
    for group in entry.recommends:
        if any(alt in packages or alt in deps for alt in group):
            continue
        pick = next((alt for alt in group if _in_index(alt)), "")
        if pick and pick not in skipped_recommends:
            skipped_recommends.append(pick)
    py_optional_pkgs = [p for p in py_optional_pkgs if p not in packages and p not in skipped_recommends]
    include_debs = _dedupe(include_debs)
    include_libs = _dedupe(include_libs)
    exclude = _dedupe(exclude)

    # Filter out no-op include_debs / include_libs when filter lists are supplied
    excl_debs = _load_list_entries(excludedeblist_path)
    if excl_debs is not None:
        include_debs = [p for p in include_debs if p in excl_debs]
        # Excludes data/excludedeblist already makes (Mesa, GnuPG, procps, systemd since
        # v1.0.53) would only repeat the global list in every recipe.
        exclude = [p for p in exclude if p not in excl_debs]
    excl_libs = _load_list_entries(excludelist_path)
    if excl_libs is not None:
        include_libs = [lib for lib in include_libs if lib in excl_libs]
    # A recommended package the exclude lists drop would never be bundled anyway.
    skipped_recommends = [
        p for p in skipped_recommends if p not in exclude and (excl_debs is None or p not in excl_debs)
    ]

    # Render clean, commented YAML
    mode_label = f"cross-release ({dist} on {host_dist})" if bundle_libc else f"native ({dist})"
    lines: List[str] = [
        "# Draft recipe generated by pydeb2ai --draft",
        f"# Package  : {target_pkg} ({entry.version})",
        f"# Mode     : {mode_label}",
        f"# Toolkits : {', '.join(detected) if detected else 'CLI / generic'}",
    ]
    # v1.1.2 (gnuplot): no .desktop file means a command-line program; the build writes a
    # terminal launcher and a placeholder icon for it.
    no_desktop = bool(inspection and not inspection.desktop_files)
    if no_desktop:
        notes.append("No .desktop file in the app's packages (a command-line program): the build "
                     "writes one with Terminal=true and a placeholder icon.")
    for note in notes:
        lines.append(f"# Note     : {note}")
        log.info("Draft: %s", note)
    # v1.1.9: files outside /usr that the AppImage cannot carry or redirect.
    for path, by in sorted((inspection.host_state_paths if inspection else {}).items()):
        if path.startswith("/var/"):
            warning = (f"{by} uses {path}, which only installing the Debian package creates; "
                       "on hosts without it the app may not start (create it there, or point the "
                       "app elsewhere with its own option or variable in env:).")
        else:
            warning = (f"{by} reads {path} from the HOST's /etc, not from the AppImage; on hosts "
                       "without it the app may fail (set the app's own config option or variable "
                       "in env: if it has one).")
        lines.append(f"# Warning  : {warning}")
        log.warning("Draft: %s", warning)
    # v1.1.11 (Riseup VPN, "Could not find helpers"): a polkit policy means the app runs
    # a helper as root through polkit, which only works when the host has the package
    # installed (the policy and the helper at its /usr path). A root_launcher app runs
    # the AppImage itself through pkexec instead and is not affected.
    polkit = inspection.polkit_actions if inspection else []
    if polkit and not (inspection and inspection.root_program):
        warning = (f"the package installs polkit actions ({', '.join(polkit[:3])}"
                   f"{', ...' if len(polkit) > 3 else ''}): it runs a helper as root through "
                   "polkit, which works only when the host has the Debian package installed; "
                   "in the AppImage the privileged part fails or reports a missing helper.")
        lines.append(f"# Warning  : {warning}")
        log.warning("Draft: %s", warning)
    lines.append("")
    # v1.1.3: native drafts relocate only the app's own files too (binpatch_files:), as
    # bundle_libc drafts always did. A whole-tree `binpatch: true` also pointed the
    # bundled ICU, xkbcommon and Qt at time zone and keyboard data that only the host
    # has, and Stellarium 24.3 hung on its splash screen. Libraries of other packages
    # that need relocating are found by the build (auto_binpatch_files, v1.1.3).
    needs_binpatch = False
    if inspection and inspection.hardcoded_usr_paths:
        log.debug("Detected hardcoded /usr paths in: %s", ", ".join(inspection.hardcoded_usr_paths))
    if inspection and inspection.desktop_icons:
        log.debug("Detected .desktop Icon= entries: %s", ", ".join(inspection.desktop_icons))

    # Under bundle_libc, global binpatch would corrupt the bundled glibc, so relocate
    # only the app's own binaries/modules (binpatch_files implies AppRun `cd $HERE/usr`).
    relocation_targets: List[str] = []
    if inspection and inspection.hardcoded_usr_paths:
        relocation_targets = _collapse_relocation_targets(inspection.hardcoded_usr_paths)
    # Apps that find their files by themselves, or through their own variables (v1.1.6):
    # no relocation, so AppRun stays in the caller's folder and relative file names work
    # (`nvim notes.txt`, `lmms -r song.mmpz -o song.wav`, Octave's `save`).
    self_locating = _SELF_LOCATING_APPS.get(target_pkg)
    self_locating_note = ""
    if self_locating and relocation_targets:
        app_env, why = self_locating
        relocation_targets = []
        series = _upstream_series(entry.version)
        for key, value in app_env.items():
            env.setdefault(key, value.format(triplet=triplet, series=series))
        self_locating_note = f"# No binpatch_files: {why}, so AppRun keeps the caller's folder."
        log.info("Draft: no binpatch_files for %s (%s)", target_pkg, why)

    bin_home = _BIN_HOME_APPS.get(target_pkg)
    if bin_home:
        for key, value in bin_home[0].items():
            env.setdefault(key, value.format(triplet=triplet))
        log.info("Draft: env for %s (%s)", target_pkg, bin_home[1])

    lines.append(f"app: {target_pkg}")
    if bundle_libc:
        lines.append("bundle_libc: true")
    # Under bundle_libc the app runs as `ld-linux app`, so its own executable is the
    # bundled loader in usr/lib/<triplet>/ and paths built from it miss usr/ (Krita's
    # plugins and resources, Blender's Python home). The loader copy in usr/bin fixes that.
    if bundle_libc and inspection and inspection.self_exe_files:
        shown = inspection.self_exe_files[:3] + (["..."] if len(inspection.self_exe_files) > 3 else [])
        lines.append("# The app looks up its own executable (" + ", ".join(shown) + "),")
        lines.append("# so start it through a loader copy in usr/bin")
        lines.append("loader_in_bin: true")
        log.info("Draft: loader_in_bin (own executable looked up by %s)", ", ".join(inspection.self_exe_files))
    if needs_binpatch:
        lines.append("binpatch: true")
    # Drop docs/man/info/lintian/bug trees (switch off if the app reads its help from usr/share/doc).
    lines.append("prune_docs: true")
    root_program = inspection.root_program if inspection else ""
    if root_program:
        lines.append("# The app's launcher runs it as root through pkexec: start the bundled program")
        lines.append("# that way (pkexec runs the AppImage file itself as root)")
        lines.append(f"root_launcher: {root_program}")
        log.info("Draft: root_launcher %s (the .desktop launcher runs it through pkexec)", root_program)
    wm_class = inspection.startup_wm_class if inspection and not root_program else ""
    app_id_class = inspection.desktop_app_id if inspection and has_gtk4 and not root_program else ""
    if app_id_class:
        lines.append("# Window class for docks: GTK 4 names windows after the app ID")
        lines.append(f"startup_wm_class: {app_id_class}")
        log.info("Draft: startup_wm_class %s (GTK 4 names its windows after the app ID)", app_id_class)
    elif wm_class:
        lines.append("# Window class for docks (Qt/GTK name windows after the program); the smoke")
        lines.append("# test says if the app's windows use another one")
        lines.append(f"startup_wm_class: {wm_class}")
        log.info("Draft: startup_wm_class %s (the .desktop file has no StartupWMClass=)", wm_class)
    if self_locating_note:
        lines.append(self_locating_note)
        if bundle_libc:
            # v1.1.24 (gnuplot from forky): under bundle_libc the build relocates bundled
            # libraries that name dirs the build host lacks (libasound's /usr/share/alsa)
            # and turns the cd into usr/ on for them, so `set output "x.png"` landed in
            # the AppImage again. The app's own folder matters more than those paths.
            lines.append("# Keep the caller's folder even if the build relocates a bundled library")
            lines.append("chdir_usr: false")
            log.info("Draft: chdir_usr: false (%s keeps the caller's folder)", target_pkg)
    if relocation_targets:
        if no_desktop:
            # binpatch makes AppRun cd into usr/, so a file name typed at the program's own
            # prompt (gnuplot's `load "x.gp"`, `set output "x.png"`) is looked up there.
            lines.append("# binpatch_files makes AppRun cd into usr/: file names typed inside the program")
            lines.append("# are then relative to usr/. If the program has environment variables for its")
            lines.append("# data dirs, set them in env: and drop binpatch_files.")
            log.info("Draft: binpatch_files on a command-line program; relative file names typed inside "
                     "it resolve from usr/ (prefer its own data-dir variables in env:)")
        lines.append("# Relocate hardcoded /usr paths in the app's own binaries/modules")
        lines.append("binpatch_files:")
        for target in relocation_targets:
            found_strings = _usr_strings_for(inspection, target)
            if found_strings:
                lines.append(f"  # has {', '.join(found_strings)}")
                log.info("Draft: binpatch_files %s (has %s)", target, ", ".join(found_strings))
            lines.append(f"  - {target}")
    helper_targets: List[str] = []
    if bundle_libc and inspection:
        helper_targets = list(inspection.libexec_helpers) + [
            t for t in _collapse_helper_targets(inspection.other_helpers) if t not in inspection.libexec_helpers
        ]
    if helper_targets:
        log.debug("Detected helper programs: %s", ", ".join(inspection.libexec_helpers + inspection.other_helpers))
        lines.append("# Helper programs the app starts itself (outside usr/bin) must also use the")
        lines.append("# bundled glibc; auto_wrap_bins only wraps those another bundled file names")
        lines.append("wrap_bins:")
        for helper in helper_targets:
            log.info("Draft: wrap_bins %s (program outside the bin dirs)", helper)
            lines.append(f"  - {helper}")

    if env:
        lines.append("")
        lines.append("env:")
        for k, v in env.items():
            lines.append(f'  {k}: "{v}"')
    beside_exe = _DATA_BESIDE_EXE_APPS.get(target_pkg)
    if (inspection and inspection.python_data_paths) or beside_exe:
        lines.append("")
        lines.append("script:")
    if inspection and inspection.python_data_paths:
        lines.append("  # Data paths written in the app's Python modules, rewritten to paths inside")
        lines.append("  # the AppImage built from each module's own location")
        for module, paths in sorted(inspection.python_data_paths.items()):
            lines.append(f"  # {module} has {', '.join(paths)}")
            log.info("Draft: script: rewrites %s in %s", ", ".join(paths), module)
            for line in python_literal_script_lines(module, paths):
                lines.append(f"  - {line}")
    if beside_exe:
        data_dir, why = beside_exe
        rel = data_dir[len("usr/"):]
        lines.append(f"  # {why}: links in usr/ to its data")
        lines.append(f'  - for f in {data_dir}/*; do ln -sfn "{rel}/${{f##*/}}" "usr/${{f##*/}}"; done')
        log.info("Draft: script: links %s into usr/ (%s)", data_dir, why)

    lines.append("")
    lines.append("ingredients:")
    lines.append(f"  dist: {dist}")
    lines.append("  sources:")
    for src in sources:
        lines.append(f"    - {src}")
    lines.append("  packages:")
    for pkg in packages:
        lines.append(f"    - {pkg}")
    if skipped_recommends:
        lines.append(f"    # Recommended by {target_pkg} but not added; uncomment the ones you want:")
        for pkg in skipped_recommends:
            lines.append(f"    # - {pkg}")
    if py_optional_pkgs:
        lines.append("    # Python modules the app's scripts import optionally; uncomment the ones you want:")
        for pkg in py_optional_pkgs:
            lines.append(f"    # - {pkg}")
    gi_optional_pkgs = [p for p in gi_optional_pkgs if p not in packages and p not in skipped_recommends]
    if gi_optional_pkgs:
        lines.append("    # GObject typelibs the app's scripts ask for optionally; uncomment the ones you want:")
        for pkg in gi_optional_pkgs:
            lines.append(f"    # - {pkg}")
    sql_suggested = [p for p in sql_suggested if p not in packages and p not in skipped_recommends]
    if sql_suggested:
        lines.append("    # Qt SQL drivers for database servers the app can use; uncomment the ones you want:")
        for pkg in sql_suggested:
            lines.append(f"    # - {pkg}")

    if include_debs:
        lines.append("  include_debs:")
        for pkg in include_debs:
            lines.append(f"    - {pkg}")

    if include_libs:
        lines.append("  include_libs:")
        for lib in include_libs:
            lines.append(f"    - {lib}")

    if exclude:
        lines.append("  exclude:")
        for pkg in exclude:
            lines.append(f"    - {pkg}")

    lines.append("")

    yaml_text = "\n".join(lines)
    # Self-validate with pydeb2ai's strict schema validator
    load_recipe_text(yaml_text)

    return DraftResult(
        app=target_pkg,
        requested_package=package_name,
        resolved_package=target_pkg,
        version=entry.version,
        dist=dist,
        host_dist=host_dist,
        bundle_libc=bundle_libc,
        detected_toolkits=detected,
        notes=notes,
        yaml_text=yaml_text,
    )


def _apply_known_extras(
    entries: Sequence[str],
    packages: List[str],
    include_debs: List[str],
    exclude: List[str],
    env: Dict[str, str],
    deps: Set[str],
    triplet: str,
    in_index,
) -> str:
    """Add a `data/extras` section's entries to the draft's lists, in place (v1.1.24).

    24 of the 99 verified recipes were a plain draft plus optional extras (Brasero's
    burning tools, Xsane's OCR, Sigil's dictionary). Their lines now come from the data
    file, so a draft is the finished recipe. A package the target suite lacks is skipped
    (names change between releases); a variable the draft already sets is kept.
    Returns the draft's `# Note` text, or "" when nothing was added.
    """
    added: List[str] = []
    skipped: List[str] = []
    for entry in entries:
        if "=" in entry and not entry.startswith(("+", "!")):
            key, value = entry.split("=", 1)
            key = key.strip()
            if key and key not in env:
                env[key] = value.strip().replace("{triplet}", triplet)
                added.append(key)
            continue
        kind, name = (entry[0], entry[1:].strip()) if entry[0] in "+!" else ("", entry)
        if not in_index(name):
            # An exclude of a package the suite lacks would do nothing either.
            skipped.append(name)
            continue
        if kind == "!":
            if name not in exclude:
                exclude.append(name)
                added.append("no " + name)
            continue
        if kind == "+" and name not in include_debs:
            include_debs.append(name)
        if name not in packages and (kind == "" or name not in deps):
            packages.append(name)
        added.append(name)
    if skipped:
        log.info("Draft: known extras not in this suite, skipped: %s", ", ".join(skipped))
    if not added:
        return ""
    log.info("Draft: known extras from data/extras: %s", ", ".join(added))
    return ("Known extras from data/extras (optional features or size trims of the finished recipe): "
            + ", ".join(added) + ". Delete the ones you don't want.")


def _usr_strings_for(inspection: Optional[DebInspection], target: str, limit: int = 4) -> List[str]:
    """The hardcoded /usr strings found in the file(s) a binpatch_files entry covers."""
    if inspection is None:
        return []
    found: List[str] = []
    for rel, hits in sorted(inspection.usr_strings.items()):
        if rel == target or Path(rel).match(target):
            found.extend(h for h in hits if h not in found)
    return found[:limit] + (["..."] if len(found) > limit else [])


def draft_recipe(
    package_name: str,
    dist: Optional[str] = None,
    host_dist: Optional[str] = None,
    system_arch: str = "x86_64",
    extra_sources: Optional[Sequence[str]] = None,
    data_dir: Optional[Path] = None,
    inspect_deb: bool = True,
) -> DraftResult:
    """Fetch APT indexes for `dist` and draft a starter YAML recipe for `package_name`."""
    resolved_host = (host_dist or detect_host_dist()).strip().lower()
    resolved_dist = (dist or resolved_host).strip().lower()
    deb_arch = deb_arch_from_system(system_arch)
    sources = default_sources_for_dist(resolved_dist, extra_sources=extra_sources, deb_arch=deb_arch)

    index = AptIndex()
    index.update_from_sources(sources, deb_arch=deb_arch)

    inspection: Optional[DebInspection] = None
    if inspect_deb:
        entry, _ = index.select_best(package_name.strip().lower())
        if entry is not None:
            trans = _detect_transitional_target(index, entry)
            if trans is not None:
                entry = trans
            try:
                inspection = inspect_root_deb_entry(entry)
            except Exception as exc:
                log.warning("Root .deb inspection skipped (%s)", exc)
            if inspection is not None:
                for sib_name in app_source_packages(index, entry, _collect_transitive_deps(index, entry)):
                    sib, _ = index.select_best(sib_name)
                    try:
                        sib_insp = inspect_root_deb_entry(sib) if sib is not None else None
                    except Exception as exc:
                        log.warning("Inspection of %s skipped (%s)", sib_name, exc)
                        continue
                    if sib_insp is not None:
                        inspection.merge(sib_insp)
                # Data siblings only count for the typelibs their scripts ask for (v1.1.21).
                for sib_name in app_source_packages(index, entry, _collect_transitive_deps(index, entry),
                                                    data=True):
                    sib, _ = index.select_best(sib_name)
                    try:
                        sib_insp = inspect_root_deb_entry(sib) if sib is not None else None
                    except Exception as exc:
                        log.warning("Inspection of %s skipped (%s)", sib_name, exc)
                        continue
                    if sib_insp is not None:
                        for k, v in sib_insp.gi_namespaces.items():
                            inspection.gi_namespaces.setdefault(k, v)
                            inspection.gi_optional_namespaces.pop(k, None)
                        for k, v in sib_insp.gi_optional_namespaces.items():
                            if k not in inspection.gi_namespaces:
                                inspection.gi_optional_namespaces.setdefault(k, v)

    excl_debs = (data_dir / "excludedeblist") if data_dir else None
    excl_libs = (data_dir / "excludelist") if data_dir else None

    return draft_recipe_from_index(
        index=index,
        package_name=package_name,
        dist=resolved_dist,
        host_dist=resolved_host,
        sources=sources,
        deb_arch=deb_arch,
        excludedeblist_path=excl_debs,
        excludelist_path=excl_libs,
        inspection=inspection,
    )
