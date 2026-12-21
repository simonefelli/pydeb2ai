"""Automatic YAML recipe drafter for pydeb2ai.

Queries Debian APT Packages indexes (using pydeb2ai.apt) for a target package,
inspects its transitive dependency tree, and emits a ready-to-test YAML recipe
applying verified heuristics for cross-release (bundle_libc), Qt5/Qt6/WebEngine,
GTK2/GTK3/GTK4, Python 3, and Mesa/GnuPG bloat pruning.
"""

from collections import deque
from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import tempfile
from typing import Dict, List, Optional, Sequence, Set

from .appdir import extract_deb
from .apt import REMOTE_URL_PREFIXES, AptIndex, PackageEntry, deb_arch_from_system, download_file, read_list_file
from .recipe import load_recipe_text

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
_HARDCODED_USR_RE = re.compile(rb"/usr/(?:share/|lib/(?!debug/))[A-Za-z0-9._+-]+")

# Library sonames named as strings in the app's own ELF files. A library the app
# loads with dlopen() at runtime is never a package dependency, so it is missing from
# the AppDir unless the recipe lists it: Audacity 3.7.7 opens `libavformat.so.%d`
# (FFmpeg import/export, trying each supported major version) and `libmp3lame.so.0`
# (MP3 export). Also searched as UTF-32LE, the wchar_t encoding of wxWidgets' L"..."
# literals, where Audacity keeps `libmp3lame.so.0`.
_SONAME_RE = re.compile(rb"\blib[A-Za-z0-9_.+-]+?\.so\.(?:[0-9]+|%d)\b")
_UTF32_RUN_RE = re.compile(rb"(?:[\x21-\x7e]\x00\x00\x00){8,}")


def _find_sonames(data: bytes) -> Set[str]:
    """Return library sonames named in `data`, as plain or UTF-32LE strings."""
    found = {m.group().decode("ascii") for m in _SONAME_RE.finditer(data)}
    for run in _UTF32_RUN_RE.finditer(data):
        text = run.group().decode("utf-32-le").encode("ascii")
        found.update(m.group().decode("ascii") for m in _SONAME_RE.finditer(text))
    return found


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
            if not pkg or pkg in deps:
                continue
        if excl_debs is not None and pkg in excl_debs:
            continue
        if pkg not in out:
            out.append(pkg)
    return out
# Interpreted launchers (gjs/Python/shell) in usr/bin often build their data paths
# from a bare `/usr/share` prefix, e.g. Foliate's `build_filenamev(['/usr/share',
# pkg.name, ...])`, so for scripts any `/usr/share` or `/usr/lib` component counts.
_HARDCODED_USR_SCRIPT_RE = re.compile(rb"/usr/(?:share|lib)(?![A-Za-z0-9._+-])|/usr/(?:share|lib)/[A-Za-z0-9._+-]+")


@dataclass
class DebInspection:
    """Results from inspecting an extracted root .deb package."""

    hardcoded_usr_paths: List[str] = field(default_factory=list)
    desktop_icons: List[str] = field(default_factory=list)
    # ELF helper programs under usr/libexec/ that the app starts as separate processes.
    libexec_helpers: List[str] = field(default_factory=list)
    # Library sonames named in the app's ELF files (dlopen() candidates), e.g.
    # `libmp3lame.so.0`, or `libavformat.so.%d` for "any major version".
    sonames: List[str] = field(default_factory=list)


