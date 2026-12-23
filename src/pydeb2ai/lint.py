"""`--lint RECIPE...`: find recipe lines that are wrong, unneeded or out of date (v1.0.65).

Every pydeb2ai release has made some recipe lines unnecessary: the host check (v1.0.48)
replaced most `include_debs:`/`include_libs:` lists, the Qt6 `qt.conf` and the plugin
directory defaults (v1.0.59) replaced `env:` lines, `prune_docs:` and `binpatch_files:`
replaced `script:` boilerplate. The recipe reviews after v1.0.44 and v1.0.60 found them
by hand; `--lint` finds them in seconds and changes nothing.

It reads only the recipe and the exclude lists, plus, when the recipe was built before
in the current directory, that build's AppDir (`./<app>/<app>.AppDir`): with it, `env:`
values are compared with exactly what the build sets by itself. Findings are:

  * error: the recipe does not load, or cannot build (`dist:` without any source line);
  * warning: a line that does nothing or works against the build (`include_debs:` of a
    package nothing excludes, `wrap_bins:` without `bundle_libc`, an `env:` value equal
    to the automatic one, `union: true`);
  * info: a line that is probably no longer needed or has a simpler form (an
    `include_debs:` entry the host check would bundle by itself when needed, `script:`
    lines `prune_docs:` or `binpatch_files:` cover, a `name=version` pin).
"""
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .apt import read_list_file
from .lists import read_list_sections
from .recipe import Recipe, RecipeError, load_recipe_file

log = logging.getLogger(__name__)


@dataclass
class Finding:
    """One lint result."""

    level: str      # "error", "warning" or "info"
    line: int       # 1-based line in the recipe, 0 when not tied to one line
    message: str


def _line_of(text: str, *needles: str) -> int:
    """First line (1-based) containing all `needles`, 0 when none does."""
    for i, line in enumerate(text.splitlines(), 1):
        code = line.split(" #", 1)[0]
        if all(n in code for n in needles) and not line.lstrip().startswith("#"):
            return i
    return 0


# `script:` lines that a declarative key now does (v1.0.30-ish keys, kept as data).
_DOC_RM_RE = re.compile(r"\brm\b.*\busr/share/(?:doc|man|info)\b")
_BINPATCH_SED_RE = re.compile(r"""\bsed\b.*-i.*s[|#,/]/usr[|#,/]\.?/?\./?\.?/?[|#,/]g?.*\s(\S*usr/\S+)""")
_WMCLASS_RE = re.compile(r"StartupWMClass")


def automatic_env(appdir: Path, recipe: Recipe) -> Dict[str, str]:
    """The `env:` values the build sets by itself for this AppDir (same calls as cli.py)."""
    from .appdir import (gstreamer_env_defaults, gtk4_env_defaults, media_env_defaults,
                         path_env_defaults, qt6_env_defaults)
    env: Dict[str, str] = {}
    for part in (gtk4_env_defaults(appdir), media_env_defaults(appdir), qt6_env_defaults(appdir),
                 path_env_defaults(appdir)):
        env.update(part)
    if recipe.bundle_libc:
        env.update(gstreamer_env_defaults(appdir, recipe.lowerapp))
    return env


