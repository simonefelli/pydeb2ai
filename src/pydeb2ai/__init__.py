"""pydeb2ai — Convert Debian packages and YAML recipes into portable AppImages.

A reading guide for people new to the code (v1.1.24). Every module, class and function
has a docstring (tests/test_v1051.py checks it), and the comments say *why* the code
does something, usually naming the app whose bug it fixed and the version. Where to start:

* `cli.py` is the entry point. `main()` parses the options and calls `run_build()` once
  per recipe, `run_draft()` for `--draft`, or the `--lint`/`--outdated` reports.
  `run_build()` reads top to bottom as the four timed phases of a build:
    1. APT: `recipe.py` reads the YAML, `apt.py` downloads the indexes (checked by
       `release.py`) and resolves the packages, `hostcheck.py` compares them with the
       building host;
    2. extract: `appdir.extract_deb()` unpacks exactly this build's `.deb`s;
    3. prepare: the long middle of `run_build()`, mostly calls into `appdir.py` (repairs
       and relocation of the unpacked files) and `apprun.py` (the AppRun launcher);
    4. package: `packager.py` runs appimagetool or uruntime, then `smoketest.py` starts
       the result on a hidden display (with `x11.py` to look at its windows).
* `drafter.py` is `--draft`: it reads the APT index and the app's own `.deb`, guesses what
  a recipe needs, and writes YAML that `recipe.py` must accept before it is printed.
  Per-app knowledge lives in tables near the top (`_SELF_LOCATING_APPS`, ...) and in
  `data/extras`.
* Text that ends up inside an AppImage (AppRun, shims, helper scripts) is built as Python
  strings in `apprun.py` and `appdir.py`. It must stay plain POSIX `sh`; the tests run
  `sh -n` on it. Those strings carry their own `#` comments, which are written for
  someone reading the AppRun of a finished AppImage.
* `data/excludedeblist`, `data/excludelist` (what is left to the host) and
  `data/extras` (optional packages for drafts) are plain text with `#` comments;
  `lists.py` reads their `[sections]`.
* `tests/test_vXYZ.py` holds the tests added with release X.Y.Z, so the test file of a
  version shows what that release fixed; `ai_log.md` describes the same changes in prose.
"""

__app_name__ = "pydeb2ai"
# Bumped with every release; also printed by `-V` and in each build log header.
# The version appears in README.md, manual.md and ai_log.md too.
__version__ = "1.1.24"