def inspect_extracted_deb(root_dir: Path, pkg_name: str) -> DebInspection:
    """Scan extracted root .deb for hardcoded /usr/share or /usr/lib paths in ELF binaries/modules and usr/bin scripts."""
    matched_paths: List[str] = []
    desktop_icons: List[str] = []
    found: Set[str] = set()

    candidates: List[Path] = []
    usr_bin = root_dir / "usr/bin"
    if usr_bin.is_dir():
        for p in sorted(usr_bin.iterdir()):
            if p.is_file() and not p.is_symlink():
                candidates.append(p)

    usr_lib = root_dir / "usr/lib"
    if usr_lib.is_dir():
        for p in sorted(usr_lib.rglob("*.so*")):
            if not p.is_file() or p.is_symlink():
                continue
            rel_parts = p.relative_to(root_dir).parts
            if pkg_name in rel_parts:
                candidates.append(p)

    for cand in candidates:
        try:
            data = cand.read_bytes()
        except OSError:
            continue
        if data.startswith(b"\x7fELF"):
            pattern = _HARDCODED_USR_RE
        elif data.startswith(b"#!") and cand.parent == usr_bin:
            # A script launcher such as Foliate's `#!/usr/bin/gjs -m` reads its
            # resources from compiled-in absolute paths just like an ELF binary
            # ("Failed to open file /usr/share/<app>/<app>.gresource"); patching it
            # is safe because AppRun picks the interpreter by basename.
            pattern = _HARDCODED_USR_SCRIPT_RE
        else:
            continue
        if pattern.search(data):
            matched_paths.append(cand.relative_to(root_dir).as_posix())
        if pattern is _HARDCODED_USR_RE:
            found.update(_find_sonames(data))

    apps_dir = root_dir / "usr/share/applications"
    if apps_dir.is_dir():
        for desk in sorted(apps_dir.rglob("*.desktop")):
            if not desk.is_file():
                continue
            for line in desk.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("Icon="):
                    icon = line.split("=", 1)[1].strip()
                    if icon and icon not in desktop_icons:
                        desktop_icons.append(icon)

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

    return DebInspection(
        hardcoded_usr_paths=matched_paths,
        desktop_icons=desktop_icons,
        libexec_helpers=libexec_helpers,
        sonames=sorted(found),
    )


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