def lint_recipe(path: Path, data_dir: Path, start_dir: Optional[Path] = None) -> List[Finding]:
    """Return the findings for one recipe file."""
    try:
        recipe = load_recipe_file(path)
    except (RecipeError, OSError) as exc:
        return [Finding("error", 0, f"does not load: {exc}")]
    text = recipe.raw_text
    out: List[Finding] = []

    def add(level: str, message: str, *needles: str) -> None:
        """Record a finding on the first line holding all `needles` (0 without needles)."""
        out.append(Finding(level, _line_of(text, *needles) if needles else 0, message))

    ing = recipe.ingredients
    if ing.dist and not (ing.sources or ing.ppas):
        add("error", "dist: is set but there is no sources: or ppas: line, so no package can be found", "dist:")
    if not ing.dist and (ing.packages or ing.package) and not ing.debs and not ing.ghreleases:
        add("error", "packages: without dist: and sources: is never resolved", "packages:")

    # --- the exclude lists ---------------------------------------------------------
    deb_sections = read_list_sections(data_dir / "excludedeblist")
    lib_sections = read_list_sections(data_dir / "excludelist")
    excluded_debs = {n for names in deb_sections.values() for n in names}
    excluded_libs = set(read_list_file(data_dir / "excludelist"))
    graphics_debs = set(deb_sections.get("graphics", []))
    glibc_debs = set(deb_sections.get("glibc", []))
    noop_debs, glibc_kept, graphics, host_checked = [], [], [], []
    for name in recipe.all_include_debs:
        if name not in excluded_debs:
            noop_debs.append(name)
        elif name in glibc_debs and recipe.bundle_libc:
            glibc_kept.append(name)
        elif name in graphics_debs:
            graphics.append(name)
        elif recipe.host_check:
            host_checked.append(name)
    if noop_debs:
        add("warning", f"include_debs: {', '.join(noop_debs)}: not in data/excludedeblist, so bundled "
                       "anyway (when a dependency needs them); the entries do nothing", noop_debs[0])
    if glibc_kept:
        add("warning", f"include_debs: {', '.join(glibc_kept)}: glibc, which bundle_libc: true bundles "
                       "anyway", glibc_kept[0])
    if graphics:
        add("info", f"include_debs: {', '.join(graphics)}: graphics driver packages the host should "
                    "provide (they must match the host's kernel and GPU)", graphics[0])
    if host_checked:
        add("info", f"include_debs: {', '.join(host_checked)}: the host check bundles these by itself "
                    "when the building host's copy is too old; keep them only if every host needs them",
            host_checked[0])
    noop_libs = [n for n in recipe.all_include_libs if n not in excluded_libs]
    if noop_libs:
        add("warning", f"include_libs: {', '.join(noop_libs)}: not in data/excludelist, so kept anyway; "
                       "the entries do nothing", noop_libs[0])
    glibc_libs = [n for n in recipe.all_include_libs
                  if n in set(lib_sections.get("glibc", [])) and recipe.bundle_libc]
    if glibc_libs:
        add("warning", f"include_libs: {', '.join(glibc_libs)}: glibc, which bundle_libc: true keeps "
                       "anyway", glibc_libs[0])

    # --- keys that depend on each other --------------------------------------------
    if not recipe.bundle_libc:
        if recipe.wrap_bins:
            add("warning", "wrap_bins: does nothing without bundle_libc: true", "wrap_bins")
        if recipe.loader_in_bin:
            add("warning", "loader_in_bin: true does nothing without bundle_libc: true", "loader_in_bin")
    if recipe.binpatch and recipe.bundle_libc:
        add("warning", "binpatch: true with bundle_libc: true can corrupt the bundled glibc; "
                       "use binpatch_files: for the app's own files", "binpatch:")
    if recipe.union:
        add("warning", "union: true (libunionpreload) does not intercept the openat calls of glibc 2.41 "
                       "/ GLib 2.84; prefer path relocation (binpatch_files:, env:)", "union:")
    if not recipe.smoke_test:
        add("info", "smoke_test: false: the build will not start the app to check it", "smoke_test")
    for raw in list(ing.packages) + ([ing.package] if ing.package else []):
        if "=" in raw:
            add("info", f"{raw} is pinned: it gets no updates (--outdated lists it as pinned)", raw)

    # --- script: lines the declarative keys cover ----------------------------------
    for line in recipe.script:
        if _DOC_RM_RE.search(line) and not recipe.prune_docs:
            add("info", "this script: line removes doc trees; prune_docs: true does it", line.strip()[:40])
        m = _BINPATCH_SED_RE.search(line)
        if m:
            add("info", f"this script: line relocates /usr in {m.group(1)}; binpatch_files: does it "
                        "(and makes AppRun cd into usr/)", line.strip()[:40])
        if _WMCLASS_RE.search(line) and not recipe.startup_wm_class:
            add("info", "this script: line edits StartupWMClass; startup_wm_class: does it", line.strip()[:40])

    # --- env: against what the last build set by itself ----------------------------
    if recipe.env:
        appdir = (start_dir or Path.cwd()) / recipe.app / f"{recipe.app}.AppDir"
        if appdir.is_dir():
            auto = automatic_env(appdir, recipe)
            for var, value in recipe.env.items():
                if var in auto and auto[var] == value:
                    add("warning", f"env: {var} is exactly what the build sets by itself; the line can go",
                        f"{var}:")
                elif var in auto:
                    add("info", f"env: {var} overrides the build's own value {auto[var]}", f"{var}:")
        else:
            # Counted by run_lint() into one line for all recipes.
            out.append(Finding("env-unchecked", 0, ""))
    out.sort(key=lambda f: (f.line or 10**6, f.level))
    return out


def run_lint(paths: Sequence[Path], data_dir: Path, start_dir: Optional[Path] = None) -> int:
    """Lint each recipe and log the findings; return 1 if any recipe has an error."""
    errors = 0
    totals = {"error": 0, "warning": 0, "info": 0}
    env_unchecked: List[str] = []
    for path in paths:
        findings = lint_recipe(path, data_dir, start_dir)
        if any(f.level == "env-unchecked" for f in findings):
            env_unchecked.append(path.stem)
            findings = [f for f in findings if f.level != "env-unchecked"]
        for f in findings:
            totals[f.level] += 1
            where = f"{path}:{f.line}" if f.line else str(path)
            {"error": log.error, "warning": log.warning, "info": log.info}[f.level]("%s: %s", where, f.message)
        if any(f.level == "error" for f in findings):
            errors += 1
        if not findings:
            log.info("%s: nothing to report", path)
    if env_unchecked:
        log.info("env: of %d recipe(s) not compared with the build's automatic values (no earlier build "
                 "in ./<app>/ here; build once, then lint again): %s", len(env_unchecked),
                 ", ".join(env_unchecked))
    log.info("--lint: %d recipe(s), %d error(s), %d warning(s), %d note(s)", len(paths),
             totals["error"], totals["warning"], totals["info"])
    return 1 if errors else 0
