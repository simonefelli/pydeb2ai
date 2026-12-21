"""Command-line interface and build orchestrator for pydeb2ai.

Coordinates the end-to-end pipeline in order:
  1. Load and validate the YAML recipe (`recipe.py`).
  2. Acquire `.deb`s from GitHub releases, local/remote `debs:`, and APT repos (`apt.py`).
  3. Extract active `.deb`s into `<app>/<app>.AppDir` (`appdir.py`).
  4. Copy icons/.desktop, auto-detect private library dirs, and generate `AppRun` (`apprun.py`).
  5. Run recipe `script:` hooks inside `<app>.AppDir`.
  6. Normalize & validate `.desktop`, compile schemas/MIME/pixbuf caches, and install shims
     (`glycin bwrap`, `python3`, `QtWebEngineProcess`, and declarative `wrap_bins:`).
  7. Detect app version, apply optional `binpatch:`/`union:`, prune `excludelist` libs,
     resolve `.DirIcon`, run `post_script:`, normalize permissions, and pack via
     `appimagetool` (SquashFS) or `uruntime` (DwarFS) (`packager.py`).
  8. Emit a concise phase-by-phase build timing summary to the terminal and debug log.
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
from typing import List, Optional, Sequence

from . import __app_name__, __version__
from .appdir import (
    apply_binpatch,
    build_union_preload,
    compile_schemas_and_mime,
    configure_qt_conf,
    copy_desktop_files,
    copy_hicolor_icons,
    delete_blacklisted,
    ensure_diricon,
    extract_deb,
    flatten_aux_lib_dirs,
    generate_pixbuf_cache,
    get_initial_icon,
    install_glycin_bwrap_shim,
    install_python3_libc_shim,
    install_qtwebengine_libc_shim,
    install_wrap_bins_shims,
    normalize_and_validate_desktop,
    normalize_permissions,
    run_recipe_script,
    strip_desktop_icon_extensions,
)
from .apprun import detect_private_lib_dirs, write_apprun
from .apt import (
    AptIndex,
    AptResolver,
    acquire_github_releases,
    acquire_recipe_debs,
    build_sources_list,
    deb_arch_from_system,
    index_local_deb,
    load_excludedeblist,
)
from .drafter import draft_recipe
from .packager import build_type2_appimage, detect_version, resolve_output_target
from .recipe import RecipeError, load_recipe_file

log = logging.getLogger("pydeb2ai")

# Host binaries strictly required for non-dry-run builds.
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
    if re.match(r"^i.86$", m):
        return "i686"
    return m


def _setup_logging(logfile: Optional[Path], verbose: bool, stream=None) -> None:
    """Configure console (`INFO`/`DEBUG`) and optional file (`DEBUG`) logging handlers."""
    root_logger = logging.getLogger("pydeb2ai")
    root_logger.setLevel(logging.DEBUG)
    root_logger.handlers.clear()

    console = logging.StreamHandler(stream if stream is not None else sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    root_logger.addHandler(console)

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
    return Path(__file__).resolve().parents[2]


def _default_logfile(start_dir: Path, recipe_arg: str) -> Path:
    """Build the default timestamped debug log path in the current working directory."""
    base = Path(recipe_arg).name
    base = re.sub(r"\.(ya?ml)$", "", base, flags=re.IGNORECASE)
    base = re.sub(r"[^a-zA-Z0-9._-]", "_", base)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return start_dir / f"{__app_name__}-{base}-{stamp}.log"


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for `pydeb2ai`."""
    p = argparse.ArgumentParser(
        prog=__app_name__,
        description="Convert Debian packages and YAML recipes into portable Type 2 AppImages.",
    )
    p.add_argument("recipe", nargs="?", help="Path to a local YAML recipe file")
    p.add_argument(
        "--bundle-libc",
        action="store_true",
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
    p.add_argument("--allow-unknown-keys", action="store_true", help="Disable strict YAML key validation")
    p.add_argument("--draft", metavar="PKG", default=None, help="Draft a starter YAML recipe for Debian package PKG by querying APT indexes")
    p.add_argument("--dist", default=None, help="Target Debian/Ubuntu suite for --draft (e.g. trixie, forky, stonking; defaults to host suite)")
    p.add_argument("--host", default=None, help="Host Debian/Ubuntu suite for --draft cross-release detection (defaults to /etc/os-release)")
    p.add_argument("--source", action="append", default=None, help="Additional APT 'deb ...' source line for --draft (repeatable)")
    p.add_argument("--no-inspect", action="store_true", help="Skip downloading/inspecting the root .deb during --draft (metadata-only)")
    p.add_argument("-v", "--verbose", action="store_true", help="Print DEBUG logs to console as well as log file")
    p.add_argument("-V", "--version", action="store_true", help="Show version and exit")
    return p


def run_build(args: argparse.Namespace) -> int:
    """Execute the full recipe-to-AppImage build pipeline and return an exit code."""
    start_dir = Path.cwd().resolve()
    recipe_path = Path(args.recipe)
    if not recipe_path.is_file():
        print(f"ERROR: Recipe file not found: {args.recipe}", file=sys.stderr)
        return 1

    # Resolve debug log destination before validating so YAML errors are logged too.
    logfile: Optional[Path] = None
    if not args.no_log:
        if args.log_file:
            lp = Path(args.log_file)
            logfile = lp if lp.is_absolute() else (start_dir / lp)
        else:
            logfile = _default_logfile(start_dir, args.recipe)

    _setup_logging(logfile, verbose=args.verbose)

    repo_root = _repo_root()
    data_dir = repo_root / "data"
    cache_dir = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / __app_name__
    system_arch = _detect_system_arch(args.arch)
    deb_arch = deb_arch_from_system(system_arch)

    try:
        recipe = load_recipe_file(recipe_path, allow_unknown_keys=args.allow_unknown_keys)
    except RecipeError as exc:
        log.error("Recipe validation failed: %s", exc)
        return 1

    bundle_libc = bool(args.bundle_libc or recipe.bundle_libc)
    # CLI flags (--dwarfs / --runtime) override the recipe's `runtime:` key.
    effective_runtime = "uruntime" if args.dwarfs else (args.runtime or recipe.runtime or "appimagetool")

    # Emit reproducible environment diagnostics at the top of every build log.
    log.info("==================== %s debug header ====================", __app_name__)
    log.info("Version     : %s v%s", __app_name__, __version__)
    log.info("Timestamp   : %s", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    log.info("Python      : %s", sys.version.split()[0])
    log.info("Working dir : %s", start_dir)
    log.info("Install dir : %s", repo_root)
    log.info("Host OS     : %s", _detect_host_os())
    log.info("Kernel      : %s", " ".join(platform.uname()[:3]))
    host_glibc = _detect_host_glibc()
    log.info("Host glibc  : %s", host_glibc)
    log.info(
        "Options     : APP=%s BUNDLE_LIBC=%s BINPATCH=%s UNION=%s RUNTIME=%s ARCH=%s(%s) DRY_RUN=%s",
        recipe.app,
        bundle_libc,
        recipe.binpatch,
        recipe.union,
        effective_runtime,
        system_arch,
        deb_arch,
        args.dry_run,
    )
    if logfile:
        log.info("Log file    : %s", logfile)
    log.info("==============================================================")
    log.debug("Recipe (%s):\n%s", recipe.source_path, recipe.raw_text.rstrip())

    # Use monotonic clock for accurate elapsed timing immune to NTP jumps.
    build_start = time.monotonic()

    try:
        if not args.dry_run:
            _check_dependencies()

        work_dir = start_dir / recipe.app
        appdir = work_dir / f"{recipe.app}.AppDir"
        out_dir = start_dir / "out"
        if not args.dry_run:
            work_dir.mkdir(parents=True, exist_ok=True)
            # Always rebuild AppDir from scratch while retaining cached .debs in work_dir.
            if appdir.exists():
                shutil.rmtree(appdir)

        active_debs: List[str] = []
        extra_local_debs: List[Path] = []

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
            excluded.update(recipe.ingredients.exclude)
            # `pretend:` tells the resolver to assume these packages are supplied by host.
            for pretend_item in recipe.ingredients.pretend:
                parts = pretend_item.split()
                if parts:
                    excluded.add(parts[0])

            apt_index = AptIndex()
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
            apt_index.update_from_sources(sources, deb_arch=deb_arch)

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
            )
            for d in active_debs:
                resolver.mark_active_deb(d)

            for pkg in install_pkgs:
                resolver.resolve_and_download(pkg)

            active_debs = resolver.active_debs
            apt_sec = time.monotonic() - t_apt_start

            if args.dry_run:
                log.info(
                    "Dry-run complete: %d active .deb(s) resolved, %d unresolved (APT %s).",
                    len(active_debs),
                    len(resolver.unresolved),
                    _format_duration(apt_sec),
                )
                return 0
        else:
            apt_sec = time.monotonic() - t_apt_start

        if args.dry_run:
            log.info(
                "Dry-run complete: %d active .deb(s) (APT %s).",
                len(active_debs),
                _format_duration(apt_sec),
            )
            return 0

        # --- Phase 2: Extraction into fresh AppDir ---
        t_extract_start = time.monotonic()
        if recipe.ingredients.post_script:
            run_recipe_script(recipe.ingredients.post_script, cwd=work_dir, label="ingredients.post_script")

        (appdir / "usr/bin").mkdir(parents=True, exist_ok=True)
        (appdir / "usr/lib").mkdir(parents=True, exist_ok=True)

        if active_debs:
            # Extract strictly the deduplicated active set resolved for this build.
            log.info("Extracting %d active .deb package(s) into %s...", len(active_debs), appdir.name)
            for deb_name in dict.fromkeys(active_debs):
                deb_path = work_dir / deb_name
                if deb_path.is_file():
                    extract_deb(deb_path, appdir)
        else:
            all_debs = sorted(work_dir.glob("*.deb"))
            log.info("Extracting %d local .deb package(s) into %s...", len(all_debs), appdir.name)
            for deb_path in all_debs:
                extract_deb(deb_path, appdir)
        extract_sec = time.monotonic() - t_extract_start

        # --- Phase 3: AppDir assembly, recipe script, shims & library pruning ---
        t_prepare_start = time.monotonic()
        copy_hicolor_icons(appdir, recipe.lowerapp)
        get_initial_icon(appdir, recipe.lowerapp)
        write_apprun(
            appdir=appdir,
            bundle_libc=bundle_libc,
            union=recipe.union,
            arch=system_arch,
            env=recipe.env,
            cache_dir=cache_dir,
            binpatch=recipe.binpatch,
        )
        copy_desktop_files(appdir, recipe.lowerapp)
        configure_qt_conf(appdir)
        flatten_aux_lib_dirs(appdir)

        # Run user `script:` BEFORE desktop validation and shims so recipes can copy/fix
        # `.desktop` files or install custom arg-filtering wrappers before auto-shims run.
        if recipe.script:
            run_recipe_script(recipe.script, cwd=appdir, label="script")

        desktop = normalize_and_validate_desktop(appdir)

        compile_schemas_and_mime(appdir)
        generate_pixbuf_cache(appdir, bundle_libc=bundle_libc)
        install_glycin_bwrap_shim(appdir, bundle_libc=bundle_libc)
        install_python3_libc_shim(appdir, bundle_libc=bundle_libc)
        install_qtwebengine_libc_shim(appdir, bundle_libc=bundle_libc)
        # Re-scan private lib dirs after `script:` in case the script rearranged libs.
        install_wrap_bins_shims(
            appdir=appdir,
            wrap_bins=recipe.wrap_bins,
            bundle_libc=bundle_libc,
            extra_lib_dirs=detect_private_lib_dirs(appdir),
        )

        # Detect version before pruning/patching so .deb filename matching stays exact.
        version = detect_version(work_dir, recipe.lowerapp, active_debs)

        if recipe.binpatch:
            apply_binpatch(appdir)
        if recipe.union:
            build_union_preload(appdir)

        delete_blacklisted(
            appdir=appdir,
            excludelist_path=data_dir / "excludelist",
            bundle_libc=bundle_libc,
            include_libs=recipe.all_include_libs,
        )

        strip_desktop_icon_extensions(appdir)
        ensure_diricon(appdir, desktop)

        # `post_script:` runs immediately before packaging, after excludelist pruning.
        if recipe.post_script:
            run_recipe_script(recipe.post_script, cwd=appdir, label="post_script")

        normalize_permissions(appdir)
        prepare_sec = time.monotonic() - t_prepare_start

        # --- Phase 4: SquashFS (appimagetool) or DwarFS (uruntime) packaging ---
        t_pack_start = time.monotonic()
        effective_output = args.output or recipe.output or None
        resolved_out_dir, resolved_out_file = resolve_output_target(
            effective_output, default_out_dir=out_dir, start_dir=start_dir
        )
        build_type2_appimage(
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
        total_sec = time.monotonic() - build_start

        log.info("============================================================")
        log.info("%s (v%s) finished successfully (exit code: 0)", __app_name__, __version__)
        log.info(
            "  Timing    : total %s (APT %s | extract %s | prepare %s | package [%s] %s)",
            _format_duration(total_sec),
            _format_duration(apt_sec),
            _format_duration(extract_sec),
            _format_duration(prepare_sec),
            effective_runtime,
            _format_duration(package_sec),
        )
        if logfile:
            log.info("  Debug log : %s", logfile)
        log.info("============================================================")
        return 0

    except Exception as exc:
        elapsed = time.monotonic() - build_start
        log.error("%s (v%s) FAILED after %s: %s", __app_name__, __version__, _format_duration(elapsed), exc)
        log.debug("Traceback:", exc_info=True)
        if logfile:
            log.info("  Debug log : %s", logfile)
        return 1


def run_draft(args: argparse.Namespace) -> int:
    """Query Debian/Ubuntu APT indexes and write or print a starter YAML recipe."""
    start_dir = Path.cwd().resolve()
    logfile: Optional[Path] = None
    if not args.no_log:
        if args.log_file:
            lp = Path(args.log_file)
            logfile = lp if lp.is_absolute() else (start_dir / lp)
        else:
            logfile = _default_logfile(start_dir, f"draft-{args.draft}")

    # Send progress logs to stderr during --draft so stdout stays clean YAML for piping.
    _setup_logging(logfile=logfile, verbose=args.verbose, stream=sys.stderr)
    repo_root = _repo_root()
    data_dir = repo_root / "data"
    system_arch = _detect_system_arch(args.arch)
    deb_arch = deb_arch_from_system(system_arch)

    log.info("==================== %s --draft header ====================", __app_name__)
    log.info("Version     : %s v%s", __app_name__, __version__)
    log.info("Timestamp   : %s", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    log.info("Python      : %s", sys.version.split()[0])
    log.info("Host OS     : %s", _detect_host_os())
    log.info(
        "Options     : PKG=%s DIST=%s HOST=%s ARCH=%s(%s) INSPECT=%s",
        args.draft,
        args.dist or "auto",
        args.host or "auto",
        system_arch,
        deb_arch,
        not args.no_inspect,
    )
    if logfile:
        log.info("Log file    : %s", logfile)
    log.info("==============================================================")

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
        raw_out = args.output.strip()
        is_dir_hint = raw_out.endswith("/") or (os.sep != "/" and raw_out.endswith(os.sep))
        out_path = Path(raw_out).expanduser()
        if not out_path.is_absolute():
            out_path = start_dir / out_path
        if is_dir_hint or out_path.is_dir():
            out_path.mkdir(parents=True, exist_ok=True)
            out_path = out_path / f"{result.app.capitalize()}.yml"
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(result.yaml_text, encoding="utf-8")
        log.info("Wrote draft recipe: %s (%s)", out_path, _format_duration(time.monotonic() - t0))
    else:
        sys.stdout.write(result.yaml_text)
    if logfile:
        log.info("  Debug log : %s", logfile)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point: parse arguments and dispatch to `run_draft()` or `run_build()`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"{__app_name__} v{__version__}")
        return 0
    if args.draft:
        return run_draft(args)
    if not args.recipe:
        parser.print_help()
        return 1
    return run_build(args)