def _collapse_relocation_targets(paths: Sequence[str]) -> List[str]:
    """Collapse multiple .so files in the same directory into a clean `dir/*.so` glob."""
    by_dir: Dict[str, List[str]] = {}
    others: List[str] = []
    for p in paths:
        pp = Path(p)
        if pp.suffix == ".so":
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
) -> DraftResult:
    """Analyze `package_name` in `index` and generate a validated starter YAML recipe."""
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
    has_qt5_svg = any(p.startswith("libqt5svg5") for p in deps)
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
        e, _ = index.select_best(pkg)
        return e is not None

    # Toolkit-specific packages & environment variables
    if has_qt6:
        env["QT_PLUGIN_PATH"] = f"$HERE/usr/lib/{triplet}/qt6/plugins"
        # Qt looks for QML modules next to the executable (the bundled ld-linux under
        # bundle_libc) or in its compiled-in /usr path, so an app with a QML UI (Kdenlive's
        # splash and welcome screens) fails with "plugin qtquickcontrols2plugin not found".
        if any(p.startswith("libqt6qml6") for p in deps):
            env["QML_IMPORT_PATH"] = f"$HERE/usr/lib/{triplet}/qt6/qml"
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
        # KDE's spell checker (Sonnet) loads its hunspell/aspell backends as plugins from a
        # separate, only-Recommended package; without it Kate & co. log "Sonnet: No speller
        # backends available!" and spell checking is off. Dictionaries come from the host.
        if "libkf6sonnetcore6" in deps and _in_index("sonnet6-plugins"):
            packages.append("sonnet6-plugins")
        if has_qt6_webengine:
            env["QTWEBENGINEPROCESS_PATH"] = "$HERE/usr/lib/qt6/libexec/QtWebEngineProcess"
            env["QTWEBENGINE_RESOURCES_PATH"] = "$HERE/usr/share/qt6/resources/"
            env["QTWEBENGINE_LOCALES_PATH"] = "$HERE/usr/share/qt6/translations/qtwebengine_locales/"
            env["QTWEBENGINE_DISABLE_SANDBOX"] = "1"
    elif has_qt5:
        env["QT_PLUGIN_PATH"] = f"$HERE/usr/lib/{triplet}/qt5/plugins"
        if has_qt5_svg and _in_index("libqt5svg5"):
            packages.append("libqt5svg5")
        if "libkf5sonnetcore5" in deps and _in_index("sonnet-plugins"):
            packages.append("sonnet-plugins")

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
    if bundle_libc and has_gui and links_gstreamer and not gst_plugin_pkgs:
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
            notes.append("GStreamer playback plugins added (the app links libgstreamer but depends on no plugins).")

    if gst_plugin_pkgs:
        packages.extend(gst_plugin_pkgs)
        include_debs.extend(gst_plugin_pkgs)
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

    # Cross-release ABI overrides
    if bundle_libc:
        if has_cpp:
            include_debs.append("libstdc++6")
            include_libs.extend(["libstdc++.so.6", "libgcc_s.so.1", "libharfbuzz.so.0"])
        if has_gtk3 or has_gtk4:
            include_debs.extend([
                "libpango-1.0-0",
                "libpangocairo-1.0-0",
                "libpangoft2-1.0-0",
                "libfontconfig1",
            ])
            include_libs.extend([
                "libharfbuzz.so.0",
                "libpango-1.0.so.0",
                "libpangocairo-1.0.so.0",
                "libpangoft2-1.0.so.0",
                "libfontconfig.so.1",
            ])
        # Any cross-release app pulling libwayland-client0 (GTK4, mpv, etc.) needs
        # the newer Wayland client library kept so symbols like wl_fixes_interface resolve.
        if has_gtk4 or "libwayland-client0" in deps:
            include_libs.append("libwayland-client.so.0")
        # Any cross-release app pulling libfontconfig1 (GTK, libass/mpv, Qt) needs
        # Fontconfig 2.17+ kept so newer symbols like FcConfigSetDefaultSubstitute resolve.
        if "libfontconfig1" in deps:
            include_debs.append("libfontconfig1")
            include_libs.append("libfontconfig.so.1")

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
        notes.append(
            "Uses pkexec (excluded); launch the AppImage with 'sudo -E' if root privileges are required."
        )
    if "polkitd" in deps:
        exclude.append("polkitd")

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
    include_debs = _dedupe(include_debs)
    include_libs = _dedupe(include_libs)
    exclude = _dedupe(exclude)

    # Filter out no-op include_debs / include_libs when filter lists are supplied
    excl_debs = _load_list_entries(excludedeblist_path)
    if excl_debs is not None:
        include_debs = [p for p in include_debs if p in excl_debs]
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
    for note in notes:
        lines.append(f"# Note     : {note}")
    lines.append("")
    needs_binpatch = bool(inspection and inspection.hardcoded_usr_paths and not bundle_libc)
    if inspection and inspection.hardcoded_usr_paths:
        log.debug("Detected hardcoded /usr paths in: %s", ", ".join(inspection.hardcoded_usr_paths))
    if inspection and inspection.desktop_icons:
        log.debug("Detected .desktop Icon= entries: %s", ", ".join(inspection.desktop_icons))

    # Under bundle_libc, global binpatch would corrupt the bundled glibc, so relocate
    # only the app's own binaries/modules (binpatch_files implies AppRun `cd $HERE/usr`).
    relocation_targets: List[str] = []
    if bundle_libc and inspection and inspection.hardcoded_usr_paths:
        relocation_targets = _collapse_relocation_targets(inspection.hardcoded_usr_paths)

    lines.append(f"app: {target_pkg}")
    if bundle_libc:
        lines.append("bundle_libc: true")
    if needs_binpatch:
        lines.append("binpatch: true")
    # Drop docs/man/info/lintian/bug trees (switch off if the app reads its help from usr/share/doc).
    lines.append("prune_docs: true")
    if relocation_targets:
        lines.append("# Relocate hardcoded /usr paths in app binaries/modules (bundled libc untouched)")
        lines.append("binpatch_files:")
        for target in relocation_targets:
            lines.append(f"  - {target}")
    if bundle_libc and inspection and inspection.libexec_helpers:
        log.debug("Detected libexec helper programs: %s", ", ".join(inspection.libexec_helpers))
        lines.append("# Helper programs the app starts itself must also use the bundled glibc")
        lines.append("wrap_bins:")
        for helper in inspection.libexec_helpers:
            lines.append(f"  - {helper}")

    if env:
        lines.append("")
        lines.append("env:")
        for k, v in env.items():
            lines.append(f'  {k}: "{v}"')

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
