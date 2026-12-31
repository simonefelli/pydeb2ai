"""Command-line interface and build orchestrator for pydeb2ai.

Two entry points share the logging setup: `run_build()` turns a recipe into an
AppImage, `run_draft()` (`--draft PKG`) writes a starter recipe (see `drafter.py`).

`run_build()` runs four timed phases:

  1. APT (acquisition and resolution, also run by `--dry-run`):
     load and validate the YAML recipe (`recipe.py`); fetch GitHub release `.deb`s,
     run `ingredients.script`, copy/download `ingredients.debs`; load
     `data/excludedeblist` (minus `include_debs:`, plus `exclude:`/`pretend:`); index
     the local `.deb`s and the APT sources (PPAs, `sources:`, read in parallel); resolve
     the packages and their dependencies (`apt.py`); the package half of the host check
     bundles what the host has too old (`hostcheck.py`); then the queued `.deb`s are
     downloaded `--jobs` at a time and each is SHA256-checked (v1.0.56).
  2. Extract: run `ingredients.post_script`, then unpack exactly this build's `.deb`s
     into a fresh `<app>/<app>.AppDir` (`appdir.py`).
  3. Prepare: icons; flatten auxiliary lib dirs; WebKitGTK relocation; AppRun with
     the recipe's `env:` plus automatic GTK/MLT/GStreamer defaults (`apprun.py`);
     `.desktop` and `qt.conf`; `prune_docs:` and `binpatch_files:`; the recipe's
     `script:`; desktop validation; GLib schema, MIME and gdk-pixbuf caches; the
     ld-linux shims (glycin bwrap, python3, QtWebEngine, gst-plugin-scanner,
     `wrap_bins:`, auto-wrapped helpers) and `loader_in_bin`; version detection
     (`packager.py`); global `binpatch:` / `union:`; the library half of the host
     check and `data/excludelist` pruning; `.DirIcon`; `post_script:`; permission
     clean-up; and the read-only build reports (`report.py`).
  4. Package: `appimagetool` (SquashFS) or `uruntime` (DwarFS), into `./out/` or the
     `-o`/`output:` target.
  5. Smoke test (v1.0.55): start the AppDir's AppRun under Xvfb for a few seconds and
     report an early quit, loader errors and libraries loaded from the host that the
     bundle lacks (`smoketest.py`). It only logs; `--no-smoke-test` or
     `smoke_test: false` skips it.

The run ends with a timing summary and a recap of every WARNING; a failure logs
the error, the warnings before it and the debug-log path, and returns exit code 1.
"""

import argparse
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

from . import __app_name__, __version__
from .appdir import (
    apply_debian_alternatives,
    write_fallback_desktop,
    apply_binpatch,
    apply_binpatch_files,
    build_union_preload,
    compile_schemas_and_mime,
    configure_qt_conf,
    copy_desktop_files,
    main_package_desktop_names,
    copy_hicolor_icons,
    LIBC_LIBS,
    delete_blacklisted,
    desktop_icon_report,
    ensure_diricon,
    extract_deb,
    flatten_aux_lib_dirs,
    generate_pixbuf_cache,
    get_initial_icon,
    gstreamer_env_defaults,
    gtk4_env_defaults,
    install_glycin_bwrap_shim,
    install_gst_plugin_scanner_shim,
    install_python3_libc_shim,
    drop_python_sitecustomize_links,
    install_qtwebengine_libc_shim,
    install_wrap_bins_shims,
    link_bundled_java,
    env_python_shebangs,
    link_kf_kioexec,
    link_openssl_dir,
    relocate_gjs_package_init,
    relocate_java_wrappers,
    fill_common_license_links,
    relocate_perl_usr_literals,
    relocate_python_usr_literals,
    relocate_bundled_shell_scripts,
    fix_dpkg_architecture_calls,
    link_top_share_for_lib_programs,
    relocate_ogre_plugin_folders,
    relocate_ogre_resource_files,
    link_appdir_aware_game_data,
    link_bin_share,
    link_games_share,
    link_sibling_programs,
    patch_perl_diagnostics,
    relocate_tcl_pkgindex,
    relocate_tcl_script_paths,
    install_gnustep_app_loaders,
    build_aspell_hashes,
    patch_ctypes_find_library,
    relativize_jar_class_paths,
    install_jar_launchers,
    link_java_runtime,
    add_jna_dispatch_to_jars,
    relocate_openmw_config,
    relocate_matplotlib_data,
    relocate_r_home,
    auto_wrap_named_helpers,
    auto_wrap_path_bins,
    install_loader_in_bin,
    media_env_defaults,
    path_env_defaults,
    qt6_env_defaults,
    relocate_webkitgtk,
    normalize_and_validate_desktop,
    set_startup_wm_class,
    install_root_launcher,
    relativize_bundled_links,
    bypass_qtchooser,
    normalize_permissions,
    prune_doc_dirs,
    run_recipe_script,
    fix_desktop_icon_entry,
    strip_desktop_icon_extensions,
)
from .lint import run_lint
from .manifest import build_manifest, check_outdated, log_outdated, write_manifest
from .apprun import (
    apprun_is_generated, bundled_dbus_services, detect_private_lib_dirs, install_host_env_helpers,
    install_perl_self_module, write_apprun,
)
from .apt import (
    AptIndex,
    AptResolver,
    DEFAULT_DOWNLOAD_JOBS,
    SHARED_CACHE_MAX_DAYS,
    acquire_github_releases,
    acquire_recipe_debs,
    build_sources_list,
    deb_arch_from_system,
    index_local_deb,
    load_excludedeblist,
    prune_shared_cache,
    shared_cache_usage,
    clean_shared_cache,
    read_list_file,
)
from .drafter import draft_recipe
from .hostcheck import (
    DPKG_STATUS,
    HostLibraries,
    check_host_packages,
    library_keep_list,
    log_host_version_gaps,
    log_package_check,
    read_dpkg_status,
)
from .packager import _human_size, build_type2_appimage, detect_version, resolve_output_target
from .recipe import RecipeError, load_recipe_file
from .smoketest import (
    window_match,
    DEFAULT_SECONDS as SMOKE_SECONDS,
    classify_host_libs,
    left_to_host_check,
    log_smoke_result,
    run_smoke_test,
)
from .report import (
    _GLIBC_SONAME_RE,
    host_library_report,
    largest_debs,
    log_host_library_report,
    log_missing_python_modules,
    log_compiled_usr_paths,
    compiled_usr_paths,
    auto_relocation_files,
    plugin_loader_lib_files,
    env_covered_paths,
    log_outside_links,
    log_unwrapped_helpers,
    outside_links,
    unwrapped_helpers,
)

log = logging.getLogger("pydeb2ai")

# Host binaries strictly required for non-dry-run builds.
# dpkg-deb unpacks and reads .debs; desktop-file-validate checks the .desktop file appimagetool
# will also insist on.
REQUIRED_TOOLS = ("dpkg-deb", "desktop-file-validate")


def _format_duration(seconds: float) -> str:
    """Format an elapsed monotonic duration nicely (e.g. `4.12s` or `1m 12.4s (72.4s)`)."""
    s = max(0.0, seconds)
    if s < 60.0:
        return f"{s:.2f}s"
    mins, rem = divmod(s, 60.0)
    return f"{int(mins)}m {rem:04.1f}s ({s:.1f}s)"


def _detect_host_os() -> str:
    """Return the host OS pretty name from `/etc/os-release` (or `platform.platform()` fallback)."""
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        for line in os_release.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    return platform.platform()


def _detect_host_glibc() -> str:
    """Return the host glibc version string reported by `ldd --version`."""
    try:
        res = subprocess.run(["ldd", "--version"], capture_output=True, text=True, check=False)
        # Some ldd builds print the version to stderr; only the first line ('ldd (Debian GLIBC
        # 2.41-12) 2.41') is kept.
        first = (res.stdout or res.stderr).splitlines()
        return first[0] if first else "unknown"
    except OSError:
        return "unknown"


def _detect_system_arch(override: Optional[str] = None) -> str:
    """Normalize target architecture from `--arch` / `$ARCH` or host `platform.machine()`."""
    if override:
        return override
    m = platform.machine()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "aarch64"
    # i386/i486/i586/i686 all map to AppImage's i686.
    if re.match(r"^i.86$", m):
        return "i686"
    return m


def _resolve_logfile(args: argparse.Namespace, start_dir: Path, base_name: str) -> Optional[Path]:
    """Return the debug log path from `--log`/`$PYDEB2AI_LOG`, a timestamped default, or None."""
    if args.no_log:
        return None
    if args.log_file:
        lp = Path(args.log_file).expanduser()
        return lp if lp.is_absolute() else (start_dir / lp)
    return _default_logfile(start_dir, base_name)


def _log_header(title: str, rows: Sequence[Tuple[str, str]]) -> None:
    """Log the aligned `Key : value` diagnostic header shown at the top of every run."""
    log.info("==================== %s %s ====================", __app_name__, title)
    log.info("%-12s: %s v%s", "Version", __app_name__, __version__)
    log.info("%-12s: %s", "Timestamp", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    log.info("%-12s: %s", "Python", sys.version.split()[0])
    for key, value in rows:
        log.info("%-12s: %s", key, value)
    log.info("==============================================================")


def _cache_dir() -> Path:
    """Return the download cache dir (`$XDG_CACHE_HOME/pydeb2ai`, default `~/.cache`).

    An empty `XDG_CACHE_HOME` is treated as unset (per the XDG spec) instead of
    silently producing a cache dir relative to the current directory.
    """
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / __app_name__


class _WarningCollector(logging.Handler):
    """Keeps every WARNING/ERROR message of a run for the recap at its end (v1.0.47).

    A build log runs to thousands of lines; a warning from the APT phase scrolls far
    out of sight before the build ends.
    """

    def __init__(self) -> None:
        """Collect records at WARNING and above only."""
        super().__init__(level=logging.WARNING)
        self.messages: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Store the formatted message of a WARNING or ERROR record."""
        try:
            self.messages.append(record.getMessage())
        except Exception:  # a broken format string must not break the build
            self.messages.append(str(record.msg))


# One collector for the process; _setup_logging() empties it at the start of each run.
_warnings = _WarningCollector()


def _log_warning_recap(limit: int = 15, width: int = 160) -> None:
    """Repeat this run's warnings, shortened, in the closing summary."""
    msgs = list(_warnings.messages)
    if not msgs:
        log.info("  Warnings  : none")
        return
    log.info("  Warnings  : %d (shortened here; full text above and in the debug log)", len(msgs))
    for msg in msgs[:limit]:
        # Fold multi-line messages onto one line for the recap.
        line = " ".join(msg.split())
        log.info("    - %s", line if len(line) <= width else line[: width - 3] + "...")
    if len(msgs) > limit:
        log.info("    - ... and %d more", len(msgs) - limit)


def _setup_logging(logfile: Optional[Path], verbose: bool, stream=None) -> None:
    """Configure console (`INFO`/`DEBUG`) and optional file (`DEBUG`) logging handlers."""
    root_logger = logging.getLogger("pydeb2ai")
    root_logger.setLevel(logging.DEBUG)
    # Close (not just drop) handlers from a previous run in the same process, so the
    # previous debug log file is flushed and its descriptor released.
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        handler.close()

    # Console: INFO (DEBUG with -v), short format. Debug log file: everything, with time and
    # logger name.
    console = logging.StreamHandler(stream if stream is not None else sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    root_logger.addHandler(console)
    _warnings.messages.clear()
    root_logger.addHandler(_warnings)

    if logfile is not None:
        logfile.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(logfile, mode="w", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s", "%H:%M:%S"))
        root_logger.addHandler(fh)


def _check_dependencies() -> None:
    """Verify required host tools (`dpkg-deb`, `desktop-file-validate`) are on `PATH`."""
    missing = [t for t in REQUIRED_TOOLS if not shutil.which(t)]
    if missing:
        raise RuntimeError(f"Missing required host tool(s): {', '.join(missing)}")


def _repo_root() -> Path:
    """Return the pydeb2ai repository/installation root directory."""
    # src/pydeb2ai/cli.py -> the directory holding src/ and data/.
    return Path(__file__).resolve().parents[2]


def _default_logfile(start_dir: Path, recipe_arg: str) -> Path:
    """Build the default timestamped debug log path in the current working directory."""
    base = Path(recipe_arg).name
    base = re.sub(r"\.(ya?ml)$", "", base, flags=re.IGNORECASE)
    # Keep the file name shell-friendly.
    base = re.sub(r"[^a-zA-Z0-9._-]", "_", base)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return start_dir / f"{__app_name__}-{base}-{stamp}.log"


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for `pydeb2ai`."""
    p = argparse.ArgumentParser(
        prog=__app_name__,
        description="Convert Debian packages and YAML recipes into portable Type 2 AppImages.",
    )
    p.add_argument("recipe", nargs="*",
                   help="YAML recipe file(s) or directories of recipes; several are built one "
                        "after the other with a summary table at the end (v1.0.65)")
    p.add_argument(
        "--bundle-libc",
        action="store_true",
        # Environment variables BUNDLE_LIBC, ARCH and PYDEB2AI_LOG give defaults, as
        # pkg2appimage's did.
        default=os.environ.get("BUNDLE_LIBC", "").lower() in ("true", "yes", "1"),
        help="Bundle glibc and ld-linux with a loader-aware AppRun",
    )
    p.add_argument("--arch", default=os.environ.get("ARCH") or None, help="Target architecture override (e.g. x86_64, aarch64)")
    p.add_argument("-o", "--output", dest="output", default=None, help="Override output AppImage file path or directory (e.g. ./mypath/MyApp.AppImage)")
    p.add_argument(
        "--runtime",
        choices=("appimagetool", "uruntime"),
        default=None,
        help="Packaging runtime backend: appimagetool (SquashFS, default) or uruntime (DwarFS)",
    )
    p.add_argument(
        "--dwarfs",
        action="store_true",
        help="Shorthand for --runtime uruntime (pack AppImage with DwarFS via uruntime)",
    )
    p.add_argument("--log", dest="log_file", default=os.environ.get("PYDEB2AI_LOG") or None, help="Write debug log to FILE")
    p.add_argument("--no-log", action="store_true", help="Disable writing a debug log file")
    p.add_argument("--dry-run", action="store_true", help="Validate recipe and resolve dependencies without downloading/packaging")
    p.add_argument("--no-host-check", action="store_true",
                   help="Do not compare bundled packages and libraries with the host's (same as host_check: false)")
    p.add_argument("--no-smoke-test", action="store_true",
                   help="Do not start the finished app under Xvfb to check it (same as smoke_test: false)")
    p.add_argument("--smoke-test-seconds", type=int, default=SMOKE_SECONDS, metavar="N",
                   help=f"How long the smoke test lets the app run (default {SMOKE_SECONDS})")
    p.add_argument("-j", "--jobs", type=int, default=DEFAULT_DOWNLOAD_JOBS, metavar="N",
                   help=f"Download up to N .debs and APT indexes at the same time "
                        f"(default {DEFAULT_DOWNLOAD_JOBS}; 1 downloads one by one)")
    p.add_argument("--deb-cache", metavar="DIR", default=os.environ.get("PYDEB2AI_DEB_CACHE") or None,
                   help="Directory of .debs shared by every recipe's build (default ~/.cache/pydeb2ai/debs)")
    p.add_argument("--no-deb-cache", action="store_true",
                   help="Keep downloaded .debs only in the app's own directory, as before v1.0.64")
    p.add_argument("--clean-deb-cache", action="store_true",
                   help="Delete the .debs in the shared .deb cache (--deb-cache or the default), "
                        "after asking; builds nothing")
    p.add_argument("-y", "--yes", action="store_true",
                   help="Do not ask before --clean-deb-cache deletes")
    p.add_argument("--outdated", nargs="+", metavar="PATH", default=None,
                   help="List bundled packages that have newer versions in the sources recorded in "
                        "these AppImages, AppDirs, manifest files or directories of AppImages")
    p.add_argument("--lint", nargs="+", metavar="RECIPE", default=None,
                   help="Check recipes (files or directories) for wrong, unneeded or outdated lines; "
                        "builds nothing")
    p.add_argument("--no-verify-release", action="store_true",
                   help="Do not check the APT sources' signed InRelease files (same as "
                        "PYDEB2AI_NO_VERIFY_RELEASE=1)")
    p.add_argument("--allow-unknown-keys", action="store_true", help="Disable strict YAML key validation")
    p.add_argument("--draft", metavar="PKG", default=None, help="Draft a starter YAML recipe for Debian package PKG by querying APT indexes")
    p.add_argument("--dist", default=None, help="Target Debian/Ubuntu suite for --draft (e.g. trixie, forky, stonking; defaults to host suite)")
    p.add_argument("--host", default=None, help="Host Debian/Ubuntu suite for --draft cross-release detection (defaults to /etc/os-release)")
    p.add_argument("--source", action="append", default=None, help="Additional APT 'deb ...' source line for --draft (repeatable)")
    p.add_argument("--no-inspect", action="store_true", help="Skip downloading/inspecting the root .deb during --draft (metadata-only)")
    p.add_argument("-v", "--verbose", action="store_true", help="Print DEBUG logs to console as well as log file")
    p.add_argument("-V", "--version", action="store_true", help="Show version and exit")
    return p


def _smoke_test_skip_reason(args: argparse.Namespace, recipe_wants: bool, system_arch: str) -> str:
    """Return why the post-build smoke test cannot or should not run ("" = run it)."""
    if getattr(args, "no_smoke_test", False):
        return "--no-smoke-test"
    if not recipe_wants:
        return "smoke_test: false in the recipe"
    if getattr(args, "smoke_test_seconds", SMOKE_SECONDS) <= 0:
        return "--smoke-test-seconds 0"
    if system_arch != _detect_system_arch():
        return f"the AppImage is for {system_arch}, this machine is {_detect_system_arch()}"
    return ""


# What the last run_build() produced, for the summary of several builds (v1.0.65).
_build_info: Dict[str, object] = {}


def run_build(args: argparse.Namespace) -> int:
    """Execute the full recipe-to-AppImage build pipeline and return an exit code."""
    _build_info.clear()
    start_dir = Path.cwd().resolve()
    recipe_path = Path(args.recipe)
    if not recipe_path.is_file():
        print(f"ERROR: Recipe file not found: {args.recipe}", file=sys.stderr)
        return 1

    # Resolve debug log destination before validating so YAML errors are logged too.
    logfile = _resolve_logfile(args, start_dir, args.recipe)
    _setup_logging(logfile, verbose=args.verbose)

    repo_root = _repo_root()
    data_dir = repo_root / "data"
    cache_dir = _cache_dir()
    # .debs shared by every recipe's build (v1.0.64); --no-deb-cache keeps each app's own.
    deb_cache = None if args.no_deb_cache else Path(args.deb_cache or cache_dir / "debs").expanduser()
    system_arch = _detect_system_arch(args.arch)
    try:
        deb_arch = deb_arch_from_system(system_arch)
    except ValueError as exc:
        log.error("%s (supported: x86_64, aarch64, i686, armv7l)", exc)
        return 1

    try:
        recipe = load_recipe_file(recipe_path, allow_unknown_keys=args.allow_unknown_keys)
    except RecipeError as exc:
        log.error("Recipe validation failed: %s", exc)
        return 1

    # Either the recipe or --bundle-libc turns glibc bundling on; nothing turns a recipe's on
    # off.
    bundle_libc = bool(args.bundle_libc or recipe.bundle_libc)
    # CLI flags (--dwarfs / --runtime) override the recipe's `runtime:` key.
    effective_runtime = "uruntime" if args.dwarfs else (args.runtime or recipe.runtime or "appimagetool")

    # Emit reproducible environment diagnostics at the top of every build log.
    host_glibc = _detect_host_glibc()
    header = [
        ("Working dir", str(start_dir)),
        ("Install dir", str(repo_root)),
        ("Host OS", _detect_host_os()),
        ("Kernel", " ".join(platform.uname()[:3])),
        ("Host glibc", host_glibc),
        (
            "Options",
            f"APP={recipe.app} BUNDLE_LIBC={bundle_libc} BINPATCH={recipe.binpatch} "
            f"CHDIR_USR={recipe.effective_chdir_usr} PRUNE_DOCS={recipe.prune_docs} "
            f"UNION={recipe.union} RUNTIME={effective_runtime} ARCH={system_arch}({deb_arch}) "
            f"DRY_RUN={args.dry_run}",
        ),
    ]
    if logfile:
        header.append(("Log file", str(logfile)))
    _log_header("debug header", header)
    if recipe.binpatch and bundle_libc:
        # binpatch rewrites every `/usr` string, including inside the bundled glibc.
        log.warning(
            "binpatch: true together with bundle_libc: true can corrupt the bundled glibc; "
            "prefer targeted `sed -i 's|/usr|././|g'` on the app binaries instead."
        )
    log.debug("Recipe (%s):\n%s", recipe.source_path, recipe.raw_text.rstrip())

    # Use monotonic clock for accurate elapsed timing immune to NTP jumps.
    build_start = time.monotonic()

    try:
        if not args.dry_run:
            _check_dependencies()

        # Layout under the start directory: <app>/ holds cached .debs and the AppDir, out/ the
        # finished AppImages.
        work_dir = start_dir / recipe.app
        appdir = work_dir / f"{recipe.app}.AppDir"
        out_dir = start_dir / "out"
        if not args.dry_run:
            work_dir.mkdir(parents=True, exist_ok=True)
            # Always rebuild AppDir from scratch while retaining cached .debs in work_dir.
            if appdir.exists():
                shutil.rmtree(appdir)

        active_debs: List[str] = []
        sources: List[str] = []
        resolver: Optional[AptResolver] = None
        apt_index: Optional[AptIndex] = None
        excluded_debs: set = set()
        extra_local_debs: List[Path] = []
        # Packages the host check bundled because the host has them too old (v1.0.48).
        host_check = recipe.host_check and not args.no_host_check
        host_kept_debs: Dict[str, Path] = {}

        # --- Phase 1: Acquisition & APT dependency resolution ---
        t_apt_start = time.monotonic()
        if recipe.ingredients.ghreleases:
            active_debs.extend(
                acquire_github_releases(recipe.ingredients.ghreleases, work_dir, dry_run=args.dry_run)
            )

        if recipe.ingredients.script and not args.dry_run:
            run_recipe_script(recipe.ingredients.script, cwd=work_dir, label="ingredients.script")

        if recipe.ingredients.debs:
            deb_paths = acquire_recipe_debs(
                recipe.ingredients.debs, work_dir, start_dir, dry_run=args.dry_run
            )
            for dp in deb_paths:
                active_debs.append(dp.name)
                if dp.is_file():
                    extra_local_debs.append(dp)

        if recipe.ingredients.dist:
            excluded = load_excludedeblist(
                data_dir / "excludedeblist",
                bundle_libc=bundle_libc,
                include_debs=recipe.all_include_debs,
            )
            # The data/excludedeblist part alone: only these may be bundled back by the host
            # check. The recipe's exclude: and pretend: are the recipe author's decision and
            # stay excluded.
            list_excluded = set(excluded)
            excluded.update(recipe.ingredients.exclude)
            # excluded_debs (without pretend:) is used later by the host-library report to tell
            # 'left to the host on purpose' from 'missing'.
            excluded_debs = set(excluded)
            # `pretend:` tells the resolver to assume these packages are supplied by host.
            for pretend_item in recipe.ingredients.pretend:
                parts = pretend_item.split()
                if parts:
                    excluded.add(parts[0])

            apt_index = AptIndex()
            # Index the recipe's local .debs and every .deb already cached in work_dir, so a
            # rebuild resolves to the same files without downloading; remote sources add their
            # own entries next.
            candidate_debs: List[Path] = list(extra_local_debs)
            if work_dir.is_dir():
                candidate_debs.extend(sorted(work_dir.glob("*.deb")))
            seen_names = set()
            local_count = 0
            for deb_file in candidate_debs:
                if deb_file.name in seen_names or not deb_file.is_file():
                    continue
                seen_names.add(deb_file.name)
                entry = index_local_deb(deb_file)
                if entry:
                    apt_index.add_entry(entry)
                    local_count += 1
            log.info("Indexed %d local .deb package(s)", local_count)

            sources = build_sources_list(recipe)
            apt_index.update_from_sources(sources, deb_arch=deb_arch, jobs=args.jobs)

            # What to install: packages:, else the single legacy package:, else the lowerapp
            # name.
            if recipe.ingredients.packages:
                install_pkgs = list(recipe.ingredients.packages)
            elif recipe.ingredients.package:
                install_pkgs = [recipe.ingredients.package]
            else:
                install_pkgs = [recipe.lowerapp]

            resolver = AptResolver(
                index=apt_index,
                work_dir=work_dir,
                excluded=excluded,
                dry_run=args.dry_run,
                shared_cache=deb_cache,
            )
            # GitHub release and ingredients.debs files are part of the build even though no
            # dependency names them.
            for d in active_debs:
                resolver.mark_active_deb(d)

            for pkg in install_pkgs:
                resolver.resolve_and_download(pkg)

            if host_check:
                host_pkgs = read_dpkg_status(DPKG_STATUS, deb_arch)
                if host_pkgs is None:
                    log.info("Host check: no dpkg database at %s, so package versions are not "
                             "compared with the host", DPKG_STATUS)
                else:
                    pkg_check = check_host_packages(
                        resolver, host_pkgs, list_excluded, bundle_libc,
                        include_debs=recipe.all_include_debs,
                    )
                    log_package_check(pkg_check)
                    # Packages bundled back are no longer 'left to the host'; remember their
                    # .debs so the prune phase keeps their libraries.
                    excluded_debs -= set(pkg_check.kept)
                    for pkg in pkg_check.kept:
                        entry = resolver.entries.get(pkg)
                        if entry is not None:
                            host_kept_debs[pkg] = work_dir / Path(entry.filename).name

            # Every package is resolved (host check included): fetch the queued .debs, several
            # at a time (v1.0.56).
            resolver.download_pending(jobs=args.jobs)
            active_debs = resolver.active_debs
            unresolved_count: Optional[int] = len(resolver.unresolved)
            if resolver.verified:
                log.info("SHA256 of %d downloaded or cached .deb(s) matches the APT index", resolver.verified)
            if resolver.from_shared:
                log.info("Shared .deb cache: %d .deb(s) taken from %s instead of downloaded",
                         resolver.from_shared, deb_cache)
            if deb_cache is not None and not args.dry_run:
                pruned, pruned_bytes = prune_shared_cache(deb_cache)
                if pruned:
                    log.info("Shared .deb cache: removed %d .deb(s) unused for %d days (%s)",
                             pruned, SHARED_CACHE_MAX_DAYS, _human_size(pruned_bytes))
        else:
            # No dist: (local .debs only), so nothing was resolved.
            unresolved_count = None
        apt_sec = time.monotonic() - t_apt_start

        if args.dry_run:
            unresolved_note = f", {unresolved_count} unresolved" if unresolved_count is not None else ""
            log.info(
                "Dry-run complete: %d active .deb(s)%s (APT %s).",
                len(active_debs),
                unresolved_note,
                _format_duration(apt_sec),
            )
            return 0

        # --- Phase 2: Extraction into fresh AppDir ---
        t_extract_start = time.monotonic()
        if recipe.ingredients.post_script:
            run_recipe_script(recipe.ingredients.post_script, cwd=work_dir, label="ingredients.post_script")

        # AppRun and the shims expect these two directories to exist.
        (appdir / "usr/bin").mkdir(parents=True, exist_ok=True)
        (appdir / "usr/lib").mkdir(parents=True, exist_ok=True)

        if active_debs:
            # Extract strictly the deduplicated active set resolved for this build.
            log.info("Extracting %d active .deb package(s) into %s...", len(active_debs), appdir.name)
            extracted_debs = []
            for deb_name in dict.fromkeys(active_debs):
                deb_path = work_dir / deb_name
                if deb_path.is_file():
                    extract_deb(deb_path, appdir)
                    extracted_debs.append(deb_path)
        else:
            # No APT step (no dist:): extract whatever the recipe put in work_dir, as
            # pkg2appimage did.
            all_debs = sorted(work_dir.glob("*.deb"))
            log.info("Extracting %d local .deb package(s) into %s...", len(all_debs), appdir.name)
            for deb_path in all_debs:
                extract_deb(deb_path, appdir)
            extracted_debs = all_debs
        # The links the packages' `update-alternatives` calls make (gnuplot -> gnuplot-qt, v1.1.2).
        apply_debian_alternatives(appdir, extracted_debs)
        extract_sec = time.monotonic() - t_extract_start

        # --- Phase 3: AppDir assembly, recipe script, shims & library pruning ---
        t_prepare_start = time.monotonic()
        copy_hicolor_icons(appdir, recipe.lowerapp)
        get_initial_icon(appdir, recipe.lowerapp)
        # Flatten private lib dirs BEFORE generating AppRun so its library path only
        # lists directories that still exist (e.g. pulseaudio/ is merged into its parent).
        flatten_aux_lib_dirs(appdir)
        # Under bundle_libc a bundled GStreamer must use only its own plugins and scanner;
        # values a recipe sets in `env:` always win over these defaults.
        apprun_env = dict(recipe.env)
        # A bundled WebKitGTK only finds its helper processes through the relocated
        # (cwd-relative) path, so AppRun must `cd "$HERE/usr"`. Its bubblewrap sandbox
        # cannot see the AppImage mount and fails, so it is switched off by default.
        webkit_helpers = relocate_webkitgtk(appdir)
        chdir_usr = recipe.effective_chdir_usr
        if webkit_helpers:
            chdir_usr = True
            if "WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS" not in apprun_env:
                apprun_env["WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS"] = "1"
                log.info("WebKitGTK: AppRun disables the web process sandbox (bwrap cannot "
                         "reach the AppImage mount); set it in env: to override")
        # Bundled GTK >= 4.20: fall back to the older symbolic-icon loader (see
        # gtk4_env_defaults); a recipe's own GDK_DISABLE wins.
        gtk_defaults = {k: v for k, v in gtk4_env_defaults(appdir).items() if k not in apprun_env}
        if gtk_defaults:
            log.info("Bundled GTK >= 4.20 detected: AppRun sets GDK_DISABLE=icon-nodes "
                     "(blank symbolic icons with some icon themes)")
            apprun_env = {**gtk_defaults, **apprun_env}
        # Bundled MLT / frei0r / LADSPA plugins (Kdenlive): point them at the AppDir.
        media_defaults = {k: v for k, v in media_env_defaults(appdir).items() if k not in apprun_env}
        if media_defaults:
            log.info("Bundled media plugins detected: AppRun sets %s", ", ".join(sorted(media_defaults)))
            apprun_env = {**media_defaults, **apprun_env}
        # Bundled Qt6 plugins/QML first (the host's stay a fallback through qt.conf) and
        # the plugin/data dirs of GEGL, babl, Tcl/Tk, libdecor, ... (v1.0.59, from sharun).
        for label, defaults in (
            ("Bundled Qt6 detected", qt6_env_defaults(appdir)),
            ("Bundled plugin/data dirs detected", path_env_defaults(appdir)),
        ):
            defaults = {k: v for k, v in defaults.items() if k not in apprun_env}
            if defaults:
                log.info("%s: AppRun sets %s", label, ", ".join(sorted(defaults)))
                apprun_env = {**defaults, **apprun_env}
        if bundle_libc:
            gst_defaults = {
                k: v for k, v in gstreamer_env_defaults(appdir, recipe.lowerapp).items() if k not in apprun_env
            }
            if gst_defaults:
                log.info("Bundled GStreamer detected: AppRun sets %s", ", ".join(sorted(gst_defaults)))
                apprun_env = {**gst_defaults, **apprun_env}
        if bundle_libc and not any(p.is_file() for p in appdir.glob("**/ld-linux*.so.[0-9]")):
            # v1.1.15 (GearHead): a statically linked program needs no libc, so none was
            # bundled, and the loader-based AppRun stopped with "Bundled ld-linux not found".
            log.info("bundle_libc: no ld-linux was bundled (the programs are static or need no "
                     "libc), so AppRun starts them directly")
            bundle_libc = False
        write_apprun(
            appdir=appdir,
            bundle_libc=bundle_libc,
            union=recipe.union,
            arch=system_arch,
            env=apprun_env,
            cache_dir=cache_dir,
            binpatch=recipe.binpatch,
            chdir_usr=chdir_usr,
            restore_host_env=recipe.restore_host_env,
        )
        # The .desktop files of the recipe's first package win over its dependencies'
        # (v1.1.10: Extension Manager's bundle started GNOME Settings).
        own_desktops = main_package_desktop_names(
            extracted_debs, recipe.ingredients.packages[0] if recipe.ingredients.packages else "")
        copy_desktop_files(appdir, recipe.lowerapp, own_desktops)
        configure_qt_conf(appdir)

        # Declarative replacements for the most common first lines of `script:`.
        if recipe.prune_docs:
            prune_doc_dirs(appdir)
        drop_python_sitecustomize_links(appdir)
        # Before binpatch_files: a shell launcher's /usr/bin/java is then a bundled path.
        link_bundled_java(appdir)
        if recipe.binpatch_files:
            apply_binpatch_files(appdir, recipe.binpatch_files)

        # Run user `script:` BEFORE desktop validation and shims so recipes can copy/fix
        # `.desktop` files or install custom arg-filtering wrappers before auto-shims run.
        if recipe.script:
            run_recipe_script(recipe.script, cwd=appdir, label="script")

        # Absolute links to files the AppDir has (wesnoth-data's fonts) point inside it (v1.1.3).
        relativize_bundled_links(appdir)
        # usr/bin links to qtchooser, which reads /usr config files (v1.1.22).
        bypass_qtchooser(appdir)
        # Shell launchers anywhere under usr/ that name bundled /usr paths (Nexuiz, WordNet, v1.1.23).
        if not recipe.binpatch and recipe.auto_binpatch_files:
            relocate_bundled_shell_scripts(appdir)
        # `dpkg-architecture -q...` in launchers: the AppImage's fixed architecture (Geotranz, v1.1.25).
        fix_dpkg_architecture_calls(appdir)
        # Links to license texts of base-files, which is never bundled (PyChess, v1.1.15).
        fill_common_license_links(appdir)
        # Language runtimes with /usr paths of their own (v1.1.12): Debian's matplotlib
        # data dir (Pitivi, Graphs), R's home and /etc/R files (RKWard), and gjs
        # launchers' imports.package.init prefix (GNOME Maps, v1.1.13).
        relocate_matplotlib_data(appdir)
        # Quoted /usr data paths in every bundled Python module (Gaupol, pyfiglet, v1.1.15).
        relocate_python_usr_literals(appdir)
        env_python_shebangs(appdir)
        relocate_perl_usr_literals(appdir)
        # ctypes.util.find_library finds the bundled C libraries (Cine, Iotas, v1.1.15).
        patch_ctypes_find_library(appdir)
        relocate_r_home(appdir)
        relocate_gjs_package_init(appdir)
        # Java: java-wrappers' /usr paths (BaseX, v1.1.14).
        relocate_java_wrappers(appdir)
        # Debian jars' absolute Class-Path (JabRef) and executable-jar links (TerrainTool, v1.1.15).
        relativize_jar_class_paths(appdir)
        install_jar_launchers(appdir)
        # AppRun already cd's into usr/: relocate, too, the bundled files that name a
        # bundled /usr dir this host lacks (Stellarium's libindiclient, v1.1.3).
        if not recipe.binpatch and recipe.auto_binpatch_files and (chdir_usr or bundle_libc):
            auto_files = auto_relocation_files(
                appdir, compiled_usr_paths(appdir, env_covered_paths(apprun_env)))
            # Plugin loaders found from the bare libdir (libpeas, v1.1.12).
            for lib_file, lib_dirs in plugin_loader_lib_files(appdir).items():
                auto_files.setdefault(lib_file, lib_dirs)
            if auto_files and not chdir_usr and not recipe.chdir_usr_set:
                # v1.1.19 (Image Analyzer): a bundled dependency library that names a
                # bundled dir by its host path (libmirage's plugin dir) needs the same
                # relocation as the app's own files, so AppRun now cd's into usr/ too.
                log.info("binpatch_files (automatic): AppRun now changes into usr/ for the "
                         "relocated files below (chdir_usr: false turns this off)")
                chdir_usr = True
                write_apprun(
                    appdir=appdir, bundle_libc=bundle_libc, union=recipe.union, arch=system_arch,
                    env=apprun_env, cache_dir=cache_dir, binpatch=recipe.binpatch,
                    chdir_usr=chdir_usr, restore_host_env=recipe.restore_host_env,
                )
            if auto_files and chdir_usr:
                log.info("binpatch_files (automatic): %s name bundled dirs this host lacks (%s); "
                         "auto_binpatch_files: false turns this off",
                         ", ".join(Path(f).name for f in auto_files),
                         ", ".join(sorted({"/" + k for ks in auto_files.values() for k in ks})))
                apply_binpatch_files(appdir, list(auto_files))

        # OGRE's plugins.cfg names its plugin dir by its /usr path (Funguloids, v1.1.23).
        relocate_ogre_plugin_folders(appdir)
        if chdir_usr:
            relocate_ogre_resource_files(appdir)

        # From here on the AppDir layout is final: build caches, then install the ld-linux shims
        # for every program that would otherwise start on the host's glibc.
        # A command-line program without a .desktop file gets a terminal launcher (v1.1.2).
        write_fallback_desktop(appdir, recipe.app, recipe.lowerapp)
        desktop = normalize_and_validate_desktop(appdir, recipe.lowerapp, own_desktops)
        # Window and icon matching (v1.0.63): the recipe's StartupWMClass, which the smoke
        # test suggests when the app's windows do not match the .desktop file.
        if recipe.startup_wm_class:
            set_startup_wm_class(desktop, recipe.startup_wm_class)
        # A program that needs root (GParted, GSmartControl) starts through pkexec (v1.1.3).
        if recipe.root_launcher:
            install_root_launcher(appdir, desktop, recipe.root_launcher)

        compile_schemas_and_mime(appdir)
        generate_pixbuf_cache(appdir, bundle_libc=bundle_libc)
        # Re-scan private lib dirs after `script:` (it may have moved libraries) and
        # give every loader shim the same search path as AppRun.
        shim_lib_dirs = detect_private_lib_dirs(appdir)
        install_glycin_bwrap_shim(appdir, bundle_libc=bundle_libc, extra_lib_dirs=shim_lib_dirs)
        install_python3_libc_shim(appdir, bundle_libc=bundle_libc, extra_lib_dirs=shim_lib_dirs)
        install_qtwebengine_libc_shim(appdir, bundle_libc=bundle_libc, extra_lib_dirs=shim_lib_dirs)
        install_gst_plugin_scanner_shim(appdir, bundle_libc=bundle_libc, extra_lib_dirs=shim_lib_dirs)
        install_wrap_bins_shims(
            appdir=appdir,
            # WebKit helpers are spawned by the library itself, bypassing AppRun.
            wrap_bins=list(recipe.wrap_bins) + (webkit_helpers if bundle_libc else []),
            bundle_libc=bundle_libc,
            extra_lib_dirs=shim_lib_dirs,
        )
        # Every other program the app may run by name from PATH (melt, ffprobe, ...).
        if recipe.auto_wrap_bins:
            auto_wrap_path_bins(appdir, bundle_libc=bundle_libc, extra_lib_dirs=shim_lib_dirs)
            # ... and every program outside them that a bundled file names (kioworker, ...).
            auto_wrap_named_helpers(appdir, bundle_libc=bundle_libc, extra_lib_dirs=shim_lib_dirs)
            # ... and the bundled D-Bus services AppRun may start (v1.1.19, GNOME Notes' EDS).
            svc_progs = sorted({cmd.split()[0] for _, cmd in bundled_dbus_services(appdir)})
            if svc_progs and bundle_libc:
                install_wrap_bins_shims(appdir, svc_progs, bundle_libc=bundle_libc,
                                        extra_lib_dirs=shim_lib_dirs, quiet=True)
        # A bundled perl re-run by its scripts as $^X (v1.1.20, Auto Multiple Choice).
        if bundle_libc:
            install_perl_self_module(appdir)
        # A copy of ld-linux in usr/bin, preferred by AppRun and every shim, so apps see
        # usr/bin as their own executable's directory (/proc/self/exe).
        if install_loader_in_bin(appdir, bundle_libc=bundle_libc, enabled=recipe.loader_in_bin):
            link_top_share_for_lib_programs(appdir)
        # GNUstep apps find their bundle from their executable's folder (Gomoku, v1.1.25).
        install_gnustep_app_loaders(appdir, bundle_libc=bundle_libc)
        # Relocated `././share` paths opened from the program's dir (Hedgewars, v1.1.16).
        if bundle_libc and recipe.loader_in_bin and chdir_usr:
            link_bin_share(appdir)
        # Relocated paths a game opens after changing into usr/games (FreedroidRPG, v1.1.18).
        if chdir_usr:
            link_games_share(appdir, list(recipe.binpatch_files))
        # $APPDIR/usr/share/<game> for Debian's usr/share/games data (X-Moto, v1.1.21).
        link_appdir_aware_game_data(appdir)
        # Helpers started from the program's dir (Hedgewars' hwengine, v1.1.16).
        if bundle_libc and recipe.loader_in_bin:
            link_sibling_programs(appdir)
        # Perl's `use diagnostics` (Shutter) and aspell's postinst word lists (Lios, v1.1.16).
        patch_perl_diagnostics(appdir)
        relocate_tcl_pkgindex(appdir)
        # /usr and own /etc paths in bundled Tcl scripts (Magic, pfm, v1.1.25).
        relocate_tcl_script_paths(appdir)
        if system_arch == _detect_system_arch():
            build_aspell_hashes(appdir, shim_lib_dirs)
        # KIO starts kioexec from the app's own directory before the host path (v1.0.60).
        link_kf_kioexec(appdir)
        # A bundled libcrypto finds the host's CA store through usr/lib/ssl (v1.1.1).
        link_openssl_dir(appdir)
        # The bundled JRE's java in usr/bin, as update-alternatives makes it (Jaxe, v1.1.14).
        link_java_runtime(appdir)
        # Debian's JNA finds its native part only in /usr/lib/jni (Xperia Flashtool, v1.1.25).
        add_jna_dispatch_to_jars(appdir)
        # OpenMW's /etc/openmw config as its local config (OpenMW-CS, v1.1.14).
        relocate_openmw_config(appdir)
        # Host programs the app opens (browser, file manager) get the host's environment
        # back instead of AppRun's (v1.0.52, idea from Anylinux-AppImages' anylinux.so).
        if recipe.restore_host_env and apprun_is_generated(appdir):
            install_host_env_helpers(appdir)

        # Detect version before pruning/patching so .deb filename matching stays exact.
        version = detect_version(work_dir, recipe.lowerapp, active_debs)

        if recipe.binpatch:
            apply_binpatch(appdir)
        if recipe.union:
            build_union_preload(appdir)

        host_keep: Dict[str, str] = {}
        host_libs = HostLibraries()
        # glibc follows bundle_libc, never the host check: with it, the excludelist [glibc]
        # section is kept by delete_blacklisted; without it, every glibc soname is the host's.
        glibc_lib = LIBC_LIBS.__contains__ if bundle_libc else _GLIBC_SONAME_RE.match
        if host_check:
            host_keep, needless_libs = library_keep_list(
                appdir,
                read_list_file(data_dir / "excludelist"),
                recipe.all_include_libs,
                host_kept_debs,
                host_libs,
                lambda lib: bool(glibc_lib(lib)),
            )
            if needless_libs:
                log.info("Host check: this host's copies serve every bundled use of include_libs: %s "
                         "(the entries may be unneeded here, not on older hosts)", ", ".join(needless_libs))
        delete_blacklisted(
            appdir=appdir,
            excludelist_path=data_dir / "excludelist",
            bundle_libc=bundle_libc,
            include_libs=recipe.all_include_libs,
            host_keep=host_keep,
        )
        if host_check:
            log_host_version_gaps(appdir, host_libs, lambda lib: bool(_GLIBC_SONAME_RE.match(lib)))

        fix_desktop_icon_entry(appdir, desktop, recipe.app)
        strip_desktop_icon_extensions(appdir)
        ensure_diricon(appdir, desktop)
        for level, message in desktop_icon_report(appdir, desktop):
            (log.warning if level == "warning" else log.info)("Desktop icon: %s", message)

        # `post_script:` runs immediately before packaging, after excludelist pruning.
        if recipe.post_script:
            run_recipe_script(recipe.post_script, cwd=appdir, label="post_script")

        # What this AppImage is made of, for `--outdated` (v1.0.64).
        pins = {}
        for raw in (recipe.ingredients.packages or ([recipe.ingredients.package] if recipe.ingredients.package else [])):
            if "=" in raw:
                name, ver = raw.split("=", 1)
                pins[name.split(":", 1)[0].strip()] = ver.strip()
        write_manifest(appdir, build_manifest(
            tool_version=__version__, app=recipe.app, recipe_path=recipe.source_path,
            recipe_text=recipe.raw_text, arch=system_arch, deb_arch=deb_arch,
            dist=recipe.ingredients.dist, sources=sources,
            entries=resolver.entries if resolver is not None else {},
            active_debs=active_debs if active_debs else [p.name for p in sorted(work_dir.glob("*.deb"))],
            pins=pins, bundle_libc=bundle_libc, app_version=version, host_os=_detect_host_os(),
        ))

        normalize_permissions(appdir)

        # Reports only: what the host must supply, and where the size comes from.
        # Libraries that excludelist pruning removed on purpose (not those the recipe or the
        # host check kept).
        excluded_libs = (
            set(read_list_file(data_dir / "excludelist")) - set(recipe.all_include_libs) - set(host_keep)
        )
        package_names = set(apt_index.by_name) if apt_index is not None else None
        log_host_library_report(host_library_report(appdir, excluded_libs, package_names, excluded_debs))
        if bundle_libc:
            log_unwrapped_helpers(appdir, unwrapped_helpers(appdir), named_wrapped=recipe.auto_wrap_bins)
        log_missing_python_modules(appdir, package_names)
        log_outside_links(outside_links(appdir))
        log_compiled_usr_paths(compiled_usr_paths(appdir, env_covered_paths(apprun_env)))
        deb_paths = [work_dir / d for d in dict.fromkeys(active_debs)] if active_debs else sorted(work_dir.glob("*.deb"))
        biggest = largest_debs(deb_paths)
        if biggest:
            log.info("Largest bundled packages (.deb size): %s",
                     ", ".join(f"{name} {_human_size(size)}" for name, size in biggest))
        prepare_sec = time.monotonic() - t_prepare_start

        # --- Phase 4: SquashFS (appimagetool) or DwarFS (uruntime) packaging ---
        t_pack_start = time.monotonic()
        # -o/--output beats the recipe's output:, which beats ./out/<default name>.
        effective_output = args.output or recipe.output or None
        resolved_out_dir, resolved_out_file = resolve_output_target(
            effective_output, default_out_dir=out_dir, start_dir=start_dir
        )
        outputs = build_type2_appimage(
            appdir=appdir,
            work_dir=work_dir,
            out_dir=resolved_out_dir,
            version=version,
            system_arch=system_arch,
            cache_dir=cache_dir,
            updateinformation=recipe.updateinformation,
            output_file=resolved_out_file,
            bundle_libc=bundle_libc,
            host_glibc=host_glibc,
            runtime=effective_runtime,
        )
        package_sec = time.monotonic() - t_pack_start

        # --- Phase 5: smoke test (v1.0.55, idea from Anylinux-AppImages' --test) ---
        # Runs after packaging, so nothing the app writes while it runs can end up in the
        # AppImage. It only logs: the AppImage is finished either way.
        t_test_start = time.monotonic()
        test_label = "skipped"
        skip_reason = _smoke_test_skip_reason(args, recipe.smoke_test, system_arch)
        if skip_reason:
            log.info("Smoke test skipped: %s", skip_reason)
        else:
            appimages = [p for p in (outputs or []) if not p.name.endswith(".zsync")]

            def _classify(paths, prefix):
                """Split host libraries the app loaded into unexpected and expected ones."""
                return classify_host_libs(paths, prefix, excluded_libs, set(excluded_debs),
                                          package_names, bundle_libc)

            smoke = run_smoke_test(
                appdir, work_dir, seconds=args.smoke_test_seconds,
                appimage=appimages[0] if appimages else None, classify=_classify,
                left_to_host=left_to_host_check(appdir, excluded_libs, set(excluded_debs), package_names),
            )
            log_smoke_result(smoke)
            _build_info["smoke"] = smoke
            if not smoke.skipped:
                test_label = _format_duration(time.monotonic() - t_test_start)
        total_sec = time.monotonic() - build_start
        _build_info["outputs"] = [p for p in (outputs or []) if not p.name.endswith(".zsync")]
        _build_info["warnings"] = len(_warnings.messages)
        _build_info["logfile"] = logfile

        log.info("============================================================")
        log.info("%s (v%s) finished successfully (exit code: 0)", __app_name__, __version__)
        log.info(
            "  Timing    : total %s (APT %s | extract %s | prepare %s | package [%s] %s | smoke test %s)",
            _format_duration(total_sec),
            _format_duration(apt_sec),
            _format_duration(extract_sec),
            _format_duration(prepare_sec),
            effective_runtime,
            _format_duration(package_sec),
            test_label,
        )
        _log_warning_recap()
        if logfile:
            log.info("  Debug log : %s", logfile)
        log.info("============================================================")
        return 0

    except Exception as exc:
        elapsed = time.monotonic() - build_start
        _build_info["error"] = str(exc)
        _build_info["logfile"] = logfile
        log.error("%s (v%s) FAILED after %s: %s", __app_name__, __version__, _format_duration(elapsed), exc)
        log.debug("Traceback:", exc_info=True)
        # The error itself was just logged; recap only what came before it.
        _warnings.messages = _warnings.messages[:-1]
        if _warnings.messages:
            _log_warning_recap()
        if logfile:
            log.info("  Debug log : %s", logfile)
        return 1


def run_outdated(args: argparse.Namespace) -> int:
    """`--outdated PATH...`: compare bundled package versions with the current sources."""
    start_dir = Path.cwd().resolve()
    logfile = _resolve_logfile(args, start_dir, "outdated")
    _setup_logging(logfile=logfile, verbose=args.verbose)
    t0 = time.monotonic()
    reports = check_outdated(args.outdated, jobs=args.jobs)
    stale = log_outdated(reports)
    failed = sum(1 for r in reports if r.error and not r.checked)
    log.info("============================================================")
    log.info("--outdated: %d checked, %d to rebuild, %d could not be checked (%s)",
             len(reports) - failed, stale, failed, _format_duration(time.monotonic() - t0))
    if logfile:
        log.info("  Debug log : %s", logfile)
    return 1 if failed and failed == len(reports) else 0


def run_draft(args: argparse.Namespace) -> int:
    """Query Debian/Ubuntu APT indexes and write or print a starter YAML recipe."""
    start_dir = Path.cwd().resolve()
    logfile = _resolve_logfile(args, start_dir, f"draft-{args.draft}")

    # Send progress logs to stderr during --draft so stdout stays clean YAML for piping.
    _setup_logging(logfile=logfile, verbose=args.verbose, stream=sys.stderr)
    repo_root = _repo_root()
    data_dir = repo_root / "data"
    system_arch = _detect_system_arch(args.arch)
    try:
        deb_arch = deb_arch_from_system(system_arch)
    except ValueError as exc:
        log.error("%s (supported: x86_64, aarch64, i686, armv7l)", exc)
        return 1

    header = [
        ("Host OS", _detect_host_os()),
        (
            "Options",
            f"PKG={args.draft} DIST={args.dist or 'auto'} HOST={args.host or 'auto'} "
            f"ARCH={system_arch}({deb_arch}) INSPECT={not args.no_inspect}",
        ),
    ]
    if logfile:
        header.append(("Log file", str(logfile)))
    _log_header("--draft header", header)

    t0 = time.monotonic()
    try:
        result = draft_recipe(
            package_name=args.draft,
            dist=args.dist,
            host_dist=args.host,
            system_arch=system_arch,
            extra_sources=args.source,
            data_dir=data_dir,
            inspect_deb=not args.no_inspect,
        )
    except Exception as exc:
        log.error("%s --draft FAILED after %s: %s", __app_name__, _format_duration(time.monotonic() - t0), exc)
        log.debug("Traceback:", exc_info=True)
        if logfile:
            log.info("  Debug log : %s", logfile)
        return 1

    log.debug("Drafted recipe:\n%s", result.yaml_text.rstrip())

    if args.output:
        # Same file-vs-directory rules as the build's -o/--output (trailing "/" = dir).
        out_dir, out_file = resolve_output_target(args.output, default_out_dir=start_dir, start_dir=start_dir)
        # A directory target gets <App>.yml, the naming used in verified_yml/.
        out_path = out_file if out_file is not None else out_dir / f"{result.app.capitalize()}.yml"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(result.yaml_text, encoding="utf-8")
        log.info("Wrote draft recipe: %s (%s)", out_path, _format_duration(time.monotonic() - t0))
    else:
        # Without -o the recipe goes to stdout (logs went to stderr), so `--draft foo > Foo.yml`
        # works.
        sys.stdout.write(result.yaml_text)
    if logfile:
        log.info("  Debug log : %s", logfile)
    return 0


def run_clean_deb_cache(args: argparse.Namespace, ask=input) -> int:
    """`--clean-deb-cache`: show the shared .deb cache's size, ask, then empty it (v1.1.15)."""
    cache = Path(args.deb_cache or _cache_dir() / "debs").expanduser()
    files, size, freed = shared_cache_usage(cache)
    if not files:
        print(f"The shared .deb cache {cache} is already empty.")
        return 0
    print(f"Shared .deb cache: {cache}")
    print(f"  {files} file(s), {_human_size(size)}; deleting them frees {_human_size(freed)} at once.")
    if freed < size:
        print(f"  The other {_human_size(size - freed)} are hard links to the .debs in app directories "
              "(./<app>/*.deb), freed only when those are deleted too.")
    print("  No build may be running. The next builds download what they need again.")
    if not args.yes:
        if ask is input and not sys.stdin.isatty():
            print("ERROR: not asking without a terminal; add --yes to delete without asking.", file=sys.stderr)
            return 1
        try:
            answer = ask(f"Delete these {files} file(s)? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing deleted.")
            return 0
    deleted, deleted_size = clean_shared_cache(cache)
    print(f"Deleted {deleted} file(s) ({_human_size(deleted_size)}) from {cache}.")
    return 0 if deleted == files else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point: parse arguments and dispatch to `run_draft()` or `run_build()`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"{__app_name__} v{__version__}")
        return 0
    if args.jobs < 1:
        parser.error("--jobs must be 1 or more")
    if args.no_verify_release:
        # Every APT index read (build, --draft, --outdated) follows this variable.
        os.environ["PYDEB2AI_NO_VERIFY_RELEASE"] = "1"
    if args.clean_deb_cache:
        return run_clean_deb_cache(args)
    if args.outdated:
        return run_outdated(args)
    if args.lint:
        _setup_logging(logfile=None, verbose=args.verbose)
        recipes = expand_recipe_args(args.lint)
        if not recipes:
            print("ERROR: no recipe files (*.yml, *.yaml) in: " + " ".join(args.lint), file=sys.stderr)
            return 1
        return run_lint(recipes, _repo_root() / "data", Path.cwd())
    if args.draft:
        return run_draft(args)
    if not args.recipe:
        parser.print_help()
        return 1
    recipes = expand_recipe_args(args.recipe)
    if len(recipes) == 1:
        args.recipe = str(recipes[0])
        return run_build(args)
    if not recipes:
        print("ERROR: no recipe files (*.yml, *.yaml) in: " + " ".join(args.recipe), file=sys.stderr)
        return 1
    if args.log_file:
        parser.error("--log names one file; with several recipes each build writes its own default log")
    if args.output and not (args.output.endswith("/") or Path(args.output).is_dir()):
        parser.error("with several recipes, -o/--output must be a directory (end it with /)")
    return run_batch(args, recipes)


def expand_recipe_args(items: Sequence[str]) -> List[Path]:
    """Recipe files from the command line: files as given, directories' *.yml/*.yaml sorted."""
    out: List[Path] = []
    for item in items:
        path = Path(item)
        if path.is_dir():
            found = sorted(p for p in path.iterdir()
                           if p.is_file() and p.suffix.lower() in (".yml", ".yaml"))
            out.extend(found)
        else:
            out.append(path)
    # The same file twice is built once.
    seen = set()
    unique = []
    for p in out:
        key = p.resolve() if p.exists() else p
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _smoke_summary(smoke) -> str:
    """Short smoke-test result for the summary table."""
    if smoke is None:
        return "-"
    if smoke.skipped:
        return "skipped"
    if smoke.still_running:
        state = "running"
    elif smoke.exit_code is not None and smoke.exit_code < 0:
        state = f"killed (signal {-smoke.exit_code})"
    else:
        state = f"quit ({smoke.exit_code})"
    if smoke.fatal_lines:
        state += ", loader errors"
    if getattr(smoke, "python_error", ""):
        state += ", Python error"
    if smoke.window_checked:
        if not smoke.windows:
            state += ", no window"
        else:
            status, _suggest = window_match(smoke.windows.values(), smoke.desktop_id, smoke.startup_wm_class)
            state += {"wmclass": ", window matches", "name": ", window matches by name",
                      "none": ", window does not match", "nowindow": ", window"}[status]
    return state


def _short_duration(seconds: float) -> str:
    """Compact duration for the summary table: `28.3s`, `1m12s`, `1h02m`."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, sec = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f"{minutes}m{sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def run_batch(args: argparse.Namespace, recipes: Sequence[Path]) -> int:
    """Build several recipes one after the other, then print a summary table (v1.0.65).

    Each build is a normal build with its own debug log; a failed build does not stop
    the others. The exit code is 1 when any build failed.
    """
    rows: List[Tuple[str, str, str, str, str, str]] = []
    t0 = time.monotonic()
    failed = 0
    for n, recipe in enumerate(recipes, 1):
        print(f"\n#### [{n}/{len(recipes)}] {recipe}", flush=True)
        sub = argparse.Namespace(**vars(args))
        sub.recipe = str(recipe)
        t_one = time.monotonic()
        try:
            rc = run_build(sub)
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # run_build catches build errors; this is a last resort
            rc = 1
            _build_info["error"] = str(exc)
        took = _short_duration(time.monotonic() - t_one)
        outputs = _build_info.get("outputs") or []
        size = _human_size(sum(p.stat().st_size for p in outputs if p.is_file())) if outputs else "-"
        if rc != 0:
            failed += 1
            error = str(_build_info.get("error") or "see its log")
            rows.append((recipe.name, "FAILED", took, "-", "-", " ".join(error.split())[:60]))
        else:
            rows.append((recipe.name, "ok", took, size, str(_build_info.get("warnings", 0)),
                         _smoke_summary(_build_info.get("smoke"))))
    # The summary goes to the console only (each build has its own log).
    widths = [max(len(r[i]) for r in rows + [("Recipe", "Result", "Time", "Size", "Warnings", "Smoke test")])
              for i in range(6)]
    header = ("Recipe", "Result", "Time", "Size", "Warnings", "Smoke test")
    print(f"\n==== Summary of {len(recipes)} builds ({_short_duration(time.monotonic() - t0)}, "
          f"{len(recipes) - failed} ok, {failed} failed) ====")
    for row in [header] + rows:
        print("  " + "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return 1 if failed else 0
