# AI Architecture & Change Log (`pydeb2ai`)

`pydeb2ai` is a modular Python 3 rewrite derived from the modernized `AppImageCommunity/pkg2appimage` shell engine (carrying forward 100% of v16 parity and verified Debian Trixie/Forky recipe knowledge).

**How this file is organised:** the first section describes the code as it is now (kept up to date with every release). The `v1.0.0` sections below it describe the original baseline and are kept for history. After them comes one section per release, oldest first, `v1.0.1` to the current release at the end. `manual.md` is the user guide; this file records what changed, why, and how it was checked.

---

## Current State (v1.1.2, 2026-12-24)

stdlib-only Python 3 (3.9+), no `pip` packages. 86 verified recipes, 410 `unittest` tests (`PYTHONPATH=src python3 -m unittest discover -s tests`), run by GitHub Actions on Python 3.9 and 3.13 for every pull request (v1.1.0). Releases are git tags `vX.Y.Z` with a GitHub Release; user-facing notes are in `CHANGELOG.md`. Generated scripts (AppRun, shims) are POSIX `/bin/sh` and checked with `sh -n` in the tests.

### Modules (`src/pydeb2ai/`)
* **`cli.py`:** argument parsing (several recipes per run with a summary table since v1.0.65; `--lint`, `--outdated`), dual logging (INFO console, DEBUG `./pydeb2ai-<recipe>-<timestamp>.log`), the warning recap, and the build orchestrator `run_build()` (four timed phases below) plus `run_draft()` for `--draft`.
* **`recipe.py`:** stdlib YAML subset parser with line numbers (mappings, lists, flow lists, block scalars, raw bash in `script:`), strict key validation and the `Recipe`/`Ingredients` dataclasses.
* **`debver.py`:** Debian Policy §5.6.12 version comparison (epochs, `~`).
* **`apt.py`:** `Packages` index download/parsing (`.xz` > `.gz` > plain, flat repos, PPAs over HTTPS), local `.deb` indexing, the recursive resolver (`Pre-Depends`/`Depends`, `Provides`, `|` alternatives, exclude lists, `pretend:`), SHA256-checked atomic downloads (several at a time since v1.0.56, `--jobs`, default 6; indexes too), the `.deb` cache shared by all recipes (v1.0.64, `~/.cache/pydeb2ai/debs`, hard links, 90-day pruning), GitHub release assets, and the stop on unreachable sources (v1.0.46).
* **`hostcheck.py`:** the host check (v1.0.48): versioned relations against `/var/lib/dpkg/status` in the APT phase (since v1.0.53 also keeping source families whole across an upstream version gap), and an ELF symbol/symbol-version comparison of excluded libraries with the host's copies in the prune phase.
* **`appdir.py`:** `.deb` extraction (`dpkg-deb`, or `ar` + `tar`), icons and `.DirIcon`, `.desktop` repair and validation, GLib schema/MIME/gdk-pixbuf caches, every ld-linux shim (python3, QtWebEngine, glycin `bwrap`, gst-plugin-scanner, `wrap_bins:` with globs, auto-wrapped helpers), `loader_in_bin`, WebKitGTK relocation, `binpatch`/`binpatch_files`, `prune_docs`, excludelist pruning, permission clean-up, the GTK 4.20+/MLT/GStreamer AppRun defaults, and (v1.0.59) the Qt6 `qt.conf` with its Qt6 defaults and the plugin/data-dir defaults (`GEGL_PATH`, `BABL_PATH`, Tcl/Tk, libdecor, Imlib2, folks, `MAGIC`), and (v1.0.60) the `kioexec` link into the app's directories.
* **`apprun.py`:** AppRun generators (bundle_libc loader-aware, legacy `union:`, native script, upstream binary), the bundled library search path and the shim template, private library dir detection, and the host-environment helpers (v1.0.52: AppRun saves the host's values, `usr/lib/pydeb2ai/host-run`, `gio-launch-desktop` and the `usr/bin/xdg-open` shim put them back for host programs). Since v1.0.61 the `bundle_libc` AppRun drops the host's `LD_PRELOAD` (`PYDEB2AI_KEEP_LD_PRELOAD=1` keeps it) and its `APPIMAGE_DEBUG_LOG` lists the environment.
* **`report.py`:** read-only build reports: a small ELF reader (`PT_INTERP`, `DT_NEEDED`), libraries the host must provide, unwrapped helpers, Python modules the app imports but the bundle lacks, symlinks leaving the AppImage, bundled dirs that bundled files only know by their host `/usr` path (v1.0.59; UTF-16 strings too since v1.0.60), largest packages.
* **`drafter.py`:** `--draft PKG`: target/host suite detection, toolkit heuristics, inspection of the app's own and same-source packages (hardcoded `/usr` paths, `dlopen()` names, helpers, QML and Python imports, `/proc/self/exe`, and since v1.0.62 Qt SQL driver names and programs run from the app's own directory), producing a recipe that is parsed by the real loader before it is written.
* **`smoketest.py`:** the post-build smoke test (v1.0.55): starts `AppRun` on a private Xvfb display with a throw-away `HOME` and its own session bus, then reports an early quit, loader errors in the output, libraries left to the host that this machine lacks (v1.0.62) and libraries the app's processes mapped from the host (`/proc/<pid>/maps`) that neither the bundle nor the exclude lists account for. Since v1.0.63 it also checks the windows on the display (none shown, `WM_CLASS` against `StartupWMClass=`/the desktop id) and saves a screenshot.
* **`release.py`:** (v1.0.65) signed indexes: each source line's `InRelease` checked with `sqv` or `gpgv` against `signed-by=` or the host's APT keyrings, the signed `SHA256:` list handed to `apt.read_index_dir`; bad signature or changed index stops the build, unverifiable lines are INFO.
* **`lint.py`:** (v1.0.65) `--lint`: recipe errors, include-list no-ops, host-check notes, keys that need `bundle_libc`, `script:` lines a declarative key covers, `env:` against a previous build's automatic values.
* **`manifest.py`:** (v1.0.64) the bundle manifest `usr/share/pydeb2ai/manifest.json` (recipe, sources, packages with version/SHA256/origin) and `--outdated` (reads it from AppImages via `--appimage-extract`, AppDirs, `.json`, directories; compares with the sources' current indexes).
* **`x11.py`:** (v1.0.63) a read-only X11 client over the display's Unix socket (set-up, `QueryTree`, `GetWindowAttributes`, `GetGeometry`, `InternAtom`, `GetProperty`, `GetImage`) and a `zlib` PNG writer, so the window check needs no `x11-utils`/`python3-xlib`.
* **`packager.py`:** version detection, the `.glibcX.Y` label, `appimagetool` (SquashFS) or `uruntime` (DwarFS) packaging with a live progress bar, output placement.
* **`tools.py`:** pinned releases and SHA256s of `appimagetool` (1.9.1), the AppImage type2 runtime (`20251108`, v1.0.63, passed as `--runtime-file`), `uruntime` (v0.8.5) and the upstream `AppRun`, checked on download and on every cached use (v1.0.52).
* **`lists.py`:** reads the `[section]` headers of the exclude lists (v1.0.57) and gives the code its glibc and host-only sets, with built-in defaults for a list without sections.
* **`data/excludedeblist`, `data/excludelist`:** packages and libraries left to the host, grouped in `[sections]` with `#` comments; reviewed against trixie, forky and resolute in v1.0.53. The `[glibc]`, `[graphics]` and `[audio]` sections carry the rules `apt.py`, `appdir.py` and `hostcheck.py` apply. `--draft`'s own Mesa and GnuPG tuples remain only as a fallback (the list filters them out).

### Build pipeline (`cli.run_build()`)
1. **APT:** recipe validation; GitHub releases, `ingredients.script`, `ingredients.debs`; exclude lists; index local `.deb`s and APT sources (in parallel); resolve; package half of the host check; then download the queued `.deb`s in parallel and SHA256-check each (v1.0.56). `--dry-run` stops here.
2. **Extract:** `ingredients.post_script`, then exactly this build's `.deb`s into a fresh `<app>/<app>.AppDir`.
3. **Prepare:** icons, lib-dir flattening, WebKitGTK relocation, AppRun (recipe `env:` over automatic defaults), `.desktop`/`qt.conf`, `prune_docs`/`binpatch_files`, `script:`, desktop validation, caches, shims, `loader_in_bin`, the `kioexec` link, host-environment helpers, version detection, `binpatch`/`union`, library half of the host check and excludelist pruning, `.DirIcon`, `post_script:`, permissions, build reports.
4. **Package:** `appimagetool` or `uruntime` into `./out/` or the `-o`/`output:` target.
5. **Smoke test (v1.0.55):** the AppDir's `AppRun` under Xvfb for 10 s (`--no-smoke-test`, `--smoke-test-seconds`, `smoke_test: false`); only logs. Then the timing summary and warning recap.

### Verified recipes (`verified_yml/`, 86)
* `trixy_on_trixy/` (33) and `forky_on_forky/` (28): the same apps as native recipes for their own suite (v1.0.50), plus Dia (v1.0.56), Links2 (v1.1.1), Gnuplot, Genius and Gnome-genius (v1.1.2) in trixie.
* `forky_on_trixy/` (11, Dia since v1.0.56), `resolute_on_trixy/` (12: Audacity, Blender, darktable, Foliate, GIMP, gThumb, Inkscape, Kate, Kdenlive, Krita, OBS Studio, Shotcut), `stonking_on_trixy/` (2): cross-release, `bundle_libc: true`.

### Known caveats
* `union: true` (legacy `libunionpreload.so`) does not intercept the `openat`-style calls of glibc 2.41 / GLib 2.84; prefer a direct AppRun with path relocation.
* Host daemons and permissions (`ipp-usb`, SANE udev rules, `/dev/fuse`) stay the host's job; graphics drivers, JACK and PipeWire client libraries always come from the host.
* Sources whose archive key is not on the building host (Ubuntu's archive without `ubuntu-keyring`, PPAs without a `signed-by=` key) are read unverified, with an INFO line (v1.0.65).
* KDE Frameworks helpers only looked up at the host path stay the host's (v1.0.60 check): `kconf_update`, `purposeprocess` (only for QML-packaged Purpose plugins; Okular's Share menu runs its plugins in-process), `kdesu`, KCrash's `drkonqi`.
* Host programs that the app starts directly (KDE's KIO on Plasma, plain `fork`+`exec`) still inherit AppRun's environment; only `xdg-open` and GLib `.desktop` launches restore the host's (v1.0.52). Minimal native recipes using the upstream AppRun binary get no restore at all.
* The host-library report guesses package names from sonames (`libjack.so.0` shows `libjack0`, Debian desktops usually have `libjack-jackd2-0`).
* gjs prepends its compiled-in typelib path, so on a host with a different gjs installed the host's `GjsPrivate` typelib wins.
* A plain `--draft gimp` still needs the `GIMP3_*` paths by hand (`GEGL_PATH`/`BABL_PATH` are automatic since v1.0.59).
* Not rechecked since v1.0.46/v1.0.50 on a real trixie host (on hold by the user's choice): the trixie QGIS, Pdfbooklet, Weasis and Zoom recipes. Pdfbooklet, Weasis and Zoom need the user's local `.deb` files.

### Not started
* Nothing from the 2026-12-23 list; it is done (v1.0.63 to v1.0.65).

---

## v1.0.0 Baseline (Full `pkg2appimage` v16 Parity + Python Modernization)

### Architecture (`src/pydeb2ai/`)
* **`recipe.py`:** Zero-dependency YAML parser (Python stdlib only) with line-number tracking, inline `#` comment stripping (preserving URL fragments), multiline block scalar support (`|`, `|-`, `>`), legacy raw bash line support in `script:`/`post_script:` blocks, optional declarative `env:` block, and strict schema validation that immediately flags unindented keys (such as `exclude:` at column 0).
* **`debver.py`:** Full Debian Policy §5.6.12 version comparator (`epoch:upstream-revision` with `~` pre-release precedence), replacing `sort -V` + `0:` epoch prefix hacks.
* **`apt.py`:** In-memory deb822 `Packages` indexer with native `gzip` (`Packages.gz`) and `lzma` (`Packages.xz`) decompression, `dpkg-deb -f` local `.deb` indexing, `Pre-Depends` + `Depends` + `Provides` virtual resolution, multi-arch `:any` stripping, smart `|` alternative fallback, unified local/URL `ingredients.debs` acquisition, and deduplicated `active_debs` tracking.
* **`apprun.py`:** POSIX `/bin/sh` `AppRun` generators (keeping runtime AppImages completely independent of host Python):
  * `bundle_libc: true`: Loader-aware `ld-linux --library-path` `AppRun` with auto-exported `GCONV_PATH`, `GSETTINGS_SCHEMA_DIR`, relocatable `GDK_PIXBUF_MODULE_FILE`, `PYTHONHOME`/`PYTHONPATH`/`PYTHONDONTWRITEBYTECODE=1`, `GI_TYPELIB_PATH`, `LIBHEIF_PLUGIN_PATH`, `#!` script entrypoint detection, `APPIMAGE_DEBUG_LOG`, and custom `env:` exports.
  * `union: true`: Legacy `libunionpreload.so` `AppRun` with modernized `PYTHONPATH` (`usr/lib/python3/dist-packages`), `PYTHONDONTWRITEBYTECODE=1`, and auto-detected `GI_TYPELIB_PATH`.
  * Native `env:` mode: Clean POSIX `/bin/sh` `AppRun` with `LD_LIBRARY_PATH`, auto-detected GI/Python/HEIF/GSettings paths, and custom `env:` exports (no more hex-escaped `printf` one-liners required in new recipes).
* **`appdir.py`:** `.deb` extraction (`dpkg-deb -x` with `ar` + `tar` fallback for `zst`/`xz`/`gz`/`bz2`), clean hicolor icon copying, version-sorted PNG + SVG-to-PNG `.DirIcon` fallback, `fix_desktop_file()` (CRLF stripping, invalid `Version=` removal outside `1.0`–`1.5`, trailing semicolons, `Exec=` basename stripping), GLib schema & MIME compilation, `gdk-pixbuf` `loaders.cache` generation, `glycin` `bwrap` and `python3` `--argv0` shims under `bundle_libc: true`, `delete_blacklisted()`, and world-readable permission normalization (`a+rX`).
* **`packager.py`:** Active-deb version detection, fast in-Python ELF `GLIBC_2.x` scanner, `~/.cache/pydeb2ai` shared `appimagetool` cache, auto `APPIMAGE_EXTRACT_AND_RUN=1` fallback, and `./out/` output handling.
* **`cli.py`:** Structured dual console/file logging (`INFO` to stdout, `DEBUG` to `./pydeb2ai-<recipe>-<timestamp>.log`), version-stamped debug header, `--dry-run`, `--bundle-libc`, `--allow-unknown-keys`, `-v`/`--verbose`, and `-V`/`--version`.

---

## v1.0.0 Verified Debian Trixie & Forky Recipe Patterns (Carried from `pkg2appimage` v16)

1. **`font-manager` (Forky on Trixie, GTK 4):** `bundle_libc: true`, `include_debs` (`glib-networking`, `libpango-*`, `libfontconfig1`), `include_libs` (`libharfbuzz.so.0`, `libpango-*`, `libfontconfig.so.1`), exclude `mesa-libgallium`/`libegl-mesa0`.
2. **`ghostwriter` (Forky on Trixie, Qt6 / KF6 / QtWebEngine):** `bundle_libc: true`, `include_debs: [libstdc++6]`, `include_libs: [libstdc++.so.6, libgcc_s.so.1, libharfbuzz.so.0]`, wrap `QtWebEngineProcess` via bundled `ld-linux`, virtual `libre2-11-absl*` resolved via `Provides:`.
3. **`gthumb` (Forky on Trixie, GTK 3 / `gdk-pixbuf` / `glycin`):** Selective binary `/usr` patching + `cd "$HERE/usr"`, automated `glycin` `bwrap` shim, MIME database compile, and relocatable `loaders.cache`.
4. **`pdfarranger` (Forky on Trixie, Python 3.14 / GTK 3 / GI / `pikepdf`):** `bundle_libc: true`, automated `python3` `ld-linux --argv0` shim for `multiprocessing.spawn`, `gnupg` CLI suite excluded.
5. **`okular` (Forky on Trixie, Qt6 / KF6 / KParts):** `bundle_libc: true`, `QT_PLUGIN_PATH` pointing to bundled `qt6/plugins`, `poppler-data`, `qtsvg6-plugins`, `qt6-image-formats-plugins`.
6. **`qgis` (Trixie + `qgis.org/debian-ltr` 3.44.16, Qt5 / Python 3.13 / GDAL / PROJ):** Native `trixie`, exports `QGIS_PREFIX_PATH`, `GDAL_DATA`, `PROJ_DATA`/`PROJ_LIB`, `QT_PLUGIN_PATH`/`QML2_IMPORT_PATH`, `LIBHEIF_PLUGIN_PATH`; excludes `qttools5-dev-tools`/`libclang1-19`/`libllvm19`/`libz3-4`/`mesa-*`/`gnupg`/`procps` (~338 MB).
7. **`xsane` (Trixie, GTK 2 / SANE / Tesseract 5 OCR):** Patches `usr/bin/xsane` (`/usr` -> `././`) + `cd "$HERE/usr"`, `SANE_CONFIG_DIR="$HERE/etc/sane.d:/etc/sane.d"`, `TESSDATA_PREFIX`, `sane-airscan` + `libsane-hpaio`, `xsane-tesseract` wrapper (+ optional `gocr` symlink).
8. **`pdfbooklet` (Trixie local `.deb` 3.1.7, Python 3.13 / GTK 3 / GI / Poppler):** Drops `union: true` (legacy `libunionpreload.so` misses glibc 2.41 / GLib 2.84 `openat`), relocates quoted `/usr/share` literals in Python sources to `APPDIR`, uses direct `AppRun` with `PYTHONWARNINGS=ignore::SyntaxWarning` (~50 MB).

---

## v1.0.0 Known Caveats
* **`union: true` on modern glibc/GLib:** Legacy `mikix/deb2snap` `preload.c` fails to intercept newer glibc 2.41 / GLib 2.84 file-open syscalls (`openat`/`__open_2`/`statx`) on Debian Trixie. Prefer direct `AppRun` + `APPDIR` path relocation for Python/GTK apps.
* **Host-side services:** System daemons and kernel permissions (`ipp-usb`, SANE udev rules, `/dev/fuse`) remain host responsibilities.

---

## v1.0.1 (Read-Only Local `.deb` Indexing in `--dry-run`)

1. **Read-Only Local `.deb` Indexing in `--dry-run` (`apt.py`, `cli.py`):** `acquire_recipe_debs()` now returns resolved `Path`s pointing directly to the source `.deb` during `--dry-run` (without copying or creating `./<app>/`), and `cli.py` indexes those paths alongside any cached `work_dir/*.deb` files so local-`.deb` recipes like `Pdfbooklet.yml` resolve their full dependency tree during `--dry-run`.

---

## v1.0.2 (Blank-Line Stanza Split Fix)

1. **Fixed Blank-Line Stanza Split in `index_local_deb()` (`apt.py`):** `dpkg-deb -f` output already ends with a trailing newline, so concatenating `\nFilename: ...` inserted an empty line that caused `parse_packages_text()` to split the stanza into two incomplete records and return `None` (`Indexed 0 local .deb package(s)`). `index_local_deb()` now strips blank lines before appending `Filename:`, logs a warning if parsing ever fails, and is covered by an integration test using real `dpkg-deb --build`.

---

## v1.0.3 (Private Library Dir Detection & Output Path Override)

* **Automatic private library directory detection (`apprun.py`):** Added `detect_private_lib_dirs(appdir)` to scan immediate subdirectories of standard `usr/lib*` and `lib*` multiarch bases for package-private shared libraries (`lib*.so` / `lib*.so.*`, e.g. `usr/lib/x86_64-linux-gnu/font-manager`), excluding known plugin/runtime directories (`gstreamer-1.0`, `gio`, `gdk-pixbuf-2.0`, `gconv`, `python3.*`, `qt*`, etc.). Detected directories are automatically appended to `LIB_PATH` / `LD_LIBRARY_PATH` in generated `AppRun` scripts, eliminating `sed` hacks in recipes like `Font-Manager.yml`.
* **Custom AppImage output path/filename (`cli.py`, `recipe.py`, `packager.py`):**
  * Added `-o` / `--output PATH` CLI option and top-level `output:` recipe key (precedence: CLI `-o`/`--output` > recipe `output:` > default `./out/<appimagetool name>`).
  * Supports both explicit file paths (e.g. `-o ./mypath/myAppimageFilename.AppImage`, creating parent directories and renaming any `.zsync` sidecar alongside it) and directory paths (trailing `/` or existing directory).
* **Tests:** Expanded `unittest` suite from 18 to 20 tests covering private library directory detection, `sh -n` validation of injected paths, recipe `output:` parsing, CLI `-o` parsing, and `resolve_output_target()`.

---

## v1.0.4 (Automatic `QtWebEngineProcess` `ld-linux` Shim)

* **Automated `QtWebEngineProcess` shim (`appdir.py`, `cli.py`):** Added `install_qtwebengine_libc_shim(appdir, bundle_libc)` which automatically wraps any bundled `usr/lib/**/QtWebEngineProcess` ELF binary (Qt5 or Qt6) into `QtWebEngineProcess.bin` + a POSIX `/bin/sh` `ld-linux --library-path` shim when `bundle_libc: true` is active. No-op for non-QtWebEngine apps or when already wrapped.
* **Tests:** Expanded `unittest` suite from 20 to 21 tests covering `install_qtwebengine_libc_shim()` (no-op when `bundle_libc=False`, relative `HERE` depth calculation, `sh -n` validation, and idempotency).

---

## v1.0.5 (Cleanup Pass, Documentation & `manual.md`)

* **Filtered duplicate multiarch dirs in `detect_private_lib_dirs()` (`apprun.py`):** Excluded standard `_LIB_SEARCH_BASES` and `*-linux-gnu*` multiarch triplet directories so `usr/lib/x86_64-linux-gnu` is no longer logged or duplicated into `LIB_PATH` / `LD_LIBRARY_PATH`.
* **Documentation:** Added comprehensive `manual.md` covering CLI flags, YAML schema, build lifecycle, `bundle_libc: true`, automatic shims, output path overrides, verified recipe patterns, and troubleshooting; updated `README.md` to v1.0.5.
* **Verified 8-Recipe End-to-End Matrix (Debian 13 Trixie host):** `Pdfbooklet` (49.9M), `Font-Manager` (141.3M), `GhostWriter` (266.7M), `Qgis` (337.4M), `Pdfarranger` (84.1M), `Okular` (192.5M), `Gthumb` (81.0M), and `Xsane` (81.8M) all built cleanly.
* **Tests:** Updated `test_detect_private_lib_dirs_and_apprun_injection` to assert standard multiarch dirs are ignored; all 21 `unittest` cases pass.

---

## v1.0.6 (Commented Example Recipe & Expanded Source Documentation)

* **Commented Example Recipe (`examples/example.yml`):** Added a thoroughly commented reference recipe covering `app`, `lowerapp`, `bundle_libc`, `output`, `env`, `ingredients` (`dist`, `sources`, `packages`, `debs`, `ghreleases`, `include_debs`, `include_libs`, `exclude`), `script` (single-line and `- |` multiline blocks), and `post_script`; referenced in `README.md` and `manual.md`.
* **Expanded Source Comments & Docstrings (`src/pydeb2ai/`):** Added docstrings across `cli.py`, `recipe.py`, `apt.py`, `appdir.py`, `apprun.py`, `debver.py`, and `packager.py` for improved readability and maintainability.
* **Verified 9th Recipe (`Vlc.yml`):** Built and verified `VLC_media_player-3.0.24.glibc2.39-x86_64.AppImage` (94.4M, 235 active `.deb`s) on Debian 13 Trixie.
* **Tests:** Added `test_example_recipe_parses_cleanly` in `tests/test_recipe.py`; all 22 `unittest` cases pass.

---

## v1.0.7 (Script Output Logging, Quoted-Script Warning & `example.yml` Expansion)

* **Captured `script` / `post_script` output (`appdir.py`):** `run_recipe_script()` now captures `stdout`/`stderr` from `bash -ex`, logs all lines at `DEBUG` to the build log, and logs the last 20 lines at `ERROR` on non-zero exit so failing commands are immediately visible in `.log` files.
* **Outer-quote warning (`recipe.py`):** `_as_script_lines()` now emits a `WARNING` when a single-line `script:` or `post_script:` entry is wrapped in matching outer single/double quotes (catching the common YAML-quoting mistake that causes bash exit code `127`).
* **Documentation & Example Recipe:** Expanded `env:` examples in `examples/example.yml` (Qt, WebEngine, `LD_LIBRARY_PATH`, Python, GDAL/PROJ/QGIS, VLC, SANE, Tesseract) and documented the `post_script:` library-symlink pattern for proprietary launchers (such as `ZoomLauncher`) in `manual.md`.
* **Verified 10th Recipe (`Zoom.yml`):** Built and verified `Zoom_Workplace-7.2.5.6661.glibc2.39-x86_64.AppImage` (425.0M, 163 active `.deb`s) on Debian 13 Trixie.
* **Tests:** Added unit tests for `run_recipe_script()` failure logging (`tests/test_appdir.py`) and outer-quoted script warnings (`tests/test_recipe.py`); all 24 `unittest` cases pass.

---

## v1.0.8 (`binpatch: true` `AppRun` Working Directory Fix & Expanded Section 9)

* **`binpatch: true` + native POSIX `AppRun` (`apprun.py`, `cli.py`):** `write_apprun()` and the `render_*_apprun()` templates now accept `binpatch: bool = False`. When `binpatch: true` is set, the generated POSIX `/bin/sh` `AppRun` executes `cd "$HERE/usr"` before `exec` (matching the upstream C `AppRun` behavior) so `././` paths rewritten into ELF binaries resolve inside `$HERE/usr`.
* **Expanded Section 9 in `manual.md`:** Added the two-stage exclusion comparison table (`data/excludedeblist` vs. `data/excludelist`), rationale for maintaining both lists, and the `include_debs:` + `include_libs:` pairing note.
* **Verified Recipes 11 & 12 (`Mupdf.yml`, `Gnome-disk-utility.yml`):** Built and verified `MuPDF-1.25.1+ds1.glibc2.38-x86_64.AppImage` (46.0M, with `mupdf-x11`, `mupdf-gl`, and `mutool` dispatch/symlink support) and `Disks-46.1.glibc2.39-x86_64.AppImage` (33.9M, 106 `.deb`s) on Debian 13 Trixie.
* **Tests:** Added `test_binpatch_apprun_chdirs_to_usr` in `tests/test_apprun.py`; all 25 `unittest` cases pass.

---

## v1.0.9 (`binpatch` `gdk-pixbuf` Auto-Fallback, Logging Polish & Host-Upgrade Guide)

* **`binpatch: true` `gdk-pixbuf` auto-fallback (`apprun.py`):** `render_native_apprun(binpatch=True)` now exports `GDK_PIXBUF_MODULE_FILE` pointing to the host's `loaders.cache` when unset, preventing GTK3 `Could not load a pixbuf` warnings caused by `binpatch` rewriting `/usr` inside `libgdk_pixbuf-2.0.so.0`.
* **Logging improvements (`appdir.py`, `apprun.py`, `apt.py`):**
  * `apply_binpatch()` now counts and logs the exact number of patched files (`Applied binpatch (/usr -> ././) to N file(s)`) and returns the count.
  * `write_apprun()` appends `(binpatch: cd $HERE/usr)` to the native `AppRun` log line when `binpatch=True`.
  * `load_excludedeblist()` logs unmatched (no-op) `include_debs:` entries at `DEBUG` so redundant entries in legacy recipes are easy to spot.
* **Documentation (`manual.md`):** Added *Slimming Down a Recipe After Upgrading the Host (e.g. Trixie → Stable Forky)* under Section 6 with a cross-release vs. native comparison table and migration checklist.
* **Verified Recipe 13 (`DvdStyler.yml`):** Built and verified `DVD_Styler-3.3.glibc2.39-x86_64.AppImage` (170.6M, 348 `.deb`s from Debian Trixie + `deb-multimedia.org`).
* **Tests:** Added unit tests for `apply_binpatch` file count, `render_native_apprun(binpatch=True)` `GDK_PIXBUF_MODULE_FILE` fallback, and no-op `include_debs` debug logging; all 27 `unittest` cases pass.

---

## v1.0.10 (Bundled `verified_yml/` Recipe Collection)

* **Bundled `verified_yml/`:** Added all 13 end-to-end verified recipes organized into `verified_yml/forky_on_trixy/` (5 recipes: `Font-Manager`, `GhostWriter`, `Gthumb`, `Okular`, `Pdfarranger`) and `verified_yml/trixy_on_trixy/` (8 recipes: `DvdStyler`, `Gnome-disk-utility`, `Mupdf`, `Pdfbooklet`, `Qgis`, `Vlc`, `Xsane`, `Zoom`).
* **Tests (`tests/test_recipe.py`):** Added `test_verified_yml_recipes_parse_cleanly` to ensure every bundled recipe under `verified_yml/` parses cleanly with `load_recipe_text()`; all 28 `unittest` cases pass.

---

## v1.0.11 (2026-12-19)
* **Fixed `union: true` source mirror (`src/pydeb2ai/appdir.py`):** Replaced the dead `mikix/deb2snap` `preload.c` URL with a mirror list (`project-portable/libunionpreload` primary, `mikix/deb2snap` fallback) and clearer error reporting when all mirrors fail.
* **Added 2 verified Debian Trixie recipes (`verified_yml/trixy_on_trixy/` — 15 total):**
  * `Hexchat.yml`: Native Trixie GTK2 build using `binpatch: true` and `include_debs: [gtk2-engines-pixbuf, libcairo2]` (replacing legacy two-pass `excludedeblist` edits).
  * `WebHTTrack.yml`: Native Trixie build using `binpatch: true` with portable `xdg-open` browser selection and `wait_for_session` lifecycle fix so the AppImage stays mounted until `htsserver` exits.
* **Tests (`tests/test_appdir.py`, `tests/test_recipe.py`):** Added offline mirror-fallback test for `build_union_preload()` and updated verified recipe count to 15 (29/29 `unittest` cases passing).

---

## v1.0.12 (2026-12-19)
* **Consistent `binpatch: true` native POSIX `AppRun` (`src/pydeb2ai/apprun.py`):** `write_apprun()` now selects the native POSIX `/bin/sh` `AppRun` whenever `binpatch=True` (even without `env:` or private library dirs), ensuring `cd "$HERE/usr"` and the host `GDK_PIXBUF_MODULE_FILE` fallback are always applied.
* **Crisper `.DirIcon` selection (`src/pydeb2ai/appdir.py`):** `ensure_diricon()` now prefers converting a matching `.svg` to a `256x256` PNG when the largest available PNG is smaller than `64x64` (falling back to the PNG if `convert` is unavailable).
* **Logging symmetry & debug header (`src/pydeb2ai/appdir.py`, `src/pydeb2ai/cli.py`):**
  * Added `BINPATCH=%s` to the `Options` line in the build debug header.
  * `delete_blacklisted()` now logs unmatched (no-op) `include_libs:` entries at `DEBUG`, matching `load_excludedeblist()`.
* **Added verified Forky-on-Trixie recipe (`verified_yml/forky_on_trixy/Qpwgraph.yml` — 16 total):** Qt6 + PipeWire `qpwgraph` 1.0.4 with `bundle_libc: true`.
* **Packaging & tests:** Enforced `S_IFREG` Unix file-type bits (`0o100755` on `pydeb2ai`, `0o100644` on other files) in release ZIPs; expanded `unittest` suite to 32/32 passing cases.

---

## v1.0.13 (2026-12-19)
* **Added automatic starter recipe drafter (`src/pydeb2ai/drafter.py`, `src/pydeb2ai/cli.py`):**
  * New CLI flags: `--draft PKG`, `--dist SUITE`, `--host SUITE` (auto-detected from `/etc/os-release`), and repeatable `--source LINE`.
  * Queries official Debian APT `Packages.gz`/`Packages.xz` indexes via `AptIndex`, detects transitional wrappers (e.g. `hardinfo` → `hardinfo2`), walks the transitive dependency graph in memory, and emits a schema-validated starter YAML recipe.
  * Applies verified heuristics for cross-release `bundle_libc: true`, Qt5/Qt6/QtWebEngine `env:` exports, GTK2/GTK3/GTK4/Python3 packages & overrides (filtered against `data/excludedeblist` and `data/excludelist` to avoid no-ops), and Mesa/GnuPG/procps bloat pruning.
  * Logs progress to `stderr` during `--draft` so `stdout` stays clean YAML for piping/redirection (or writes directly to `-o PATH`).
* **Documentation & tests:** Documented `--draft` in `manual.md` and `README.md`; added 5 offline unit tests in `tests/test_drafter.py` (37/37 `unittest` cases passing).

---

## v1.0.14 (2026-12-19)
* **Root `.deb` inspection in `--draft` (`src/pydeb2ai/drafter.py`, `src/pydeb2ai/cli.py`):**
  * Downloads and extracts the resolved root `.deb` into a temporary directory (skip with `--no-inspect`) and scans ELF binaries (`usr/bin/*`) and app-private `.so` modules for hardcoded `/usr/share/` and `/usr/lib/` paths.
  * Automatically emits selective `sed -i 's|/usr|././|g' ...` + `cd "$HERE/usr"` under `bundle_libc: true`, or `binpatch: true` for native recipes.
* **Debug log file for `--draft` (`src/pydeb2ai/cli.py`):** `run_draft()` now writes `./pydeb2ai-draft-<pkg>-<timestamp>.log` by default (honoring `--log` and `--no-log`) with the version/host header, inspection findings, and drafted YAML.
* **SVG `.DirIcon` fallback without ImageMagick (`src/pydeb2ai/appdir.py`):** `ensure_diricon()` now falls back from `convert` to `rsvg-convert -w 256 -h 256`, and finally copies `<icon_name>.svg` directly to the AppDir root when no PNG converter is installed.
* **Added verified Forky-on-Trixie recipe #17 (`verified_yml/forky_on_trixy/Hardinfo2.yml`):** `hardinfo2` 2.3.1 with `bundle_libc: true` and selective `/usr` relocation.
* **Tests:** Added unit tests for SVG `.DirIcon` fallbacks (`tests/test_appdir.py`) and root `.deb` inspection (`tests/test_drafter.py`); all 39/39 `unittest` cases pass.

---

## v1.0.15 (2026-12-20)
* **Auto-exclude `pkexec` and `polkitd` in `--draft` (`src/pydeb2ai/drafter.py`):**
  * Automatically adds `pkexec` and `polkitd` to `exclude:` when present in the transitive dependency tree (since setuid bits are stripped inside SquashFS AppImages, avoiding unnecessary PAM/polkitd bundling).
  * Emits a `# Note` header hint advising users to launch `pkexec`-dependent AppImages with `sudo -E` when root privileges are required.
* **Added 4 verified Trixie-on-Trixie recipes (21 total — 14 Trixie-on-Trixie, 7 Forky-on-Trixie):**
  * `verified_yml/trixy_on_trixy/Bluefish.yml` (`bluefish` 2.2.17, zero-edit `--draft` build)
  * `verified_yml/trixy_on_trixy/Sigil.yml` (`sigil` 2.4.2, Qt6 + QtWebEngine + Python plugin runner verified, zero-edit `--draft` build)
  * `verified_yml/trixy_on_trixy/Mumble.yml` (`mumble` 1.5.735, Qt5 + positional audio plugins, zero-edit `--draft` build)
  * `verified_yml/trixy_on_trixy/Grub-customizer.yml` (`grub-customizer` 5.2.5, GTK3 + `pkexec`/`polkitd` excluded, verified with `sudo -E`)
* **Tests:** Added unit test for `pkexec`/`polkitd` auto-exclusion and `sudo -E` note in `tests/test_drafter.py` and updated `tests/test_recipe.py` to validate all 21 `verified_yml/` recipes (**40/40** `unittest` cases passing).

---

## v1.0.16 (2026-12-20)
* **Prefixed `.desktop` matching & fallback root copy (`src/pydeb2ai/appdir.py`):**
  * `copy_desktop_files()` now falls back to matching `<lowerapp>-*.desktop` (e.g. `uget-gtk.desktop` for `app: uget`) when no `*<lowerapp>.desktop` file exists.
  * `normalize_and_validate_desktop()` now copies any fallback `.desktop` file found under `usr/share/applications/` into the AppDir root so `appimagetool` never aborts with `Desktop file not found`.
* **Captured `appimagetool` output in debug logs (`src/pydeb2ai/packager.py`):** `build_type2_appimage()` now captures `appimagetool` stdout/stderr and logs it at `ERROR` on failure (and `DEBUG` on success).
* **Added 2 verified recipes (23 total — 15 Trixie-on-Trixie, 8 Forky-on-Trixie):**
  * `verified_yml/trixy_on_trixy/Qdirstat.yml` (`qdirstat` 1.9, Qt5, zero-edit `--draft` build)
  * `verified_yml/forky_on_trixy/Uget.yml` (`uget` 2.2.3, Forky-on-Trixie GTK3 + `bundle_libc: true` + selective `/usr` relocation, zero-edit `--draft` build)
* **Tests:** Added unit test for prefixed `.desktop` matching and fallback root copy in `tests/test_appdir.py` and updated `tests/test_recipe.py` to validate all 23 `verified_yml/` recipes (**41/41** `unittest` cases passing).

---

## v1.0.17 (2026-12-20)
* **Preserve `gstreamer-1.0/` plugin directory (`src/pydeb2ai/appdir.py`):** `flatten_aux_lib_dirs()` no longer flattens `usr/lib/x86_64-linux-gnu/gstreamer-1.0/` into `usr/lib/x86_64-linux-gnu/`. Keeping GStreamer plugins in their own directory allows `GST_PLUGIN_SYSTEM_PATH_1_0` to point cleanly at `$HERE/usr/lib/x86_64-linux-gnu/gstreamer-1.0` without `gst-plugin-scanner` scanning unrelated `.so` files (e.g., `libao`/`libcaca` plugins).
* **Added 1 verified Trixie-on-Trixie recipe (24 total — 16 Trixie-on-Trixie, 8 Forky-on-Trixie):**
  * `verified_yml/trixy_on_trixy/Brasero.yml` (`brasero` 3.12.3, native Trixie with `cdrdao`, `dvd+rw-tools`, `vcdimager`, `gstreamer1.0-plugins-base`, and `gstreamer1.0-plugins-good` including `rganalysis`/`rgvolume`).
* **Tests:** Added `test_flatten_aux_lib_dirs_preserves_gstreamer` in `tests/test_appdir.py` and updated `tests/test_recipe.py` to validate all 24 `verified_yml/` recipes (**42/42** `unittest` cases passing).

---

## v1.0.18 (2026-12-20)
* **Live `mksquashfs` progress bar & compact `appimagetool` logs (`src/pydeb2ai/packager.py`):** Added `_run_appimagetool()` using a `pty` on interactive TTYs so `mksquashfs` renders its live in-place progress bar in the terminal while still capturing full output for the log file. Added `_filter_appimagetool_debug_lines()` to collapse `\r` progress frames and strip verbose `curl -v` TLS/HTTP handshake lines on successful builds (full unfiltered output is still logged at `ERROR` level on failure).
* **Cross-release `glibc` mismatch safety warning (`src/pydeb2ai/packager.py`, `src/pydeb2ai/cli.py`):** Added `parse_host_glibc_version()` and `warn_if_glibc_mismatch()`. When `bundle_libc: false` and the AppDir requires a newer `GLIBC_2.x` symbol than the host, `pydeb2ai` now emits a clear build-time `WARNING` recommending `bundle_libc: true`.
* **Strip relative `Icon=` extensions before desktop validation (`src/pydeb2ai/appdir.py`):** `fix_desktop_file()` now removes `.png`/`.svgz`/`.svg`/`.xpm` suffixes from relative `Icon=` keys before running `desktop-file-validate`, preventing future-fatal validation errors on third-party `/opt` `.deb`s (such as `Weasis`).
* **Try `Packages.xz` before `Packages.gz` (`src/pydeb2ai/apt.py`):** Reordered `AptIndex.fetch_index_dir()` candidates to `Packages.xz` -> `Packages.gz` -> `Packages`, eliminating 12–16 noisy HTTP 404 round-trips per build against Debian `security`, `updates`, and `backports`.
* **GStreamer plugin awareness in `--draft` (`src/pydeb2ai/drafter.py`):** When a drafted package depends on `gstreamer1.0-plugins-*`, `--draft` now automatically adds those packages to `packages:` and `include_debs:` and emits `GST_PLUGIN_SYSTEM_PATH_1_0`, `GST_PLUGIN_SCANNER_1_0`, and `GST_REGISTRY_1_0` under `env:`.
* **Added 3 verified recipes (27 total — 18 Trixie-on-Trixie, 9 Forky-on-Trixie):**
  * `verified_yml/forky_on_trixy/Htmldoc.yml` (`htmldoc` 1.9.25, `bundle_libc: true`, GUI + built-in Help viewer + CLI)
  * `verified_yml/trixy_on_trixy/Grsync.yml` (`grsync` 1.3.1, native Trixie, `binpatch: true`)
  * `verified_yml/trixy_on_trixy/Weasis.yml` (`weasis` 4.8.1, local `.deb` + `/opt` relocation)
* **Docs & Tests:** Updated `README.md`, `manual.md`, `examples/example.yml`, and added unit tests covering `Icon=` extension stripping, `glibc` mismatch warnings, `appimagetool` log filtering, GStreamer `--draft` output, and all 27 `verified_yml/` recipes (**45/45** `unittest` cases passing).

---

## v1.0.19 (2026-12-20)
* **Fix live `mksquashfs` progress bar PTY window size (`src/pydeb2ai/packager.py`):** Set `TIOCSWINSZ` on `slave_fd` via `fcntl.ioctl()` using `shutil.get_terminal_size(fallback=(80, 24))` right after `pty.openpty()` in `_run_appimagetool()`. Previously, `pty.openpty()` defaulted to `0x0` columns, causing `mksquashfs` to suppress its progress bar.
* **Cross-release GTK4 Wayland ABI override in `--draft` (`src/pydeb2ai/drafter.py`):** When `bundle_libc: true` and `has_gtk4` is detected, `--draft` now automatically adds `libwayland-client.so.0` to `include_libs:` so GTK 4.24+ builds (e.g. Debian Forky / Ubuntu Stonking) do not fail with `undefined symbol: wl_fixes_interface` against older host `libwayland-client.so.0`.
* **Added 1 verified Ubuntu cross-release recipe (28 total — 18 Trixie-on-Trixie, 9 Forky-on-Trixie, 1 Stonking-on-Trixie):**
  * `verified_yml/stonking_on_trixy/Geeqie-stonking.yml` (`geeqie` 3.1 from Ubuntu 26.10 Stonking Stingray, `glibc 2.44`, GTK 4.24.1, `bundle_libc: true`, `libwayland-client.so.0` override).
* **Docs & Tests:** Updated `README.md`, `manual.md`, `examples/example.yml`, `tests/test_recipe.py` (28 verified recipes), and added a unit test in `tests/test_drafter.py` verifying `libwayland-client.so.0` inclusion for cross-release GTK4 drafts.

---

## v1.0.20 (2026-12-20)
* **Ubuntu suite support in `--draft` (`src/pydeb2ai/drafter.py`, `src/pydeb2ai/cli.py`):** Added `UBUNTU_SUITE_RANK` (`focal`, `jammy`, `noble`, `oracular`, `plucky`, `questing`, `resolute`, `stonking`) to `drafter.py`. Updated `needs_bundle_libc()` to compare Ubuntu suites when both host and target are Ubuntu and automatically enable `bundle_libc: true` for cross-distro builds (e.g. Ubuntu `stonking` on Debian `trixie`). Updated `default_sources_for_dist()` to emit Ubuntu `archive.ubuntu.com` / `security.ubuntu.com` lines for `amd64`/`i386` (and `ports.ubuntu.com/ubuntu-ports` for `arm64`/`armhf`).
* **Added 1 verified Ubuntu Stonking recipe (29 total — 18 Trixie-on-Trixie, 9 Forky-on-Trixie, 2 Stonking-on-Trixie):**
  * `verified_yml/stonking_on_trixy/Pdfarranger-stonking.yml` (`pdfarranger` 1.13.0, Python 3.14 `--argv0` shim, `glycin` `bwrap` shim, `glibc 2.44`, `libwayland-client.so.0` override, trimmed no-op `include_debs`).
* **Docs & Tests:** Updated `README.md`, `manual.md`, `examples/example.yml`, `tests/test_recipe.py` (29 verified recipes), and added unit tests in `tests/test_drafter.py` covering Ubuntu suite ranking, cross-distro `bundle_libc` detection, and Ubuntu `amd64`/`arm64` APT source generation.

---

## v1.0.21 (2026-12-20)
* **Optional `uruntime` / DwarFS packaging backend (`src/pydeb2ai/packager.py`, `src/pydeb2ai/recipe.py`, `src/pydeb2ai/cli.py`):**
  * Added `--runtime {appimagetool,uruntime}` and `--dwarfs` CLI flags plus the validated top-level YAML `runtime:` key (default `appimagetool`).
  * Added `ensure_uruntime_tools()`, `_extract_desktop_app_name()`, and `build_uruntime_dwarfs_appimage()` to download/cache `uruntime-appimage-dwarfs-<arch>` and `uruntime-appimage-dwarfs-lite-<arch>` from `VHSgunzo/uruntime`, pack AppDirs with embedded `mkdwarfs` (`zstd:level=19 -S20 -B9`), embed optional `updateinformation:` via `--appimage-addupdinfo`, and stream live progress on TTY.
* **FUSE 3 & Runtime Documentation (`README.md`, `manual.md`, `examples/example.yml`):** Documented that default `appimagetool` AppImages use `type2-runtime` with native `fuse3` (no legacy `libfuse2` required) and `--appimage-extract-and-run` fallback, while `--runtime uruntime` / `--dwarfs` provides DwarFS compression and automatic FUSE-less extraction fallback.
* **Tests:** Added unit tests in `tests/test_recipe.py` and `tests/test_appdir.py` verifying `runtime:` YAML validation, CLI `--runtime`/`--dwarfs` parsing, `.desktop` AppName extraction, and `uruntime --appimage-mkdwarfs` packaging orchestration.

---

## v1.0.22 (2026-12-20)
* **DwarFS `mkdwarfs` live progress bar & ANSI log compaction (`src/pydeb2ai/packager.py`):**
  * Extended `_PROGRESS_RE` to match `mkdwarfs`'s `====... NN%` progress lines and stripped ANSI escape sequences in `_run_appimagetool()` before writing to stdout.
  * Updated `_filter_appimagetool_debug_lines()` to strip ANSI sequences and collapse repeated `mkdwarfs` TUI frames in debug logs while preserving milestone lines.
* **Recipe polish:** Added `hunspell-en-us` to `verified_yml/trixy_on_trixy/Sigil.yml` to avoid the startup `en_US` dictionary warning.

---

## v1.0.23 (2026-12-20)
* **Real-time `mkdwarfs` progress bar & cleaner DwarFS debug logs (`src/pydeb2ai/packager.py`):** Fixed `_PROGRESS_RE` to match spaced `=   = NN% |` `mkdwarfs` progress lines (previously it only matched the filled `100%` bar), and filtered `mkdwarfs` per-tick `dirs,`, `scanning:`, `writing:`, `waiting for block compression`, and per-file speed lines from successful debug logs.
* **Example recipe (`examples/example.yml`):** Added a commented `runtime: uruntime` section documenting `appimagetool` vs `uruntime` (DwarFS).

---

## v1.0.24 (2026-12-21)
* **Auto-prefix non-standard `.desktop` groups (`src/pydeb2ai/appdir.py`):** Updated `fix_desktop_file()` to automatically prefix non-standard custom group headers (anything other than `[Desktop Entry]`, `[Desktop Action ...]`, or `[X-...]`, such as legacy Unity `[Mini Shortcut Group]` in SMPlayer) with `X-` so `desktop-file-validate` succeeds automatically.
* **Fixed 70-character progress bar (`src/pydeb2ai/packager.py`):** Added `_format_fixed_progress_bar(raw_line, width=70)` so both `mksquashfs` and `mkdwarfs` render a uniform 70-character `[===...   ] 100%` progress bar in-place regardless of terminal width.
* **Broader cross-release ABI heuristics in `--draft` (`src/pydeb2ai/drafter.py`):** Under `bundle_libc: true`, `--draft` now auto-adds `libwayland-client.so.0` whenever `libwayland-client0` is in the dependency tree (covering `mpv` and non-GTK4 apps) and auto-adds `libfontconfig1` / `libfontconfig.so.1` whenever `libfontconfig1` is in the dependency tree (preventing `FcConfigSetDefaultSubstitute` errors in `libass`).
* **Added 1 verified Forky-on-Trixie recipe (30 total — 18 Trixie-on-Trixie, 10 Forky-on-Trixie, 2 Stonking-on-Trixie):** `verified_yml/forky_on_trixy/Smplayer-forky.yml` (`smplayer` 25.6.0 + `mpv` 0.42.0, `bundle_libc: true`, DwarFS verified).
* **Comments & Tests:** Added inline explanatory comments in `appdir.py`, `packager.py`, and `drafter.py`; updated `tests/test_recipe.py` (30 verified recipes) and added unit tests in `tests/test_appdir.py` for non-standard `.desktop` group prefixing and exact 70-char progress bar rendering.

---

## v1.0.25 (2026-12-21)
* **Recipe backslash continuation audit & fix (`verified_yml/forky_on_trixy/Smplayer-forky.yml`):** Audited all 31 YAML recipes (`verified_yml/` + `examples/example.yml`) for accidentally collapsed `\` line continuations and restored literal `\` continuations in `Smplayer-forky.yml`'s `mpv` wrapper `exec` block.
* **Declarative helper-binary wrapping (`wrap_bins:` in `recipe.py`, `appdir.py`, `cli.py`):**
  * Added validated top-level YAML key `wrap_bins:` accepting bare binary names or AppDir-relative paths.
  * Implemented `install_wrap_bins_shims()` in `src/pydeb2ai/appdir.py` to move ELF helpers to `<name>.bin` and emit POSIX `/bin/sh` `ld-linux --library-path --argv0 "$0"` wrappers (automatically including detected private library directories) under `bundle_libc: true`, while safely skipping symlinks, non-ELF scripts, and already-wrapped binaries.
* **Build timing summary (`src/pydeb2ai/cli.py`):** Added `time.monotonic()` phase timing (`APT`, `extract`, `prepare`, `package [runtime]`, and `total`) printed on build completion, `--dry-run`, `--draft`, and failure logs via `_format_duration()`.
* **Code documentation pass (`debver.py`, `recipe.py`, `apt.py`, `apprun.py`, `cli.py`):** Added comprehensive inline comments explaining Debian Policy §5.6.12 version comparison, zero-dependency YAML parsing, deb822 indexing/resolution, AppRun runtime setup, and build pipeline stage ordering (also fixed a stale docstring on `debver._cmp_part.normalize`).
* **Docs & Tests (`README.md`, `manual.md`, `examples/example.yml`, `tests/test_recipe.py`, `tests/test_appdir.py`):** Documented `wrap_bins:` and build timing summaries, and added unit tests for `wrap_bins:` YAML parsing, `install_wrap_bins_shims()` (including `/bin/sh -n` validation), `_format_duration()`, and automated YAML continuation hygiene across all `verified_yml/` recipes.

---

## v1.0.26 (2026-12-21)
* **Full code review & rationalization pass (all modules under `src/pydeb2ai/`):** Reviewed every module for bugs, duplication and missing documentation; behavior of all 30 verified recipes + `examples/example.yml` is unchanged (parsed output verified identical before/after).
* **Recipe parser (`recipe.py`):**
  * Added one-line YAML flow sequences (`wrap_bins: [mpv, ffmpeg]`, `exclude: []`). Previously `[mpv]` was kept as the literal string `"[mpv]"`, so the `wrap_bins: [mpv]` syntax documented in `Smplayer-forky.yml` silently wrapped nothing.
  * Double-quoted scalars now decode escapes in a single pass (`\"`, `\\`, `\n`, `\t`, ...); the old chained `replace()` mis-decoded `\\"` sequences. Unknown escapes such as `\$` are preserved.
  * `env:` keys are validated as POSIX shell identifiers (a key like `MY-VAR` previously produced an AppRun that failed at startup).
  * A mapping under a list-valued key (e.g. `packages:` followed by `foo: bar`) is now a `RecipeError` with its line number instead of silently becoming a `"{...}"` string.
* **AppRun & loader shims (`apprun.py`, `appdir.py`):**
  * New single source of truth `BUNDLED_LIB_DIRS` / `bundled_lib_path()` and a shared `render_ld_shim()` template replace six hand-copied `LIB_PATH` strings (libc AppRun, glycin `bwrap`, `python3`, `QtWebEngineProcess`, `wrap_bins:`, build-time `gdk-pixbuf-query-loaders`).
  * `python3`, `QtWebEngineProcess` and glycin `bwrap` shims now also receive detected private library dirs (previously only AppRun and `wrap_bins:` did), and every shim exits with code 127 and a clear message when the bundled `ld-linux` is missing.
  * Union AppRun no longer leaves empty entries in `LD_LIBRARY_PATH`, `QT_PLUGIN_PATH`, `PERLLIB` and `GSETTINGS_SCHEMA_DIR` when the host variable is unset (an empty `LD_LIBRARY_PATH` entry means "current directory", a library-hijack risk), and keeps the default `/usr/local/share:/usr/share` in `XDG_DATA_DIRS`. The libc/native AppRuns no longer append a trailing `:` to `GSETTINGS_SCHEMA_DIR`.
  * The bundle_libc AppRun removes stale `appimage-pixbuf-loaders-<PID>.cache` copies whose PID is no longer alive (they previously accumulated one per launch) and also honors `aarch64` `gconv` dirs.
  * Shared POSIX fragments (`_SH_GSETTINGS`, `_SH_PYTHON`, `_SH_GI_TYPELIB`, `_SH_LIBHEIF`, `_SH_PARSE_EXEC`) replace duplicated blocks across the three AppRun renderers; `write_apprun()` collapsed to a single write path.
* **AppDir helpers (`appdir.py`):**
  * `copy_hicolor_icons()` walks the AppDir once instead of once per size, matches sizes as whole numbers (a 1024px icon no longer lands in `24x24/`, `x86_64` paths no longer match `64`), and no longer creates empty `hicolor/<size>` dirs. `get_initial_icon()` uses the same matching.
  * `extract_deb()` ar+tar fallback also accepts uncompressed `data.tar` and `data.tar.lzma`.
  * `delete_blacklisted()` warns instead of crashing when `data/excludelist` is missing, and checks file names before computing relative paths.
  * `install_wrap_bins_shims()` now warns when `wrap_bins:` is set without `bundle_libc: true` instead of silently doing nothing.
  * Icon-extension stripping shared via `_strip_icon_extension()`; `strip_desktop_icon_extensions()` only rewrites files that changed.
* **APT (`apt.py`):**
  * `ghreleases:` now queries the GitHub REST API (newest release with an amd64 `.deb`) and falls back to the HTML page; the HTML `/releases` page lazy-loads assets, so the old scraper usually found nothing.
  * PPAs expand to `https://ppa.launchpadcontent.net` instead of plain-HTTP `ppa.launchpad.net`.
  * `_http_get_bytes()` also tolerates `ConnectionResetError` / `http.client.IncompleteRead` (treated like a missing index instead of aborting).
  * New shared `read_list_file()` used by `excludedeblist`, `excludelist` and `--draft` filters; relation-field cleanup centralized in `_clean_relation_token()`.
* **Packaging (`packager.py`):** `detect_glibc_needed()` memory-maps ELF files instead of reading 100+ MB libraries into RAM; appimagetool packaging ignores stale `*.AppImage` files left in the work dir by earlier builds (previously they were moved to the output, possibly onto the `-o` file); duplicated glibc-label and error-logging code factored into `_versioned_label()`, `_raise_tool_failure()`, `_log_tool_output()`; container detection also checks `/.dockerenv` and `/run/.containerenv`.
* **CLI (`cli.py`):** Shared `_resolve_logfile()` / `_log_header()` / `_cache_dir()` helpers for build and `--draft`; unsupported `--arch` values now log a clean error instead of a traceback; empty `XDG_CACHE_HOME` treated as unset; single dry-run summary path; `--draft -o` reuses `resolve_output_target()`; warns when `binpatch: true` is combined with `bundle_libc: true`.
* **Drafter / debver:** `drafter.py` imports cleaned up, Qt6 SVG plugin condition simplified (identical result), shared list loader; `debver._char_order()` restricts "letters" to ASCII per Policy.
* **Docs & Tests:** Updated `README.md`, `manual.md` and `examples/example.yml`; added 21 regression tests (77 total), including runtime execution of AppRun and shims against a fake `ld-linux`.

---

## v1.0.27 (2026-12-21)
* **Recipe boilerplate folded into core (`recipe.py`, `appdir.py`, `apprun.py`, `cli.py`):** Three new top-level keys replace the `script:` lines most verified recipes carried (requested after the v1.0.26 Smplayer-forky DwarFS test build, which completed with zero warnings):
  * `prune_docs: true` deletes `usr/share/{doc,man,info,lintian,bug}` right after extraction (`prune_doc_dirs()`), replacing the `rm -rf usr/share/doc ...` line found in 23 of the 30 recipes. Opt-in rather than default because `Htmldoc.yml` deliberately keeps `usr/share/doc` (htmldoc's built-in help lives there), and 6 recipes never pruned at all.
  * `binpatch_files: [paths/globs]` relocates `/usr` -> `././` only in the listed app binaries/modules (`apply_binpatch_files()`, sharing `_binpatch_bytes()` with global `binpatch:`; `/usr/bin/env` is preserved). It is safe with `bundle_libc: true`, refuses paths outside the AppDir, and fails the build when a pattern matches nothing so typos cannot ship a broken app.
  * `chdir_usr: true` makes every AppRun mode `cd "$HERE/usr"` (implied by `binpatch:` and `binpatch_files:`). Together with `binpatch_files:` it replaces the `sed -i 's|/usr|././|g' ...` + `sed -i '/^EXEC_LINE=/i cd "$HERE/usr"' ./AppRun` pair, so recipes no longer patch the generated AppRun.
* **AppRun `cd "$HERE/usr"` improvements (`apprun.py`, `_sh_chdir_usr()`):** Before changing directory, relative arguments that name existing files (`app ./video.mkv`) and a relative `APPIMAGE_DEBUG_LOG` are turned into absolute paths. Options (`-x`, `--flag=value`) and non-existent names pass through unchanged. In the bundle_libc AppRun the `cd` now also applies to `APPIMAGE_DEBUG_LOG` traced launches (previously only the untraced exec path changed directory under `binpatch: true`). A recipe with only `chdir_usr:`/`binpatch_files:` (no `env:`) gets the generated native script instead of the upstream AppRun binary.
* **Build order fix (`cli.py`):** `flatten_aux_lib_dirs()` now runs before `write_apprun()`, so AppRun no longer lists the already-flattened `usr/lib/x86_64-linux-gnu/pulseaudio` dir in its library path (seen in the Smplayer-forky build log).
* **`--draft` (`drafter.py`):** Emits `prune_docs: true` and, for cross-release apps with hardcoded `/usr` paths, a `binpatch_files:` list instead of `rm`/`sed` script lines; the drafted recipe has no `script:` block unless needed.
* **Verified recipes migrated (24 files):** `rm -rf usr/share/doc ...` -> `prune_docs: true` (22 recipes), and relocation `sed` + AppRun `sed` -> `binpatch_files:` (Gthumb, Hardinfo2, Smplayer-forky, Uget, Xsane). A programmatic check confirmed each migrated recipe equals its original minus exactly the folded lines (ingredients, env and remaining script unchanged). `Htmldoc.yml` keeps its explicit prune line. Only difference from the old `sed`: `/usr/bin/env` strings inside the patched binaries are now preserved.
* **Docs & Tests:** Updated `README.md`, `manual.md` (schema table, build lifecycle, bundle_libc pairing rules) and `examples/example.yml`; added 9 tests (86 total), including runtime checks of the AppRun `cd` with relative arguments and a relative debug log, and a guard that verified recipes no longer use the old boilerplate.

---

## v1.0.28 (2026-12-21)
* **Test coverage (requested after the v1.0.27 Smplayer-forky and Xsane test builds, both zero warnings):** 16 new tests (102 total); line coverage of `src/pydeb2ai` rose from 69% to 81% (`cli.py` 18% -> 69%, `apt.py` 72% -> 83%, `appdir.py` 73% -> 84%, `packager.py` 64% -> 69%). Coverage was measured in the dev sandbox only; `coverage` is not a project dependency.
  * New `tests/test_pipeline.py`: offline end-to-end build. A synthetic `.deb` built with `dpkg-deb --root-owner-group` runs through `cli.main()` with only `build_type2_appimage()` mocked, checking the order-sensitive result (AppRun contents and `cd "$HERE/usr"`, `prune_docs`, `binpatch_files`, `wrap_bins` shim, `env:`, `script:`/`post_script:`), that a rebuild starts from a clean AppDir, that `--dry-run` writes nothing, that a failing `script:` aborts before packaging, that invalid recipes report a line number, and `--version`.
  * `tests/test_apt.py`: `fetch_index_dir()` prefers `Packages.xz`, falls back to `.gz` and plain on missing or corrupt downloads and returns 0 when nothing exists; `update_from_sources()` builds `dists/<dist>/<comp>/binary-<arch>` URLs, handles flat repos (`deb URL /`), `[options]`, comments and `deb-src`.
  * `tests/test_appdir.py`: runs the glycin `bwrap` shim against a fake loader (path mapping into the AppDir, private lib dirs, refusal without a loader, idempotent install); `get_initial_icon()` preference (256 > 512 > ... > pixmaps); native `generate_pixbuf_cache()` with a fake `gdk-pixbuf-query-loaders` (relative module dir, existing cache untouched); `-o` output renaming also renames the `.zsync`; `-u` update info passed to appimagetool; tool failures log the tool output and raise; uruntime `--appimage-addupdinfo` with `TARGET_APPIMAGE`, where a failure only warns.
* **Bugfix found by the new tests (`cli.py`):** `_setup_logging()` dropped the previous run's log handlers without closing them, leaking an open log file per build when `main()` runs more than once in a process (seen as `ResourceWarning: unclosed file`). Handlers are now removed and closed.
* **Docs:** Updated `README.md`, `manual.md` (test-suite section) and `examples/example.yml` version strings.

---

## v1.0.29 (2026-12-21)
* **New verified recipe: `verified_yml/resolute_on_trixy/Gthumb-resolute.yml`** (31 total). gthumb 4.0.4 (GTK4) from `ppa:ubuntuhandbook1/gthumb` on Ubuntu 26.04 "resolute", run on Debian trixie with `bundle_libc: true`. The first `--draft` build showed three problems:
  1. Video failed: gthumb's own `libexec/gthumb/video-thumbnailer` ran with the host loader (`libexiv2.so.28: cannot open shared object file`).
  2. GStreamer's `gst-plugin-scanner` loaded trixie's libgstreamer 1.26 (`undefined symbol: gst_state_get_name` in every bundled 1.28 plugin), and no playback plugins were bundled at all (gthumb only Recommends them).
  3. Under the elementary-xfce-dark icon theme, several icons were blank (Home, Documents, Downloads, Public, Videos, Back/Forward/Up).

  Fixing (1) and (2) in the recipe gave a working build with video, and both are now folded into the core below, so the verified recipe only adds `wrap_bins:` for the helper and the plugin packages. (3) is not a packaging problem (see the known limitation below).
* **Bundled GStreamer automation (`appdir.py`, `cli.py`):** Under `bundle_libc`, when the AppDir bundles GStreamer plugins:
  * `gstreamer_env_defaults()` makes AppRun set `GST_PLUGIN_SYSTEM_PATH_1_0`, `GST_PLUGIN_SCANNER_1_0` and a per-app `GST_REGISTRY_1_0`; a recipe's own `env:` values win.
  * `install_gst_plugin_scanner_shim()` wraps `gst-plugin-scanner` with the bundled ld-linux, reusing the `wrap_bins:` machinery, so a recipe that also lists it is not wrapped twice.
* **`--draft` (`drafter.py`):**
  * Under `bundle_libc`, ELF programs in the root package's `usr/libexec/` (glycin loaders excluded, which have their own shim) are emitted as `wrap_bins:`.
  * Cross-release GUI apps that link `libgstreamer*` directly but depend on no `gstreamer1.0-plugins-*` get `gstreamer1.0-plugins-base`, `-good`, `-libav`, `-gl` and `-pulseaudio` (plus `-gtk4` or `-gtk3`), filtered to what the index has, with `include_debs:` for the excluded ones and a note in the draft header.
  * The `GST_*` `env:` block is now only emitted for native recipes, since `bundle_libc` builds set it themselves.

  With these changes, `--draft gthumb --dist resolute` with the PPA source produces the verified recipe.
* **Known limitation: GTK 4.20+ symbolic icons with elementary-xfce:** `GTK_DEBUG=icontheme` showed GTK 4.22 drawing symbolic SVGs with its own renderer. It rejects many files (`Failed to convert ... to node`), but those still display; the blank icons are ones that convert without an error, from elementary-xfce 0.21. With the Adwaita theme every icon shows, and no glycin/`bwrap`/library error appeared, so this is a GTK 4.22 + theme incompatibility, not packaging. A hicolor fallback linking the bundled Adwaita symbolic icons was tried in this release and removed: the theme already has these icon names, so GTK never reaches hicolor for them.
* **Docs & Tests:** Updated `README.md`, `manual.md` (build lifecycle, bundle_libc helpers, pairing rules, `--draft` PPA example, new recipe pattern D) and `examples/example.yml`. Added 8 tests (110 total), including an end-to-end pipeline check that a bundled plugin and scanner produce the GST_* AppRun settings and a wrapped scanner, and that a recipe's own `GST_*` values win.

---

## v1.0.30 (2026-12-21)
* **Mesa exclusions in all verified recipes:** A full check of `main` after v1.0.29 found 6 of the 31 verified recipes not excluding all three host-GPU-stack packages the project rule requires (`mesa-libgallium`, `libegl-mesa0`, `libglx-mesa0`):
  * `Font-Manager.yml` (forky, `bundle_libc`, GTK4) lacked `libglx-mesa0`, so it could bundle Forky's GLX Mesa driver instead of using the host's.
  * `Htmldoc.yml`, `Hexchat.yml`, `Pdfbooklet.yml`, `Weasis.yml` and `WebHTTrack.yml` had none of them.

  All six now list the missing packages; the change only adds lines. An exclusion is a no-op when a package isn't pulled in, so builds that never bundled Mesa are unchanged.
* **Guard test (`tests/test_recipe.py`):** Every recipe under `verified_yml/` must exclude all three Mesa packages, so the rule can't regress (111 tests).

---

## v1.0.31 (2026-12-21)
* **New verified recipe: `verified_yml/resolute_on_trixy/Kate-resolute.yml`** (32 total). Kate 25.12.3 (Qt6/KF6) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`. The `--draft` recipe built and ran on the first try; the only manual addition is `sonnet6-plugins`.
* **Spell checking for KDE apps (`drafter.py`):** Kate logged `kf.sonnet.core: Sonnet: No speller backends available!` because Sonnet's hunspell/aspell backends live in a separate package that apps only recommend. `--draft` now adds `sonnet6-plugins` when `libkf6sonnetcore6` is in the dependency tree (`sonnet-plugins` for KF5's `libkf5sonnetcore5`). The plugins read the host's dictionaries (`/usr/share/hunspell`).
* **setuid/setgid bits cleared (`appdir.py`, `normalize_permissions()`):** The Kate build pulled PAM in through polkit, and appimagetool warned about `usr/sbin/unix_chkpwd` and `pam_extrausers_chkpwd` (mode 2755). AppImages are mounted `nosuid`, so these bits never grant privileges, and appimagetool says the warning may become a build error. Permission normalization, the last step before packaging, now clears them and logs which files changed.
* **Known harmless message:** `qt.qpa.services: Failed to register with host portal ... Connection already associated with an application ID` comes from Qt registering its app ID with xdg-desktop-portal on a connection that already has one; it has no visible effect.
* **Docs & Tests:** Updated `README.md`, `manual.md` and `examples/example.yml`; added 3 tests (114 total).

---

## v1.0.32 (2026-12-21)
* **New verified recipe: `verified_yml/resolute_on_trixy/Foliate-resolute.yml`** (33 total). Foliate 3.3.0, an e-book reader written in gjs (GNOME JavaScript) on GTK4, libadwaita and WebKitGTK 6.0, from Ubuntu 26.04 "resolute" on Debian trixie with `bundle_libc: true`. Chosen as a stress test: nothing verified before used gjs or WebKitGTK. Four build-and-run rounds found four core problems; with them fixed, the recipe is exactly what `--draft` writes, and the user confirmed EPUBs open and render, with working table of contents and page turning.
* **AppRun: shebang options and ELF interpreters (`apprun.py`):** Foliate's launcher is `#!/usr/bin/gjs -m`. The `bundle_libc` AppRun dropped `-m` (gjs then cannot load ES modules) and ran the bundled `gjs` directly on the host glibc; only the `python3` shim went through the bundled loader. AppRun now keeps the options after the interpreter (also after `env -S`) and starts ELF interpreters through `ld-linux --library-path`.
* **Private typelib dirs on `GI_TYPELIB_PATH` (`apprun.py`):** gjs keeps `GjsPrivate-1.0.typelib` in `usr/lib/<triplet>/gjs/girepository-1.0` and only looks at its compiled-in `/usr` path, so Foliate died with "Typelib file for namespace 'GjsPrivate' ... not found". AppRun now adds `usr/lib/*-linux-gnu/*/girepository-1.0` after the public typelib dirs. Known gap: gjs prepends its own `/usr` path, so on a host with a *different* gjs installed the host's `GjsPrivate` typelib would win.
* **`X~reallyY` versions (`packager.py`):** Ubuntu's `foliate_4.~really3.3.0` was labelled `4.` in the AppImage name; the Debian `~really`/`+really` convention means upstream Y, so the name is now `Foliate-3.3.0.glibc2.43-x86_64.AppImage`.
* **`--draft` scans script launchers (`drafter.py`):** Foliate loads `/usr/share/<app>/<app>.gresource` from a literal `'/usr/share'` prefix ("Failed to open file ... .gresource"). The draft only scanned ELF files; `#!` scripts in `usr/bin/` are now scanned too, where a bare `/usr/share` or `/usr/lib` counts, and end up in `binpatch_files:`.
* **Bundled WebKitGTK (`appdir.py`, `cli.py`):** Opening a book aborted with "Failed to spawn child process .../webkitgtk-6.0/WebKitNetworkProcess (No such file or directory)". Release WebKitGTK builds start their helpers only from the compiled-in PKGLIBEXECDIR (`WEBKIT_EXEC_PATH` is honoured in developer builds only, checked in WebKitGTK 2.52.6's `ProcessExecutablePathGLib.cpp`). New `relocate_webkitgtk()`:
  * rewrites only that directory prefix in the `libwebkit*gtk` libraries to the same-length `././/lib/<triplet>/<webkit dir>` (the injected-bundle path below it moves along; other `/usr` strings are untouched) for `webkitgtk-6.0`, `webkit2gtk-4.1` and `webkit2gtk-4.0`;
  * forces AppRun's `cd "$HERE/usr"` so the relative path resolves;
  * under `bundle_libc`, wraps `WebKitWebProcess`, `WebKitNetworkProcess` and `WebKitGPUProcess` with the ld-linux shim;
  * defaults `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1`, because WebKit's `bwrap` sandbox cannot see the AppImage mount; a recipe's `env:` value wins. Trade-off: web/book content is not isolated from the user's session.
* **Blank symbolic icons with GTK 4.20+ fixed (`appdir.py`, `cli.py`):** Foliate showed the same blank icons as gthumb (v1.0.29) under elementary-xfce. GTK 4.22's source shows the new symbolic SVG converter (`gdktextureutils.c`) is skipped when the `icon-nodes` GDK feature is off, and `GDK_DISABLE` is parsed in release builds too. `GDK_DISABLE=icon-nodes` made every icon appear in Foliate under elementary-xfce-dark, set by hand and then automatically by a rebuilt AppImage; a rebuilt gthumb 4 (`Gthumb-resolute.yml`) likewise shows Home, Documents, Downloads, Public, Videos and the navigation arrows. New `gtk4_env_defaults()` sets it in AppRun whenever the AppDir bundles `libgtk-4.so.1.<N>` with N ≥ 2000 (GTK 4.20+), in both AppRun modes; a recipe's own `GDK_DISABLE` wins. This replaces the v1.0.29 "known limitation".
* **Known upstream issue, not packaging: OPDS catalogs.** Opening Foliate's online catalogs logs `foliate-opds:///opds/main.js:669:18: CONSOLE ERROR TypeError: Load failed`, followed by `Wrong type undefined; boxed type JSObject expected` at `library.js:567`. Pointing GLib at the bundled `gio/modules` (`GIO_MODULE_DIR`) changed nothing, so the bundled TLS module is not the cause. Foliate's tracker has the same errors on native Ubuntu installs (johnfactotum/foliate#1437 "Load failed, 403 Forbidden, and Gjs-CRITICAL errors on Ubuntu 24.10", johnfactotum/foliate#1692). Its #1675 also reports the blank XFCE icons in the Flatpak build, matching the GTK 4.20+ icon fix above.
* **Known harmless messages:** `Requiring Tracker ... Typelib file for namespace 'Tracker' not found` (Foliate optionally asks GNOME's file indexer, Tracker/LocalSearch over D-Bus, where a library book's file went; Xfce runs no indexer, so bundling the typelib would not help and Foliate carries on without it); `Attempting to run a JS callback during shutdown` (gjs blocking callbacks while Foliate's window closes); `webkit_settings_set_enable_hyperlink_auditing is deprecated and does nothing` (Foliate calls a removed WebKit setting), plus the GTK `gtk.css` theme-parser and `pixman_region32_init_rect` messages already noted for gthumb.
* **Docs & Tests:** Updated `README.md`, `manual.md` (build lifecycle, `bundle_libc` section) and `examples/example.yml`. Added 10 tests (124 total): shebang options and ELF interpreters, private typelib dirs, `~really` versions, script-launcher scanning in `--draft`, WebKitGTK relocation, the GTK 4.20+ `GDK_DISABLE` default, and the verified recipe.

---

## v1.0.33 (2026-12-21)
* **New verified recipe: `verified_yml/resolute_on_trixy/Audacity-resolute.yml`** (34 total). Audacity 3.7.7 (wxWidgets on GTK3) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`. The user confirmed playback, recording, built-in and Nyquist effects, and MP3/FLAC export; Preferences > Libraries finds FFmpeg (avformat 62.3, avcodec 62.11, avutil 60.8) and LAME 3.101. First recipe built and smoke-tested in the dev sandbox before the user's run: the sandbox can now reach archive.ubuntu.com, so `--draft --host trixie`, builds and an `xvfb-run` launch work there. The recipe is the `--draft` output plus `AUDACITY_PATH` and one `script:` block (both below).
* **AppRun: `Exec=env NAME=VALUE ... prog` (`apprun.py`):** Audacity ships `Exec=env GDK_BACKEND=x11 audacity %F`. AppRun ran `env` through the bundled loader, and `env` then exec'd `audacity` from `PATH`, so the kernel used the host's ld-linux and the bundled libraries were never searched (`libsuil-0.so.0: cannot open shared object file`). AppRun now applies the leading `NAME=VALUE` words itself and runs the program through the bundled loader. A variable already set (recipe `env:`, user environment) keeps its value; `env` with options is left unchanged. Applies to every AppRun mode.
* **`--draft` finds `dlopen()`ed libraries (`drafter.py`):** Libraries loaded at runtime are not package dependencies. The root package's ELF files are now searched for library names, plain and UTF-32LE (wxWidgets `L"..."` literals, where Audacity keeps `libmp3lame.so.0`). Each one is mapped to its Debian package (`libfoo.so.N` -> `libfooN`/`libfooNt64`, `libfoo2.so.N` -> `libfoo2-N`, `libavformat.so.%d` -> the newest `libavformatNN`) and added when it is not already in the dependency tree and not left to the host by `data/excludedeblist`/`data/excludelist`. Audacity gets `libavformat62`; `libmp3lame0` already came in through libsndfile.
* **`--draft` ignores dwz debug links (`drafter.py`):** Every Audacity library matched the hardcoded-path scan only through `/usr/lib/debug/.dwz/x86_64-linux-gnu/audacity.debug` (the `.gnu_debugaltlink` section), so the draft listed all 60+ in `binpatch_files:`. `/usr/lib/debug/` no longer counts. A fresh `--draft kate` now omits `binpatch_files: [usr/bin/kate]` for the same reason; the verified Kate recipe keeps it (harmless).
* **Loader lookup matches `ld-linux*.so.<digit>` only (`apprun.py`, `appdir.py`):** AppRun, the ld-linux shims, the glycin `bwrap` shim and `_find_bundled_loader()` used `ld-linux*.so.*`, which also matches Audacity's `ld-linux-x86-64.so.2-h` alias below, so AppRun could pick itself as the loader and loop.
* **Apps whose executable is ld-linux (Audacity recipe):** Under `bundle_libc`, `/proc/self/exe` is the bundled loader. Audacity 3.7.7's source (`PathList.cpp`, `PluginHost.cpp`) uses it twice:
  * Data prefix: Audacity uses `<exe>/../..` only when `share/audacity` exists there, otherwise the compiled-in `/usr`, so the bundled Nyquist effects went unregistered (0 entries in `pluginregistry.cfg` in the sandbox, 27 with the fix). `AUDACITY_PATH: "$HERE/usr/share/audacity:$HERE/usr/share/locale"` fixes it.
  * Plugin validation: new plugins are checked in a child started as `"<exe>" --host <port>`, and ld-linux answers `unrecognized option '--host'`. Each check timed out after about 15 s and the plugin was disabled (rms.ny in the user's first run; any host LV2/LADSPA/VST plugin would follow). The recipe rewrites the 10-byte format string in `lib-module-manager.so` to `%s-h %s %d` and symlinks `usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2-h` to AppRun. Sandbox check: `rms.ny` `Valid=0` before, `Valid=1` after, and still valid after relaunching from a different path (the mount name changes on every launch). Kept in the recipe, not the core, because the patched string is Audacity's own.
* **Known harmless:** without sound hardware Audacity shows "Could not find any audio devices" (sandbox only). Audio uses the host's `libasound` and `libjack` (both excluded), so the host needs `libjack-jackd2-0`.
* **Docs & Tests:** Updated `README.md`, `manual.md` (`--draft`, `bundle_libc` AppRun, new recipe pattern E, test list) and `examples/example.yml`. Added 10 tests (134 total): `Exec=env` launchers (3), loader aliases (2), dwz debug links, plain/UTF-32 soname discovery, soname-to-package mapping, the draft end to end, and the verified recipe.

---

## v1.0.34 (2026-12-22)
* **New verified recipe: `verified_yml/resolute_on_trixy/Kdenlive-resolute.yml`** (35 total). Kdenlive 25.12.3 (Qt6/KF6, MLT 7.36) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`. Built and smoke-tested in the dev sandbox first (import a clip, put it on the timeline, render an H.264/AAC MP4 through `kdenlive_render`/`melt`); the user then confirmed on trixie that editing, effects, transitions and rendering work. The `--draft` output did not start, so the recipe adds:
  * `wrap_bins: [melt-7, kdenlive_render, ffmpeg, ffprobe, mediainfo, update-mime-database]`, the programs Kdenlive starts through `PATH`. `melt` is a symlink to `melt-7`, and `wrap_bins:` skips symlinks. Without the `update-mime-database` shim it ran on the host glibc and failed (`libxml2.so.16: cannot open shared object file`, exit 127).
  * MLT's hardcoded `/usr` paths in `env:`: `MLT_REPOSITORY`, `MLT_DATA`, `MLT_PROFILES_PATH`, `MLT_PRESETS_PATH`, `FREI0R_PATH`, `LADSPA_PATH`; plus Kdenlive's Recommends `frei0r-plugins`, `mediainfo`, `swh-plugins`. Kdenlive found the wrapped `melt-7` through its `profilePath/../../../bin` fallback (its first guess is next to `/proc/self/exe`, the bundled ld-linux).
  * `QML_IMPORT_PATH` (splash and welcome screen: `module "QtQuick.Controls" plugin "qtquickcontrols2plugin" not found`) and `qt6-image-formats-plugins` (`splash-background.webp: Unsupported image format`).
  * `plasma-integration` + `QT_QPA_PLATFORMTHEME=kde`: without a platform theme, Qt drew Breeze icons in their light colours (`#232629`), so with the dark scheme Kdenlive chooses on first run, New/Open/Save/Paste were invisible. Kdenlive's own `force_breeze`/`use_dark_breeze` and `kdeglobals [Icons] Theme=breeze-dark` changed nothing; the KDE platform theme recolours icons for the active scheme. Host platform themes cannot load under `bundle_libc`, so it is bundled.
  * `breeze-wallpaper` excluded (39 MB, pulled in by `breeze`). AppImage: 356 MB.
* **`--draft` sets `QML_IMPORT_PATH` for Qt6 QML apps (`drafter.py`):** when the dependency tree has `libqt6qml6`, the draft adds `QML_IMPORT_PATH: "$HERE/usr/lib/<triplet>/qt6/qml"`. Qt looks for QML modules next to its executable (ld-linux under `bundle_libc`) or in its compiled-in `/usr` path. A fresh `--draft kate` now has it too (KF6 pulls in `libqt6qml6`); harmless, the verified Kate recipe is unchanged.
* **Known host requirement:** `libOpenGL.so.0` stays excluded (`data/excludelist`); a host without `libopengl0` gets "libOpenGL.so.0: cannot open shared object file" (seen in the sandbox, not on the user's desktop).
* **Known harmless:** about 80 `plugin not available: ...` lines (effects Kdenlive hides or whose plugins are not packaged, the same in every run), QML `TypeError: Cannot read property ... of undefined` from `Ruler.qml`/`Timeline.qml` while the timeline loads, `Failed to register with host portal ... App info not found for 'org.kde.kdenlive'` (the app is not installed on the host), PipeWire `spaVisitChoice: parse error` for IEC958 outputs.
* **Docs & Tests:** Updated `README.md`, `manual.md` (`--draft`, new recipe pattern F, test list) and `examples/example.yml` (`QML_IMPORT_PATH` for Qt6). Added 2 tests (136 total): `--draft` `QML_IMPORT_PATH`, and the verified recipe.

---

## v1.0.35 (2026-12-22)
Improvements from the Audacity and Kdenlive work: the manual fixes those two recipes needed are now done by the tool. An unedited `--draft kdenlive` now builds an AppImage that starts, imports a clip and renders an H.264/AAC MP4 in the dev sandbox; the v1.0.34 draft stopped at the splash screen. The verified Kate, Audacity and Kdenlive recipes were rebuilt and still start (Audacity: 100 plugins valid, 0 invalid, `rms.ny` included). No recipe file changed.
* **Automatic helper wrapping (`appdir.py`, `cli.py`, new `auto_wrap_bins:` key, default `true`):** under `bundle_libc`, every dynamically linked program (ELF with `PT_INTERP`) in `usr/bin`, `usr/sbin`, `usr/games`, `bin`, `sbin` gets the ld-linux shim, except the `.desktop` `Exec=` program (AppRun starts it through the loader and needs it to stay ELF; `Exec=env NAME=VALUE prog` is understood), symlinks, scripts/shims and static executables. Programs the app runs by name come from `PATH` and were started by the kernel with the host's loader and glibc: Kdenlive needed six `wrap_bins:` entries, and `update-mime-database` failed in every app that ran it. One summary line: `Auto-wrapped 20 helper program(s) with ld-linux shims: ...` (Kdenlive draft), 17 for Kate (KDE daemons, `update-mime-database`, PAM helpers), 1 for Audacity.
* **`wrap_bins:` follows symlinks inside the AppDir (`appdir.py`):** `melt` -> `melt-7` was skipped as a symlink; now the target is wrapped and both names start through the loader. Dangling links and links leaving the AppDir are skipped with a warning.
* **MLT, frei0r and LADSPA defaults (`appdir.py` `media_env_defaults()`):** with a bundled `usr/lib/<triplet>/mlt-7`, AppRun sets `MLT_REPOSITORY`, `MLT_DATA`, `MLT_PROFILES_PATH`, `MLT_PRESETS_PATH`; with bundled frei0r/LADSPA plugins, `FREI0R_PATH`/`LADSPA_PATH`. All AppRun modes; a recipe's `env:` wins. Done at build time rather than in `--draft`, so it follows what is actually bundled.
* **Build report: libraries the host must provide (new `report.py`):** after pruning, every ELF file's `DT_NEEDED` list (read with a small stdlib ELF32/64 parser) is checked against the AppDir. Libraries left to the host on purpose (`data/excludelist`, or a package excluded by `data/excludedeblist`/`exclude:`) are logged as `Host must provide N excluded libraries: libOpenGL.so.0 (libopengl0), ...` with the likely package (soname rule plus a few aliases: NSS, zlib). Anything neither bundled nor excluded is a `WARNING` naming the first file that needs it. In the sandbox this would have flagged the `libOpenGL.so.0` start failure before running Kdenlive; real findings: libcaca's GL plugin (`libGLU.so.1`, `libglut.so.3`) in Kdenlive, suil's Qt5 plugin in Audacity, both optional. glibc is never listed. Known limit: the package is guessed from the soname, so `libjack.so.0` shows `libjack0` (Debian desktops usually have `libjack-jackd2-0`).
* **Build report: largest packages:** `Largest bundled packages (.deb size): breeze-wallpaper 38.3M, ...`, the ten biggest `.deb`s, to spot `exclude:` candidates.
* **`--draft` for Qt6 and KDE apps (`drafter.py`):** every Qt6 app gets `qt6-image-formats-plugins` (WebP/TIFF; Kdenlive's splash). KDE Frameworks apps (`libkf6iconthemes6`) get `plasma-integration` and `QT_QPA_PLATFORMTHEME: "kde"`, the fix for invisible dark-scheme toolbar icons found with Kdenlive; a fresh Kate draft gets them too.
* **`--draft` lists skipped Recommends (`apt.py`, `drafter.py`):** `Recommends:` is now parsed from the APT index. Recommended packages the draft does not add, that are in the index and not excluded, appear under `packages:` as `# - frei0r-plugins` lines (Kdenlive: frei0r-plugins, mediainfo, swh-plugins). They stay off by default; Kdenlive's own startup check then reports "Missing package: Frei0r effects" until uncommented.
* **Docs & Tests:** Updated `README.md`, `manual.md` (`--draft`, recipe keys, `bundle_libc` features, new "Read the build reports" item, test list) and `examples/example.yml` (`wrap_bins`, `auto_wrap_bins`). Added 12 tests (148 total), new `tests/test_report.py`.

---

## v1.0.36 (2026-12-22)
* **New verified recipe: `verified_yml/resolute_on_trixy/Gimp-resolute.yml`** (36 total). GIMP 3.2.2 (GTK3, GEGL 0.4.70, babl 0.1.124, Python 3.14 plug-ins) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`, 125 MB. Checked in the dev sandbox first (129 plug-ins registered, 13 of them Python; Python-Fu and Script-Fu batch runs; the Python filter Foggify; PNG/JPEG/WebP/TIFF export through the C file plug-ins), then confirmed by the user on trixie. The `--draft` output started, but needed:
  * `GIMP3_DATADIR`, `GIMP3_SYSCONFDIR`, `GIMP3_PLUGINDIR`, `GIMP3_LOCALEDIR` in `env:`: `libgimpbase` has the `/usr` and `/etc` install paths compiled in, and plug-ins link it too, so `binpatch_files:` on `gimp-3.2` was not enough ("User installation failed" on first start, `/etc/gimp/3.0/gimprc` read from the host).
  * `GEGL_PATH` and `BABL_PATH`: "GEGL operation missing: gegl:alien-map" without them.
  * The plug-ins in `wrap_bins:` (see below): GIMP starts `plug-ins/<name>/<name>` by path, so each one ran with the host loader ("libgimp-3.0.so.0: cannot open shared object file", `gimp_wire_read(): unexpected EOF` for all 120).
* **`wrap_bins:` glob patterns (`appdir.py`):** an entry with `*`, `?` or `[` wraps every ELF program it matches (`usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/*/*`), skipping existing `.bin` backups and scripts, with one `matched N file(s)` line instead of one line per file. A pattern that matches nothing is a warning.
* **`wrap_bins:` backups lose their execute bit:** `ld-linux <file>` does not need it. GIMP registers the first executable whose name without extension equals its plug-in folder (`gimppluginmanager-restore.c`), so an executable `file-png.bin` could have been loaded instead of the wrapper.
* **Known harmless:** `Application icon missing: /usr/share/icons/hicolor/...` (GIMP's window icon comes from the compiled-in `/usr` prefix returned by `gimp_installation_directory()`, which has no environment override).
* **Docs & Tests:** Updated `README.md`, `manual.md` (`wrap_bins` key, new recipe pattern G, test list) and `examples/example.yml`. Added 2 tests (150 total): glob patterns with non-executable backups, and the verified recipe.

---

## v1.0.37 (2026-12-22)
* **New verified recipe: `verified_yml/resolute_on_trixy/Krita-resolute.yml`** (37 total). Krita 6.0.1 (Qt6/KF6, Python 3.14 plug-ins via PyQt6, MLT 7) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`, 341 MB. Checked in the dev sandbox first (brush bundles, ICC profiles, painting, 26 Python plug-ins and the Krita Python API through `kritarunner`, QML dockers, `--export` to PNG/JPEG/WebP/TIFF/PSD/ORA/KRA/EXR/JXL/HEIF/AVIF), then confirmed by the user on trixie. All but the last fix come from Krita deriving its prefix from `/proc/self/exe` (the bundled `ld-linux` in `usr/lib/x86_64-linux-gnu`, so prefix `usr/lib/`):
  * `KRITA_PLUGIN_PATH` in `env:`: with no plugins found Krita segfaulted in `KoSvgTextShape::collectPaths` while building font thumbnails.
  * `script:` symlinks `usr/lib/share -> ../share` ("You don't have any resource bundles enabled"), `usr/share/krita-python-libs -> ../lib/x86_64-linux-gnu/krita-python-libs` ("Cannot set Python paths") and `usr/lib/mlt-7 -> x86_64-linux-gnu/mlt-7` (Krita sets `MLT_REPOSITORY=$APPDIR/usr/lib/mlt-7` when `APPIMAGE` is set).
  * Missing package dependencies: `qml6-module-qtquick-{controls,layouts,shapes,window}`, plus `python3-pyqt6`, `qml6-module-qtmultimedia` and the `libheif-plugin-{aomenc,x265,libde265}` encoders/decoder.
  * Upstream Scripter bug found by the user: `pythoneditor.py` initialises `_documentChanged` but reads `_documentModified`; a `sed` in `script:` fixes the name.
* **Idea, not done:** a loader whose real path is in `usr/bin` would give every app that finds its data as `<exe dir>/../share` the right prefix without symlinks; it changes all recipes, so it needs its own testing.
* **Docs & Tests:** Updated `README.md` and `manual.md` (new recipe pattern H, test list). Added 1 test (151 total).

---

## v1.0.38 (2026-12-22)
* **New verified recipe: `verified_yml/resolute_on_trixy/Obs-studio-resolute.yml`** (38 total). OBS Studio 32.1.0 (Qt6, Python 3.14 and LuaJIT scripting) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`, 155 MB. Checked in the dev sandbox first (all 19 plugins load, Python and Lua scripts, XSHM screen capture, colour/text sources, MKV and Hybrid MP4 recording), then confirmed by the user on trixie (XFCE/X11, AMD GPU: Xcomposite capture, PulseAudio-on-PipeWire audio, x264 and VAAPI H.264/HEVC/AV1). Added to the `--draft` output:
  * `obs-plugins` (a Recommend: PipeWire capture, ALSA, JACK, DeckLink, VLC source).
  * `binpatch_files:` `libobs.so.30` (compiled-in `/usr/...obs-plugins` and `/usr/share/obs` search paths) and `obs-ffmpeg.so` (starts `obs-ffmpeg-mux` by its `/usr` path).
  * `wrap_bins:` `obs-ffmpeg-mux`, outside the `bin` dirs `auto_wrap_bins` scans; without it MKV recording failed with "libobs.so.30: cannot open shared object file".
* **Not tested:** virtual camera (needs host `v4l2loopback-dkms`), NVENC, PipeWire portal capture on Wayland.
* **Docs & Tests:** Updated `README.md` and `manual.md` (new recipe pattern I, test list). Added 1 test (152 total).

---

## v1.0.39 (2026-12-22)
Improvements from the GIMP, Krita and OBS Studio work, so `--draft` produces the fixes those recipes needed by hand:
* **`--draft` inspects the app's sibling packages:** `PackageEntry` now keeps the `Source:` field. Besides the root `.deb`, the draft downloads the packages built from the same source that it bundles (dependencies or Recommends; not `-dev`/`-dbg`/`-doc`, not `_all.deb`), e.g. OBS's `libobs0t64` and `obs-plugins`, GIMP's `libgimp-3.0-0`.
* **More `binpatch_files:`:** every ELF file under `usr/lib` of those packages is checked for compiled-in `/usr` paths (before: only `.so*` files in a directory named after the package), finding `libobs.so.30` and `obs-plugins/obs-ffmpeg.so`. Each entry gets a `# has /usr/...` comment. Libraries in `usr/lib` or `usr/lib/<triplet>` are never collapsed into a `*.so` glob, which would patch the bundled glibc.
* **Helpers outside the bin dirs:** dynamically linked executables under `usr/lib` (OBS's `obs-ffmpeg-mux`, GIMP's 121 plug-ins and extensions) go to `wrap_bins:`, as `dir/*` or `parent/*/*` globs. The OBS draft now builds and records MKV without changes.
* **Same-source Recommends** are added instead of commented out (`obs-plugins`).
* **QML imports:** `import` lines of the app's `.qml` files are mapped to `qml6-module-*`/`qml-module-*` packages the app does not depend on (Krita: the four `qml6-module-qtquick-*` it lacked; Kdenlive: `qml6-module-qtquick-effects`).
* **`libvlc5` skipped** as a `dlopen()` library (useless without VLC's plugins; OBS's VLC source names it).
* **Logging:** each draft addition is logged as `INFO Draft: <what> (<why>)`. `binpatch_files:` log lines name the `/usr` paths each file had. New build report (`bundle_libc`): ELF programs outside the bin dirs that are not wrapped; those named in another bundled binary are a `WARNING` (OBS without the `wrap_bins:` entry: `obs-ffmpeg-mux`), the rest `INFO`.
* **Checked:** `--draft` re-run for OBS Studio, Krita, GIMP, Kdenlive and Audacity. The OBS draft built and was smoke-tested unchanged (plugins, Python/Lua scripts, MKV recording via the wrapped muxer). The GIMP draft now binpatches `libgimpbase`/`libgimpwidgets` (the verified recipe sets `GIMP3_*` env vars instead) and wraps `plug-ins/*/*`; built in the sandbox with `GEGL_PATH`/`BABL_PATH` exported by hand, all plug-ins registered and PNG/JPEG export worked. It still needs those two variables (GEGL is a dependency, not part of GIMP's source) and `GIMP3_SYSCONFDIR` (`/etc/gimp/3.0/templaterc`).
* **Log fix:** the path list in `binpatch_files:` log lines only names real `/usr/<share|lib|bin|...>` paths, not random bytes such as `/usr/shaI3` in compressed data.
* **Docs & Tests:** Updated `manual.md` (draft section, build reports, test list). Added 8 tests (160 total).

---

## v1.0.40 (2026-12-22)
* **New verified recipe: `verified_yml/resolute_on_trixy/Inkscape-resolute.yml`** (39 total). Inkscape 1.4.3 (GTK3, Python 3.14 extensions) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`, 118 MB. Checked in the dev sandbox (GUI with the full Extensions menu, PNG/PDF export, DXF/HPGL/optimized-SVG output extensions, Color > Greyscale effect), then confirmed by the user on trixie. Added to the `--draft` output by hand: `INKSCAPE_COMMAND: "$HERE/AppRun"` (inkex re-runs `inkscape` for text-to-path; the raw binary failed with "libgiomm-2.4.so.1: cannot open"), `python3-gi` + `gir1.2-gtk-3.0` (`inkex.gui`), `wrap_bins:` `gio-launch-desktop` and `dconf-service`.
* **`--draft` adds Python Recommends:** for apps that use Python, recommended `python3-*` packages are added instead of commented out (Inkscape: lxml, numpy, scour, cssselect, platformdirs).
* **`--draft` keeps `libgpg-error0` with `libgcrypt20`** under `bundle_libc`: resolute's libgcrypt 1.12 needs libgpg-error >= 1.56, trixie has 1.51 ("undefined symbol: gpgrt_add_post_log_func" at startup).
* **AppRun raises the open-file limit:** libc and native AppRuns raise the soft `ulimit -n` to the hard limit, at most 65536. The user's first trixie run crashed with "Too many open files": GtkSourceView 4 with libxml2 2.15 keeps ~700 `.lang` files open once the XML editor is built.
* **Docs & Tests:** Updated `README.md` and `manual.md` (draft section, AppRun section, new recipe pattern J, test list). Added 5 tests (165 total).

---

## v1.0.41 (2026-12-22)
* **New verified recipe: `verified_yml/resolute_on_trixy/Blender-resolute.yml`** (40 total). Blender 5.0.1 (embedded Python 3.14) from Ubuntu 26.04 "resolute" on Debian trixie, `bundle_libc: true`, 333 MB. Checked in the dev sandbox (GUI; Cycles CPU, EEVEE and Workbench renders on OpenGL and Vulkan/lavapipe; glTF/FBX/OBJ export, glTF/FBX import; H.264 video), then confirmed by the user on trixie. Added to the `--draft` output by hand: `BLENDER_SYSTEM_PYTHON` (Blender ignores `PYTHONHOME`: "No module named 'encodings'"), `BLENDER_SYSTEM_RESOURCES`, `python3-openimageio`/`python3-zstandard`, `wrap_bins:` `gio-launch-desktop`, and `script:` fixes for two bugs in Ubuntu's package (Python 3.14 annotations lost by `orientation_helper`, so FBX/BVH operators had no options; FBX light import setting the removed `cycles.cast_shadow`).
* **`--draft` adds the Python modules the app's scripts import:** unindented imports in the app's own `.py` files become `python3-<module>` packages (Blender: numpy, requests, urllib3), indented ones are commented-out suggestions. Standard-library, app-shipped and test-only modules are skipped.
* **`--draft` no longer adds ROCm's HIP runtime** (`libamdhip64-*`) as a `dlopen()` library: it pulls in LLVM (~200 MB) and Debian/Ubuntu ship no HIP kernels.
* **Wrapped Python keeps `usr/bin/python3.<minor>`** as a link to the `python3` shim. The user's first trixie run failed FBX/glTF export with "No module named 'numpy'": Blender looks for `python3.14` to set `sys.executable`, took `python` from `PATH` instead, and the user's activated venv (`pyvenv.cfg`) became Python's prefix.
* **Docs & Tests:** Updated `README.md` and `manual.md` (draft section, AppRun section, new recipe pattern K, test list). Added 5 tests (170 total).

---

## v1.0.42 (2026-12-22)
Lessons from the Inkscape and Blender recipes.
* **AppRun hides a host venv from the bundled Python:** when Python is bundled, `PATH` entries whose parent holds a `pyvenv.cfg` are dropped and `VIRTUAL_ENV` is unset. Blender's numpy failure on the user's machine came from a venv `bin` on `PATH` (v1.0.41 fixed it for Blender with the `python3.14` link).
* **Build report: Python modules not bundled.** The app's own `.py` imports are checked against the bundled Python; a missing module that a `python3-*` package provides is a WARNING naming the package, other misses are INFO. Modules built into the app's executable (Blender's `bl_math`) are recognised and skipped. Found the Inkscape recipe's missing pyparsing/PIL/zstandard.
* **Python import scan** (shared by `--draft` and the report) only counts real import statements, not docstring prose ("import it into ..."), and `--draft` logs the importing file for each added or suggested `python3-*` package.
* **Symlinks out of the AppImage:** listed in the build report; `usr/lib/python3.X/sitecustomize.py -> /etc/python3.X/...` is removed.
* **`gst-ptp-helper`** moved from the unwrapped-helper WARNING to the INFO line.
* **Inkscape recipe:** added `python3-pyparsing` (HPGL import, sandbox-tested), `python3-pil` and `python3-zstandard` (Affinity Designer / Vectornator import).
* **Docs & Tests:** Updated `manual.md` (draft section, AppRun section, new build-report section, test list). Added 8 tests (178 total).

---

## v1.0.43 (2026-12-22)
Apps see their own executable in usr/bin.
* **`loader_in_bin: true` (new recipe key, opt-in, `bundle_libc` only):** the build copies the bundled `ld-linux` to `usr/bin/` (a real copy, since `/proc/self/exe` resolves symlinks), and AppRun, every `ld-linux` shim (`python3`, `wrap_bins:`, auto-wrapped helpers, QtWebEngine, gst-plugin-scanner) and the glycin `bwrap` shim prefer that copy. Programs run as `ld-linux prog` see the loader as their own executable, so apps that build paths from its directory now find `usr/` instead of `usr/lib/<triplet>/`. Off by default (Simone's choice), so the other recipes start exactly as before; the default can flip after more recipes prove it.
* **Krita recipe:** `loader_in_bin: true` replaces `KRITA_PLUGIN_PATH` and the `usr/lib/share` and `krita-python-libs` symlinks. Sandbox: identical resource database (brushes, presets, patterns, bundles), Python plug-in path, KRA/WebP/JXL export, GUI starts; the "Duplicated action name" lines are gone (the `usr/lib/share` link made Krita read its action files twice).
* **Blender recipe:** `loader_in_bin: true` replaces `BLENDER_SYSTEM_PYTHON`. Sandbox: GUI, Cycles render, glTF/FBX export with numpy, also with a venv first in `PATH`. `BLENDER_SYSTEM_RESOURCES` stays (absolute scripts path).
* **Audacity** keeps the old layout: its `<loader>-h` plugin-host link would have to move to `usr/bin`.
* **Docs & Tests:** `manual.md` (key table, bundle_libc section, patterns E, H, K, test list), `examples/example.yml`, README. Added 5 tests (183 total).

---

## v1.0.44 (2026-12-22)
`--draft` adds `loader_in_bin` by itself.
* **`--draft` emits `loader_in_bin: true`** under `bundle_libc` when an ELF file of the app or its sibling packages looks up its own executable: it reads `/proc/self/exe` or imports Qt's `QCoreApplication::applicationDirPath()`/`applicationFilePath()`. The files are named in a comment above the key and in the log. On resolute this flags Krita, Blender, GIMP, Kdenlive, OBS Studio and Inkscape, not Audacity.
* **Checked against the apps that did not need it:** the verified GIMP, Kdenlive, OBS Studio and Inkscape recipes, built with `loader_in_bin: true` in the dev sandbox, start and work as before (GIMP: 1024 PDB procedures, GEGL filter, PNG/JPEG/WebP/TIFF export, GUI; Kdenlive: QML welcome screen; OBS: modules load, GUI; Inkscape: PNG/PDF export, DXF and optimized-SVG Python extensions, text-to-path, GUI). Their verified recipes are unchanged.
* **Docs & Tests:** `manual.md` (draft section, key table, test list), README, `examples/example.yml`. Added 4 tests (187 total).

---

## v1.0.45 (2026-12-22)
Review of all 40 verified recipes against v1.0.44 (recipes and tests only, no code change).
* **Checked:** every recipe parses with strict key validation and resolves (`--dry-run`); Pdfbooklet, Weasis and Zoom need the user's local `.deb` files. The 12 Ubuntu and 10 forky recipes were compared with fresh v1.0.44 `--draft` output. The 21 changed recipes were built in the dev sandbox and started under Xvfb (Kdenlive also rendered an MP4 through the auto-wrapped `melt`).
* **`libgpg-error0` + `libgpg-error.so.0`** added to Foliate, Kate, GIMP, Kdenlive, Krita, gThumb (resolute), Geeqie, Pdfarranger (stonking, forky), Font-Manager, GhostWriter, Okular: libgcrypt 1.12 in resolute, stonking and forky needs libgpg-error >= 1.56, trixie has 1.51 (Inkscape's startup failure in v1.0.40).
* **`loader_in_bin: true`** (what the v1.0.44 draft emits) added to Kate, GIMP, OBS Studio, Inkscape, Kdenlive, Geeqie and SMPlayer.
* **Kdenlive:** `wrap_bins:` and the MLT/frei0r/LADSPA `env:` lines removed (automatic since v1.0.35); `qml6-module-qtquick-effects` added. **Kate:** KDE platform theme, image formats, `QML_IMPORT_PATH`, binpatch on `libkateprivate` (the binary has no `/usr` paths). **GIMP:** `gimp-debug-tool-3.2` wrapped. **Geeqie:** `binpatch_files: usr/bin/geeqie`.
* **forky:** `libwayland-client.so.0` kept in Font-Manager, gThumb, Hardinfo2, Okular, Pdfarranger, Qpwgraph, Uget, GhostWriter (KF6GuiAddons needs `wl_display_create_queue_with_name`, wayland >= 1.23); `libfontconfig1` kept in GhostWriter and Qpwgraph.
* **Tests:** Kate, Kdenlive and GIMP recipe tests updated; 1 new test (188 total).

---

## v1.0.46 (2026-12-22)
An unreachable PPA or source stops the build.
* **No silent fallback:** a `ppas:` or `sources:` line where no component's `Packages` index can be read (host down, proxy refusal, PPA name typo, PPA without builds for the dist) now stops the build and `--draft` with `N APT source(s) unreachable, stopping so no package comes from the wrong archive`, listing each line with its HTTP/network reason and what to check. Before, the failure was a DEBUG line and the resolver took the package from the main archive: the recipe review built Gthumb-resolute as gThumb 3.12 instead of the PPA's 4.0.4. Every line is tried first, so all broken lines are reported at once.
* **Missing components only warn:** a line where some components have an index and others don't logs a WARNING naming each missing one (it was DEBUG). A published but empty index counts as reachable.
* **Checked:** the verified Gthumb-resolute recipe still resolves gThumb 4.0.4 from the PPA with `--dry-run`; the same recipe with a misspelt PPA name stops after the index step.
* **Docs & Tests:** `manual.md` (`ppas` key, common errors, test list). Added 6 tests (194 total).

---

## v1.0.47 (2026-12-22)
From the study of Simone's v1.0.45 Kdenlive and GIMP build logs: fewer hand-written `wrap_bins:`, checked downloads, a readable end of log.
* **`auto_wrap_bins` also wraps named helpers outside the bin dirs:** programs under `usr/lib`/`usr/libexec` that another bundled file names (the same test the v1.0.39 build report used for its WARNING) get an ld-linux shim, logged as `Auto-wrapped N helper program(s) named by bundled binaries`. The verified Kdenlive recipe warned about six in v1.0.45 (`kioworker`, `kioexec`, `gio-launch-desktop`, `dconf-service`, `ov511-decomp`, `ov518-decomp`); started with the host loader, `kioworker` fails with "libKF6KIOCore.so.6: cannot open shared object file", wrapped it runs. `gdk-pixbuf-query-loaders` and `gst-ptp-helper` stay unwrapped; helpers found by directory scan (GIMP plug-ins) still need `wrap_bins:`. With `auto_wrap_bins` on, the report no longer re-scans the AppDir for named helpers.
* **`.deb` SHA256 checks:** `PackageEntry` keeps the index's `SHA256:`. A cached `.deb` that doesn't match is downloaded again (WARNING), a fresh download that doesn't match is deleted and stops the build (`ChecksumMismatchError`). One INFO line counts the checked files. Index signatures (`InRelease`) are still not verified.
* **Warning recap:** the closing summary lists every WARNING of the run, one shortened line each (`Warnings  : none` otherwise); failed builds recap the warnings before the error.
* **Optional plugin libraries:** libraries needed only by libcaca's OpenGL plugin (`libGLU.so.1`, `libglut.so.3`, via MLT in Kdenlive) are an INFO line, not the "Needed but neither bundled" WARNING. A regular file needing the same library keeps the WARNING.
* **Log fix:** `data/excludelist` names `libgpg-error.so.0` twice, so "Keeping excluded library (recipe override)" was logged twice; each kept library is logged once.
* **Checked:** the verified Kdenlive recipe built in the dev sandbox with `Warnings  : none` and 656 `.deb`s checked; the wrapped `kioworker` prints its usage, the GUI starts.
* **Docs & Tests:** `README.md`, `manual.md` (key table, AppRun section, build steps, build reports, test list), `examples/example.yml`. Added 11 tests (205 total).

---

## v1.0.48 (2026-12-22)
Host check: the build bundles what the building host lacks, instead of hand-written lists.
* **Packages (`hostcheck.py`, APT phase):** every resolved package's versioned `Pre-Depends`/`Depends` on a package `data/excludedeblist` leaves to the host is compared with the host's `/var/lib/dpkg/status` (native architecture first, `Provides` honoured). A library package the host has too old or not at all is resolved and bundled with its own dependencies, logged as `Host check: bundling libgpg-error0 (libgcrypt20 needs libgpg-error0 (>= 1.56), host has 1.47-3build2.1)`. `=` pins and upper bounds are skipped (the study's `libcairo2`/`breeze-wallpaper` false positives). Drivers (Mesa, libgl1, libegl1, libgbm1, libdrm2) and, without `bundle_libc`, `libc6` are never bundled (WARNING when installed but too old); non-library packages and the recipe's own `exclude:`/`pretend:` choices are only listed. Runs in `--dry-run`. `PackageEntry.relations_raw` keeps the versioned relation text; `AptResolver.entries`/`keep_excluded()` are new.
* **Libraries (prune phase):** a stdlib ELF reader (`.dynsym`, `.gnu.version_d`, `.gnu.version_r`) compares each `data/excludelist` library a bundled file needs with the host's copy (`ldconfig -p` + lib dirs, same ELF class/machine). It is kept when the host has none, lacks a version node bundled files need (`GLIBCXX_3.4.34`) or lacks a symbol the bundled copy defines and bundled files use. Libraries of packages bundled by the first step are kept outright. libGL/EGL/GLX/GLdispatch/OpenGL/gbm/drm/glapi, libjack and libpipewire are never kept (WARNING only if the host copy lacks symbols). After pruning, host libraries missing symbol versions bundled files need are a WARNING.
* **Needless overrides:** INFO lines name the recipe's `include_debs:`/`include_libs:` entries this host already satisfies (Inkscape on the Ubuntu 24.04 sandbox: `libstdc++6`, the three Pango packages).
* **`host_check:` key (default `true`) and `--no-host-check`** build exactly as before.
* **`--draft`** no longer writes the cross-release ABI overrides (libstdc++/libgcc_s/harfbuzz, Pango, Fontconfig, wayland-client, libgpg-error); a note says the build's host check covers them.
* **Checked in the dev sandbox (Ubuntu 24.04 host, so older than resolute like trixie):** the verified Inkscape and Kdenlive recipes with every `include_debs:`/`include_libs:` entry removed. Inkscape: the check bundled `libgpg-error0` (libgpgme45 needs >= 1.50) and `libfontconfig1` (libpangoxft needs >= 2.17.0) and kept `libharfbuzz.so.0` (`hb_ft_font_get_ft_face` and 2 more); PNG export and the GUI work. Kdenlive: bundled `libgpg-error0` (libgcrypt20 needs >= 1.56), kept `libwayland-client.so.0` (`wl_display_create_queue_with_name`); GUI starts, `melt` renders an MP4. Prepare phase stays a few seconds.
* **Docs & Tests:** `manual.md` (new Host Check section, key table, CLI table, build lifecycle, pairing rules, test list), README, `examples/example.yml`. Added 16 tests (221 total); the compiled-library tests need `gcc`.

---

## v1.0.49 (2026-12-22)
Verified recipes drop the library lists the host check now covers (recipes, tests and docs only, no code change).
* **21 cross-release recipes** (10 resolute, 9 forky, 2 stonking) no longer list `libstdc++6`, `libpango-1.0-0`, `libpangocairo-1.0-0`, `libpangoft2-1.0-0`, `libfontconfig1`, `libgpg-error0` in `include_debs:` or `libstdc++.so.6`, `libgcc_s.so.1`, `libharfbuzz.so.0`, the Pango sonames, `libfontconfig.so.1`, `libgpg-error.so.0`, `libwayland-client.so.0` in `include_libs:`; each has a header line saying so. Functional entries stay: `glib-networking`, the GStreamer plugin packages, the bundled Python. The four native trixie recipes are unchanged.
* **Checked:** Simone's trixie build of Inkscape without the lists (v1.0.48: bundled libgpg-error0 and libfontconfig1, kept libharfbuzz.so.0, no warnings). In the dev sandbox (Ubuntu 24.04 host) the trimmed Audacity, Foliate, GIMP, gThumb, Kate, Krita, OBS Studio, Blender, Geeqie and Pdfarranger (stonking) recipes, plus Inkscape and Kdenlive from v1.0.48, build with no new warnings and start under Xvfb. The 9 forky recipes (Font-Manager, GhostWriter, gThumb, Hardinfo2, Okular, Pdfarranger, Qpwgraph, SMPlayer, uGet; Htmldoc too) build with no warnings and start; for forky the check also bundles `libstdc++6` (libkf6codecs6 needs >= 16, the sandbox has 14.2). GhostWriter needed `QTWEBENGINE_CHROMIUM_FLAGS=--no-sandbox` only because the sandbox runs as root, and Qpwgraph needed the sandbox's missing `libpipewire-0.3-0` (host-provided by design).
* **Tests:** the v1.0.45 libgpg-error pairing test is replaced by one that no `bundle_libc` verified recipe lists these overrides and none turns the host check off; the Inkscape recipe test is updated (221 total).
* **Docs:** `manual.md` patterns A, B, F, J and the test list.

---

## v1.0.50 (2026-12-22)
Native trixie and forky recipe sets for the same 28 apps.
* **`verified_yml/trixy_on_trixy/`** gains the 10 apps that were only Forky-on-Trixie (Font-Manager, GhostWriter, Gthumb, Hardinfo2, Htmldoc, Okular, Pdfarranger, Qpwgraph, Smplayer, Uget) as native trixie recipes: no `bundle_libc`/`loader_in_bin`, trixie sources, the v1.0.49 `--draft` additions (KDE platform theme, Sonnet, Qt image formats, GStreamer plugins for Font Manager). 28 recipes.
* **New `verified_yml/forky_on_forky/`:** the same 28 apps as native forky recipes. Qt6 for VLC 3.0.24-6 and QDirStat 2.0 (forky's builds moved from Qt5); HexChat (gone from testing and unstable) and XSane (unstable only) take trixie as a fallback suite; QGIS 3.44 from Debian itself; DVDStyler from deb-multimedia forky; SMPlayer keeps the mpv wrapper that drops `--input-x11-keyboard` (mpv 0.42), without the loader.
* **AppRun:** a native AppDir with bundled GObject typelibs now gets the generated native script (which sets `GI_TYPELIB_PATH`) instead of the upstream AppRun binary. Native Pdfarranger stopped with "Namespace Gtk not available" before. gnome-disk-utility now also gets the script (checked: starts).
* **Checked:** every recipe parses and resolves. In real `debian:trixie` and `debian:forky` Docker containers, each recipe was built and started as a normal user under Xvfb, with only the libraries each build says the host must provide installed: all 25 forky recipes and 24 of 25 trixie recipes build and open their main window (Okular and MuPDF opened a PDF, SMPlayer played a video through mpv, VLC/QDirStat Qt6 fixed after the first pass). Not checked: trixie QGIS (qgis.org redirects to a host this sandbox cannot reach), Pdfbooklet, Weasis and Zoom (local `.deb` files), WebHTTrack's browser hand-off (no browser in the container).
* **Docs & Tests:** `README.md`, `manual.md` (native recipe sets, test list). Added 5 tests (226 total).

---

## v1.0.51 (2026-12-23)
Commented source and an up-to-date change log (no behaviour change).
* **Source comments:** about 500 lines of new comments and docstrings across every module (`hostcheck.py`, `report.py`, `packager.py`, `apt.py`, `appdir.py`, `cli.py`, `recipe.py`, `apprun.py`, `drafter.py`, the `pydeb2ai` launcher), explaining the ELF structures read by hand, the dpkg status and deb822 parsing, the host-check decisions, the resolver's look-up order, the packaging tools' options and output handling, and why each AppDir step runs where it does. The module docstrings of `cli.py` (pipeline), `drafter.py` (draft steps) and `apprun.py` (AppRun modes) describe the current code; the remaining functions without a docstring got one. The text of the generated AppRun and shim scripts is untouched, so they come out exactly as in v1.0.50.
* **Checked:** the Python syntax tree of every source file, with docstrings removed, is identical to v1.0.50's; all tests pass.
* **`ai_log.md`:** a "Current State" section at the top (modules, pipeline, recipe sets, caveats, open items); release sections in one order (oldest first: v1.0.42 to v1.0.50 had been added newest first after v1.0.41); the v1.0.1/v1.0.2 headings now follow the release format.
* **Docs & Tests:** `README.md` (project layout lists `hostcheck.py` and `report.py`), `manual.md` (version, test list). Added 1 test (227 total): every module, class and function in `src/pydeb2ai/` has a docstring.

---

## v1.0.52 (2026-12-23)
Host programs get the host's environment back; pinned, checked tool downloads. Both ideas come from the study of [Anylinux-AppImages](https://github.com/pkgforge-dev/Anylinux-AppImages).
* **Host environment:** AppRun points `PYTHONHOME`, `GCONV_PATH`, `GDK_PIXBUF_MODULE_FILE`, `GSETTINGS_SCHEMA_DIR`, `GI_TYPELIB_PATH`, plugin paths, `env:` values (and `LD_LIBRARY_PATH` in native mode) at the AppDir, and every host program the app opened inherited them. Anylinux fixes this with a preload library (`anylinux.so`, which hooks `execve`); pydeb2ai stays stdlib/`sh` only: every generated AppRun (bundle_libc, native, union) first saves the host's value of each variable it may change (`PYDEB2AI_HOST_<NAME>`, names in `PYDEB2AI_HOST_ENV_VARS`, values saved by an earlier AppRun kept). New `usr/lib/pydeb2ai/host-run` puts them back (unsetting the ones the host did not have) and execs a program; `usr/bin/xdg-open` runs the host's `xdg-open` through it (a bundled one becomes `xdg-open.bundled`, used only when the host has none); `usr/lib/pydeb2ai/gio-launch-desktop`, set as `GIO_LAUNCH_DESKTOP`, does it for GLib `.desktop` launches of programs outside the AppDir. Opt-outs: `restore_host_env: false` (recipe), `PYDEB2AI_KEEP_ENV=1` (run time).
* **Pinned tools:** new `tools.py`. `appimagetool` 1.9.1, `uruntime` v0.8.5 (builder and lite header) and AppImageKit's last `AppRun` binaries, for x86_64 and aarch64, come from fixed release URLs with SHA256s in the source. The cached copy (named after the release) is checked before every use and downloaded again when damaged; a wrong download stops the build. Before: "continuous"/"latest" URLs, no check, first cached copy used forever. Tools on `PATH` or in the working directory are still used unchecked.
* **Checked:** in a `debian:trixie` container, the forky Pdfarranger recipe (`bundle_libc`, Python 3.14) built with the pinned `appimagetool` and, with `--dwarfs`, the pinned `uruntime`; both AppImages start under Xvfb. From inside the AppDir, bundled Python + bundled GLib opened a file with `xdg-open` and launched a host `.desktop` app with `Gio.DesktopAppInfo.launch_uris()`; the host program ran the host's Python 3.13. Before (same AppDir, `PYDEB2AI_KEEP_ENV=1`) both host programs got `PYTHONHOME`, `GCONV_PATH`, `GDK_PIXBUF_MODULE_FILE` and AppDir-first `PATH`, and the host Python stopped with "Failed to import encodings module"; now both see the host's `PATH` and none of the AppImage's variables.
* **Docs & Tests:** `README.md`, `manual.md` (new sections, `restore_host_env`, `PYDEB2AI_KEEP_ENV`, test list), `examples/example.yml`. Added 17 tests (244 total) in `tests/test_v1052.py`; three older tests now mock the pinned downloads instead of fetching real files.

---

## v1.0.53 (2026-12-23)
Exclude lists reviewed for the t64-era suites; the host check keeps source families whole; `bundle_libc` keeps all of glibc.
* **Review:** both lists were checked against the trixie, forky, resolute and noble `Packages` indexes and trixie's `Contents`, and against dry runs of 71 verified recipes. `data/excludelist` was still byte-for-byte pkg2appimage's list; 15 of the 59 names in `data/excludedeblist` matched nothing in trixie, forky or resolute, because the resolver excludes by exact name and t64-era dependencies name the new packages (`libasound2t64`, `libgtk-3-0t64`); the old names survive only as `Provides`, which the resolver never reaches.
* **`data/excludedeblist`:** removed `gksu`, `kde-runtime`, `libpango1.0-0`, `libegl1-mesa`, `libgl1-mesa`, `libgl1-mesa-glx`, `libwayland-egl1-mesa`; renamed `libgcc1` -> `libgcc-s1`, `libasound2` -> `libasound2t64`, `mime-support` -> `media-types`; dropped `libgtk-3-0`, `libgtk2.0-0`, `libatk1.0-0`, `libgdk-pixbuf2.0-0` (GTK, ATK and gdk-pixbuf have been bundled by every verified GTK recipe since the names stopped matching; renaming would have switched them all to the host's). Added the excludes `--draft` wrote into every recipe (`mesa-libgallium`, `libegl-mesa0`, `libglx-mesa0` in 78 recipes, the GnuPG tools in 50, `procps` in 57), the glvnd packages (`libegl1`, `libglx0`, `libgles2`, `libopengl0`, `libglvnd0`) and `mesa-vulkan-drivers`, `libpam-systemd`, `libc-bin`. Entries are grouped by kind with a header that explains exact-name matching and the host check.
* **`data/excludelist`:** `libGLESv2.so.2`, `libGLESv1_CM.so.1` added (glvnd dispatchers that must match the host's `libGLdispatch.so.0`; 11 recipes bundled them) and made host-only in the host check; `libc_malloc_debug.so.0` added, `libcidn.so.1` (gone from glibc) and the second `libgpg-error.so.0` removed; header and glibc/Mesa/Pango comments updated.
* **`--draft`:** no longer writes `exclude:` entries the global list already makes. Existing recipes keep theirs (harmless).
* **Host check, split families:** it skipped every `=` pin, but the exclude lists split source families: bundled `libpangoxft-1.0-0`/`gir1.2-pango-1.0` 1.57 ran against the host's `libpango-1.0-0` 1.56 in the resolute Inkscape and GIMP builds, and `libcairo-gobject2` was bundled against the host's `libcairo2` in 37 recipes. Now an exact pin on an excluded package whose host copy is another upstream release (or missing) bundles it, and the excluded packages of a source the check already bundled follow it on the same condition (checked again in every pass). Another Debian revision of the same upstream version is accepted. A first version that let any bundled sibling start a family also pulled in `libxcb1` (from `libxcb-render0`) and `libstdc++6` (from `libatomic1`), so only exact pins and packages the check bundled itself start one.
* **`bundle_libc`:** `LIBC_LIB_PATTERNS` now keeps `libmvec`, `libanl`, `libBrokenLocale`, `libthread_db` and `libc_malloc_debug` too, so a bundled glibc is never mixed with the host's `libmvec`.
* **Checked:** dry runs of the 71 verified recipes the sandbox can reach all resolve, with 145 fewer packages in total. In a `debian:trixie` container with the excludedeblist packages installed as the host, the resolute OBS Studio and Inkscape recipes and the native trixie gThumb recipe built with no warnings and opened their main windows under Xvfb as a normal user (OBS initialised OpenGL through the host's Mesa; it needs the host's JACK and PipeWire client libraries, as before). The Inkscape build now bundles Pango 1.57 (`an exact pin (= 1.57.0-1ubuntu0.1)`) instead of mixing it with trixie's 1.56.3.
* **Docs & Tests:** `manual.md` (Editing the Lists, host check, `bundle_libc`, test list). Added 8 tests (252 total) in `tests/test_v1053.py`; the v1.0.48 pin test now uses a host with the same upstream cairo, and the draft test expects no Mesa/GnuPG/procps excludes.

---

## v1.0.54 (2026-12-23)
darktable from a plain `--draft`, and a draft fix it showed.
* **`--draft`:** the host's time zone data (`/usr/share/zoneinfo`, `/usr/lib/zoneinfo`) no longer counts as a hardcoded `/usr` path for `binpatch_files:`. darktable 5.4.1's geotagging module reads `/usr/share/zoneinfo/zone.tab` for its time zone list; the bundle has no tzdata, so the patched module (`././share/zoneinfo/...`) found nothing. The strings sit in 16-byte `.rodata` constants, so the scan sees overlapping fragments (`/usr/share/zoneineinfo`, `/usr/lib/zoneinf`); the filter matches the `zonei` prefix.
* **New `verified_yml/resolute_on_trixy/Darktable-resolute.yml`:** darktable 5.4.1 from Ubuntu 26.04, the v1.0.54 `--draft` output with no hand edits (`loader_in_bin`, `binpatch_files` for `libdarktable.so` and `darktable-rs-identify`, helpers auto-wrapped).
* **Checked:** built with v1.0.54 in a `debian:trixie` container with a desktop library set (no warnings). As a normal user under Xvfb: the GUI opens a JPEG in the darkroom, the lighttable opens, `darktable-cli` exports a PNG, the bundled lensfun database is loaded (strace), and geotagging reads the host's `zone.tab` (strace; before the fix it looked inside the AppDir). Not checked: RAW files (no sample reachable), OpenCL on a real GPU.
* **Docs & Tests:** `README.md`, `manual.md` (darktable recipe, draft note, test list). Added 2 tests (254 total); the Mesa exclude test accepts a recipe that leaves all three to `data/excludedeblist` (plain drafts since v1.0.53 do).

---

## v1.0.55 (2026-12-23)
A smoke test after each build (item 2 of the 2026-12-23 Anylinux-AppImages study, their `--test`).
* **New `smoketest.py`, build phase 5:** after packaging, `<app>.AppDir/AppRun` (the same files as the AppImage, no FUSE needed) runs for 10 s on a private `Xvfb` display (`-displayfd`, so no display-number race), under `dbus-run-session` when it exists, with a throw-away `HOME`/XDG dirs (deleted afterwards), no `WAYLAND_DISPLAY`, no desktop session bus and no saved `PYDEB2AI_HOST_*` values; as root, `QTWEBENGINE_CHROMIUM_FLAGS=--no-sandbox`. Then every process of its session, and every AppDir program that left the session (`setsid` daemons), gets SIGTERM, then SIGKILL. The output goes to `<app>/smoke-test-output.log` (last 40 lines in the debug log). It only logs: the build's exit code does not change.
* **What it reports:** still running after 10 s (INFO); quit with a non-zero code or a signal (WARNING; `dbus-run-session`'s 128+N is mapped back to the signal); quit with 0 (INFO, normal for command-line tools); loader errors in the output (`error while loading shared libraries`, `symbol lookup error`, `undefined symbol`, `version ... not found`: WARNING, even if the window stayed up); softer lines (module or Qt platform plugin not loaded, Python traceback, crash message: INFO).
* **Libraries from the host:** the study suggested `LD_DEBUG=libs`; instead the test reads `/proc/<pid>/maps` of the app's processes twice a second (a process counts when its program or any mapped library is in the AppDir, so a native recipe's script under the host's `python3` counts and `dbus-daemon`/at-spi do not). Files are named by their `DT_SONAME` (the ELF reader in `report.py` now returns it). Expected and not reported: drivers (`dri/`, `gbm/`, `libGLX_*`, `libEGL_*`, `libvulkan_*`, `libgallium`, `libdrm_*`, ...), glibc's NSS modules, glibc without `bundle_libc`, `data/excludelist` and the host check's host-only sonames, libraries of packages the exclude lists leave out, host programs, and, repeated until nothing changes, everything those need (`DT_NEEDED`) or are known to `dlopen()` (libX11 -> libXcursor). The rest is a WARNING with paths; files in module subdirectories (GIO modules, gvfs, gdk-pixbuf loaders) are an INFO line instead. Under `bundle_libc`, a host `libc.so.6`/`ld-linux` in an app process is always a WARNING.
* **Skipped (INFO):** no `Xvfb`, `--arch` for another architecture, `--no-smoke-test`, `--smoke-test-seconds 0`, `smoke_test: false` (new recipe key, default true). The timing summary has a `smoke test` phase. Zombie processes (a container's init that never reaps) are ignored.
* **Found on the way:** `compile_schemas_and_mime()` skipped GLib schemas silently when `glib-compile-schemas` was missing. The first smoke test of the native trixie gThumb in a container without `libglib2.0-bin` showed it: gThumb died at once ("Settings schema 'org.gnome.gthumb.browser' is not installed", SIGTRAP). The build now logs a WARNING naming `libglib2.0-bin`.
* **Checked:** in a `debian:trixie` container with the excludedeblist packages, `xvfb` and `dbus` installed, built as a normal user: Inkscape, OBS Studio, darktable and Kate (resolute, `bundle_libc`) and VLC, gThumb, Pdfarranger and Okular (native trixie) all ran for 10 s and were stopped with nothing left behind. Reports: OBS prints its optional `dlopen()`s (DeckLink, NVENC, libvlc) as INFO; VLC loads `libv4l2.so.0`/`libv4lconvert.so.0` from the host (WARNING: VLC's v4l2 capture module opens them at run time when present, so on a host without `libv4l-0` capture loses libv4l's format conversion); GIO/gvfs modules from the host appear as INFO. An Inkscape AppDir with `libinkscape_base.so` deleted gives `WARNING ... quit after 0.5 s with exit code 127` plus the loader line. Each test adds about 13 s to a build (10 s run, Xvfb start, stop).
* **VLC recipes:** `trixy_on_trixy/Vlc.yml` and `forky_on_forky/Vlc.yml` add `libv4l-0t64` (with `libv4lconvert0t64`), which VLC's v4l2 module opens at run time; the user's trixie build showed the warning, and the rebuilt trixie VLC has none (forky checked with a dry run).
* **Docs & Tests:** `README.md`, `manual.md` (new section "Smoke Test After Each Build", CLI options, `smoke_test` key, optional host tools, build lifecycle, test list), `examples/example.yml`. Added 15 tests (269 total): `tests/test_v1055.py` (output scan, host-library classification, private environment, options, schema-compiler warning, real runs under Xvfb when it is installed) and one in `tests/test_pipeline.py`; the pipeline tests now mock the smoke test.

## v1.0.56 (2026-12-23)
Parallel downloads (item 4 of the v1.0.45 improvement study: the user's first Kdenlive build spent 3m56 of 4m50 in APT, 656 sequential downloads) and Dia recipes.
* **`.deb`s:** `AptResolver._acquire_entry()` no longer downloads; it queues every `.deb` that is not cached (`pending`). `cli.run_build()` calls the new `download_pending(jobs)` once the tree and the package half of the host check are resolved (the resolution only needs the index, never the files), so packages the host check bundles back are in the same batch. A `ThreadPoolExecutor` runs up to `jobs` downloads; each worker checks the file's SHA256 as soon as it arrives (v1.0.47 rules unchanged: a mismatch removes the file and stops the build with `ChecksumMismatchError`; a bad cached file is still downloaded again). The first error cancels the files not started yet and waits for the running ones (`download_file()` already never leaves a partial file). A network error is tried twice more after a pause (`DOWNLOAD_RETRIES`), with a WARNING. `active_debs` keeps the resolution order, so extraction order is unchanged. Log: `Downloading N .deb(s) (X MiB), 6 at a time...`, `DOWNLOADED [i/N]: url` per file (was `DOWNLOADING: url` before each), `Downloaded N .deb(s) (X MiB) in T s`; the index's `Size:` is now parsed for this.
* **Indexes:** `fetch_index_dir()` is split into the state-free `read_index_dir()` and `_register_index()`. `update_from_sources()` reads every index dir of every line in parallel, then adds them in source-line order, so the index (and which entry wins a version tie) is the same as before; the v1.0.46 stop on an unreachable source and the WARNING for a missing component are unchanged. `--draft` gets the parallel indexes too.
* **`-j N` / `--jobs N`:** default 6 (`DEFAULT_DOWNLOAD_JOBS`), `1` = one by one as before, `0` refused. GitHub release assets and `ingredients.debs` URLs (a few files) stay sequential.
* **Measured in the sandbox** (APT phase of `resolute_on_trixy/Kdenlive-resolute.yml`, 640 `.deb`s, 307 MiB, empty cache, through the sandbox proxy): `--jobs 1` 295 s (indexes 10.6 s, debs 285 s), `--jobs 6` 57 s (5.7 s, 51 s), `--jobs 12` 30 s (4.8 s, 25 s).
* **Dia recipes (user's request):** `trixy_on_trixy/Dia.yml` (native, Dia 0.98+git20250126, `dia-shapes` added) and `forky_on_trixy/Dia-forky.yml` (`bundle_libc`, Dia 0.98+git20261122, `binpatch_files` for `usr/bin/dia` and the plug-ins, `python3` for the Python plug-ins), both from `--draft dia` with `dia-shapes` and the Mesa excludes added. Built in a `debian:trixie` container (excludedeblist packages, `xvfb`, `dbus`, normal user): trixie 136 `.deb`s (51 MiB) downloaded in 3.4 s, forky 164 (68.5 MiB) in 4.9 s, the forky host check bundled Pango, cairo and Fontconfig back in the same batch; both `Warnings: none`, smoke test still running after 10 s, and screenshots show the main window. The trixie container lacks `librsvg2-common`, so the host's pixbuf cache (used by native AppRuns) had no SVG loader there (a GTK warning about `bullet-symbolic.svg`); a trixie desktop has it.
* **Docs & Tests:** `README.md`, `manual.md` (`--jobs`, build lifecycle, test list), this file. Added 14 tests (283 total): `tests/test_v1056.py` (queue then download, concurrency limit, order, `--jobs 1`, mismatch and persistent errors stopping the queue with no partial file, retries, cache, `--dry-run`, `Size:`, parallel indexes equal to sequential, unreachable source, `--jobs` option) and the Dia recipes in `tests/test_recipe.py`; `tests/test_v1047.py` and `tests/test_apt.py` call `download_pending()` / `read_index_dir()`.

---

## v1.0.57 (2026-12-23)
Exclude lists in `[sections]`, read by the code; legacy comments removed (set D of the exclude-list review, the user's request).
* **Format:** still plain text with `#` comments (the user requires comments, so JSON was out; TOML would need Python 3.11). A `[name]` line starts a section. `read_list_file()` skips headers, so every existing reader sees the same entries; the entries themselves are unchanged (checked: the same sets before and after).
* **Sections with rules:** new `lists.py`. `excludedeblist [glibc]` replaces `apt.LIBC_DEBS`' literal and `hostcheck._LIBC_DEBS`; `excludedeblist [graphics]` replaces the `_HOST_ONLY_DEB_RE` pattern (it only ever mattered for listed packages); `excludelist [glibc]` replaces the `LIBC_LIB_PATTERNS` regex (now the set `LIBC_LIBS`); `excludelist [graphics]` + `[audio]` replace the literal `HOST_ONLY_SONAMES`. The host check also never bundles a `-dev` package (`libc6-dev` used to be in the glibc tuple). Built-in defaults cover a list without the section.
* **Grouping:** excludedeblist `[system]`, `[gnupg]`, `[glibc]`, `[development]`, `[graphics]`, `[desktop]`, `[gstreamer]`, `[libraries]`; excludelist `[glibc]`, `[graphics]`, `[audio]`, `[display]`, `[fonts]`, `[base]`.
* **Comments:** pkg2appimage's history removed (Fedora 23/25, Antergos, openSUSE Leap 42, KDE neon and Chrome OS reports, the abi-laboratory link, the libselinux mock recipe, about 40 commented-out entries); each section and each unusual entry keeps one current reason, and a closing line names what is bundled on purpose. excludelist went from 269 to 89 lines, excludedeblist from 111 to 107.
* **Checked:** dry runs of the verified recipes give the same package lists as v1.0.56; a `debian:trixie` build gives the same host-check decisions.
* **Docs & Tests:** `README.md` (layout), `manual.md` (Editing the Lists: format and rule sections, test list). Added 7 tests (290 total) in `tests/test_v1057.py`; `tests/test_v1053.py` uses `LIBC_LIBS`.

---

## v1.0.58 (2026-12-23)
The smoke test no longer warns about what the host's own plugins load.
* **Found:** the user's trixie build of the forky Font Manager recipe (v1.0.57) warned "loaded from the host but neither bundled nor left to the host by the exclude lists: `libFcitx5GClient.so.2`, `libibus-1.0.so.5`". GTK 4 loads the desktop's input-method modules (`gtk-4.0/4.0.0/immodules/libim-fcitx5.so`, `libim-ibus.so`) from the host, as intended; the libraries those modules need came from the host too, but nothing counted them as expected, so every GTK 4 app on a desktop with fcitx5 or ibus would show the warning.
* **Fix (`smoketest.classify_host_libs`):** files in a subdirectory of a host library dir (plugins and modules, already reported on their own INFO line) now count as needers in the closure of expected libraries, like the exclude lists' libraries do. The modules themselves stay on the INFO line; host glibc under `bundle_libc` is still a problem; a library that only bundled code loads with `dlopen()` is still a WARNING.
* **Checked:** in a `debian:trixie` container with `fcitx5-frontend-gtk4` and `ibus-gtk4` installed, the forky Font Manager recipe built with v1.0.57 shows the user's warning; with v1.0.58 the same build ends with "Warnings: none", and both modules are still listed on the INFO line.
* **Docs & Tests:** `manual.md` (smoke-test output, test list). Added 2 tests (292 total) in `tests/test_v1058.py`; the v1.0.55 classification test gains an ibus module.

---

## v1.0.59 (2026-12-23)
Ideas 1 and 2 of the [sharun](https://github.com/VHSgunzo/sharun) study (the user's "ok"): a Qt6 `qt.conf`, automatic plugin/data-dir variables, and a report of compiled-in `/usr` paths.
* **Qt6 `qt.conf` (`appdir.configure_qt_conf`, `qt6_conf_text`, `qt6_conf_dirs`):** sharun's `lib4bin` writes `qt.conf` for every Qt; pydeb2ai only did for Qt4/5 (`Prefix` in `usr/bin`), and Qt6 recipes set `QT_PLUGIN_PATH`, `QML_IMPORT_PATH` and three `QTWEBENGINE*` paths by hand. Checked first in an `ubuntu:26.04` container (Qt 6.10.2, `qtpaths --query`): without `qt.conf` every path is the host's `/usr/...`; with one next to the real `ld-linux` (started through the `lib64` symlink) Qt reads it, because `/proc/self/exe` follows the link. When `libQt6Core.so.6` is bundled the build now writes it in `usr/bin` and next to every bundled loader's real file. `Prefix` is AppDir/usr; `Libraries`, `ArchData`, `LibraryExecutables`, `Binaries`, `Data` point into the bundle only when it has the directory (`Data` only with `share/qt6/resources`), `Translations` only when the bundle has `qtbase_*.qm` (QtWebEngine ships only its locales there, and the host's Qt translations must not be lost). `Plugins` and `QmlImports` keep the host's directories as a fallback: Qt 6's `QFactoryLoader` prefers the plugin built for its exact version whatever the order and ignores platform (QPA) plugins of another minor version, so the host's input-method plugins (fcitx5) still load while the bundled ones win.
* **Qt6 defaults (`appdir.qt6_env_defaults`):** `QT_PLUGIN_PATH` and `QML_IMPORT_PATH` for the bundled `qt6/plugins` and `qt6/qml`, `QTWEBENGINE_LOCALES_PATH` for bundled WebEngine locales. A recipe's `env:` wins. `--draft` no longer writes any of these, nor `QTWEBENGINEPROCESS_PATH`/`QTWEBENGINE_RESOURCES_PATH` (qt.conf finds them); it keeps `QTWEBENGINE_DISABLE_SANDBOX`.
* **Plugin/data-dir defaults (`appdir.PATH_ENV_DEFAULTS`, `path_env_defaults`):** from sharun's table, the entries that fit pydeb2ai (bundled libraries whose modules would otherwise be looked up in the host's `/usr`): `GEGL_PATH`, `BABL_PATH`, `TCL_LIBRARY`, `TK_LIBRARY` (Debian's `usr/share/tcltk`), `LIBDECOR_PLUGIN_DIR`, `IMLIB2_LOADER_PATH`, `IMLIB2_FILTER_PATH`, `FOLKS_BACKEND_PATH`, `MAGIC` (only with a bundled libmagic). Set only for non-empty bundled dirs; `env:` wins. Not taken from sharun on purpose: `GIO_MODULE_DIR`, `GTK_PATH`, PipeWire/SPA dirs (pydeb2ai uses the host's modules: `glib-networking`, `gvfs`, PipeWire are excluded), Vulkan ICD/NVIDIA EGL/`LIBVA`/`GBM` handling (Mesa is the host's), CA-certificate, xkb and fontconfig fallbacks for non-Debian hosts, `TEXTDOMAINDIR` (would also reach host shell scripts the app starts).
* **Compiled-in `/usr` report (`report.compiled_usr_paths`, `log_compiled_usr_paths`):** every bundled ELF file is searched for `/usr/lib|libexec|share/...` strings naming a directory the AppDir has; such a file reads the host's copy, never the bundle's. Directories an AppRun variable covers (`env:` and defaults, `$HERE/...` values), and those AppRun, `qt.conf`, `XDG_DATA_DIRS` or the host handle (`_COMPILED_USR_HANDLED`: GStreamer, gdk-pixbuf, typelibs, gconv, GIO modules, libheif, icons, MIME, schemas, time zones, systemd/udev, ...), are left out. INFO lines split by the building host: dirs it lacks one per line with the files (the feature finds nothing), the rest on one line. Replaces the planned `/usr/share/locale` report (it shows up in the second group). Adds about 2 s to the Kate prepare phase.
* **Recipes:** `resolute_on_trixy/Kate-resolute.yml` without `QT_PLUGIN_PATH`/`QML_IMPORT_PATH`, `forky_on_trixy/GhostWriter.yml` without `QT_PLUGIN_PATH` and the three `QTWEBENGINE*` paths, `resolute_on_trixy/Gimp-resolute.yml` without `GEGL_PATH`/`BABL_PATH`. The other recipes keep their lines (same values, recipe wins).
* **Checked in a `debian:trixie` container** (excludedeblist packages, `libopengl0`, `xvfb`, `dbus`, normal user): Kate (resolute, `loader_in_bin`) built with qt.conf in `usr/bin` and `usr/lib/x86_64-linux-gnu`, smoke test still running after 10 s, `Warnings: none`; with `QT_DEBUG_PLUGINS=1` Qt searched the bundled `qt6/plugins` and loaded its xcb, SVG and image-format plugins. GhostWriter (forky): qt.conf `LibraryExecutables`/`Data` point into the bundle, the WebEngine preview ran its JavaScript (the known "React is not defined" message only), smoke test still running. GIMP (resolute): AppRun sets `GEGL_PATH`/`BABL_PATH`, Python plug-ins registered, no "GEGL operation missing", still running after 10 s. Native trixie Qpwgraph: `usr/bin/qt.conf`, still running after 10 s. Report findings worth a look: Kate's `libKF6KIOCore` and `kded6` name `/usr/lib/x86_64-linux-gnu/libexec` (KIO workers) and GhostWriter's `pandoc.bin` `/usr/share/pandoc`, which a host without KDE or pandoc lacks.
* **Docs & Tests:** `README.md`, `manual.md` (draft, lifecycle, Automatic Shims, GhostWriter and GIMP patterns, build report lines, test list), this file. Added 9 tests (301 total) in `tests/test_v1059.py`; two `--draft` Qt6 tests in `tests/test_drafter.py` now expect no Qt path variables, and the GIMP recipe test expects no `GEGL_PATH`/`BABL_PATH`.

## v1.0.60 (2026-12-23)
The KDE helper lookup the v1.0.59 report pointed at (Kate's `libKF6KIOCore` and `kded6` name `/usr/lib/x86_64-linux-gnu/libexec`), checked on trixie without KDE (the user's "yes").
* **What KDE Frameworks look up there (KIO, KCoreAddons, KConfig, Purpose, KCrash sources):** `kioworker` through `KLibexec::kdeFrameworksPaths`, which tries the app's directory, Qt's `LibraryExecutables`, then `libexec/kf6` next to the library holding the code (the bundled `libKF6KIOCore`), before the compiled-in path; `kioexec` from `applicationDirPath()`, then only the compiled-in path; `kdesu` at the compiled-in path, then `PATH`; `kconf_update` (KConfig) and `purposeprocess` (Purpose's `ProcessJob`) only at the compiled-in path; `drkonqi` (KCrash) only at host paths. The KF6 strings are `QStringLiteral`s, stored as UTF-16, which the v1.0.59 report and the v1.0.47 named-helper search did not read.
* **Checked in a `debian:trixie` container without KDE** (no `/usr/lib/x86_64-linux-gnu/libexec`; the host packages each build lists; `strace -f`): resolute Kate opened a local file and `http://127.0.0.1:8765/remote.txt` (an out-of-process `kioworker`, run from the bundle); trixie and forky Okular opened the same URL the same way; forky Okular's File > Share > Copy to Clipboard said "Document shared successfully" and Send via Email failed only for want of a mail client, both with the plugin loaded in-process (no `purposeprocess`). None of the three called `kconf_update` (no `usr/share/kconf_update`). So nothing broke; only `kioexec` (opening a remote file in an app that takes local files only) would have been the host's, or missing.
* **`kioexec` link (`appdir.link_kf_kioexec`):** when `usr/lib/<triplet>/libexec/kf6/kioexec` (or `kf5`) is bundled, a relative symlink to it goes into every `qt6_conf_dirs` directory: `usr/bin` and the real bundled loader's directory (Qt's `applicationDirPath()` under `bundle_libc` without `loader_in_bin`). Never over an existing file. Runs after `loader_in_bin`, so the auto-wrap passes never see the link. Checked: the bundled Kate's `usr/bin/kioexec "sh -c \"cat %f > got.txt\"" http://...` downloaded the file and ran the command (rc 0). Relocating the whole `libexec/kf6` prefix (the WebKitGTK way, UTF-8 and UTF-16) was tried first and worked, but it needs `cd "$HERE/usr"` in every KDE app's AppRun for helpers these apps never start, so it was dropped.
* **Report (`report.utf16_usr_strings`, `compiled_usr_paths`, `helpers_named_in_binaries`):** the compiled-in `/usr` path search and the named-helper search also read UTF-16LE strings. On forky Okular this adds `libKF6ConfigCore`/`libKF6Purpose` to the `libexec` line and finds `libqca-qt6`'s `/usr/lib/x86_64-linux-gnu/qca-qt6` (QCA crypto plugins; not looked at further). `usr/lib/<triplet>/libexec` is left out when only KDE Frameworks files (`libKF5*`/`libKF6*`, `kded5`/`kded6`) name it, so Kate's report no longer shows it.
* **Not changed:** recipes; Kdenlive and Krita were not rebuilt (same resolute KF6 and `loader_in_bin` as Kate).
* **Docs & Tests:** `README.md`, `manual.md` (Automatic Shims, build report lines, test list), this file. Added 7 tests (308 total) in `tests/test_v1060.py`.

---

## v1.0.61 (2026-12-23)
The two open items from the sharun study, and the Qt6 recipe clean-up the v1.0.59 build made possible (the user's "yes").
* **Recipes:** 15 recipes lose the Qt6 lines the build sets itself since v1.0.59 (same values): `QT_PLUGIN_PATH` (`qt6/plugins`), `QML_IMPORT_PATH`, and the three `QTWEBENGINE*` paths. forky_on_forky: Sigil, GhostWriter, Qpwgraph, Qdirstat, VLC, Okular; forky_on_trixy: Okular, Qpwgraph; resolute_on_trixy: Kdenlive, Krita, OBS Studio; trixy_on_trixy: Sigil, GhostWriter, Qpwgraph, Okular. Five end up with no `env:` at all; each carries a one-line comment instead. Qt5 paths (trixie VLC, QDirStat, SMPlayer, Mumble, QGIS, Hardinfo2) and Zoom's own `usr/bin/Qt/plugins` stay: the build only sets Qt6 defaults.
* **Fix found by these builds (`appdir.qt6_conf_dirs`, `_qt6_programs`):** in a native AppDir each program is started directly, so Qt reads `qt.conf` from that program's own directory. The native trixie GhostWriter's `QtWebEngineProcess` (`usr/lib/qt6/libexec`) found no `qt.conf` and looked for its resources in the host's `/usr/share/qt6` ("could not find any"), and Sigil's real program is `usr/lib/x86_64-linux-gnu/sigil/sigil`. `qt.conf` now also goes next to every dynamically linked program that links a Qt6 library. Under `bundle_libc` the loader's directory still decides; the extra files are harmless there.
* **Host `LD_PRELOAD` dropped under `bundle_libc` (`apprun._SH_DROP_HOST_LD_PRELOAD`, from sharun):** after AppRun saved the host's value, it unsets `LD_PRELOAD` unless `PYDEB2AI_KEEP_LD_PRELOAD=1`. Preloaded host libraries (gtk3-nocsd, gamemode, MangoHud, a Steam overlay) were built for the host's glibc and toolkit but would be loaded by the bundled loader with the bundle's libraries. Host programs the app opens get the value back through the v1.0.52 helpers; a recipe's own `LD_PRELOAD` in `env:` is exported later and still applies. Native and `union:` AppRuns are unchanged (the host's glibc runs there).
* **`APPIMAGE_DEBUG_LOG` lists the environment (sharun's `SHARUN_PRINTENV`):** the `bundle_libc` AppRun's debug block adds `--- environment ---` and `env | LC_ALL=C sort`, after AppRun's changes.
* **`pandoc_datadir` (`appdir.PATH_ENV_DEFAULTS`):** the user's trixie check found GhostWriter's preview empty. With the Pandoc preview processor, the forky pandoc printed "Could not find data file '/usr/share/pandoc/data/abbreviations'": Debian's pandoc names `/usr/share/pandoc` (the v1.0.59 report listed it, and it was wrongly called harmless), and the user's host has no `pandoc-data`. Cabal's generated `Paths_pandoc` reads `pandoc_datadir`, so the build sets it whenever `usr/share/pandoc` is bundled (all modes). Checked in a trixie container with `Preview/lastUsedExporter=Pandoc`: forky_on_trixy and trixy_on_trixy GhostWriter preview a new document; before, the error above. MultiMarkdown and cmark previews were never affected.
* **GhostWriter recipes drop `libtext-multimarkdown-perl`** (the user's choice): it is the Perl Text::MultiMarkdown 1.0.35, so GhostWriter treats it as MultiMarkdown < 6 and passes `--smart` when smart typography is on, which the Perl script reads as a file name ("Cannot find file --smart"); the same on a normal Debian install. The bundled Perl goes with it. Also found on the user's machine: GhostWriter 26.04 (forky) leaves a new document's preview blank when Auto save is off (`[Save] autoSave=false`); trixie's 24.12 does not. App behaviour, no packaging fix.
* **Checked in `debian:trixie` and `debian:forky` containers** (excludedeblist packages, `xvfb`, `dbus`, normal user): all 15 changed recipes built and the smoke test found each app still running after 10 s; `qt.conf` lands in `usr/bin`, the loader dir, `usr/lib/qt6/libexec` and `sigil/` as expected, and no app printed the WebEngine "could not find any" resources error after the fix. Remaining warnings are older than this release: Python modules Krita and Sigil scripts import (`rope`, `css_parser`, `html5lib`), `libvulkan.so.1` that QtWebEngine loads from the host, and the container's missing `glib-compile-schemas` (Kdenlive). Runtime check on the forky_on_trixy Okular AppDir with `LD_PRELOAD=libz.so.1`: the debug log's environment has no `LD_PRELOAD`, `PYDEB2AI_HOST_LD_PRELOAD` holds the host value, `QT_PLUGIN_PATH` points into the AppDir.
* **Docs & Tests:** `README.md`, `manual.md` (runtime variables, GhostWriter pattern, test list), this file. Added 9 tests (317 total) in `tests/test_v1061.py` (`sh -n`, LD_PRELOAD dropped/kept/recipe value/saved for host programs, sorted environment in the debug log, `qt.conf` next to Qt6 programs, no recipe repeating the build's Qt6 values, Qt5/Zoom paths kept, `pandoc_datadir` for a bundled pandoc-data); the Kdenlive recipe test expects no `QML_IMPORT_PATH`.

## v1.0.62 (2026-12-23)
Shotcut from a plain `--draft` (the user's "ok start"), to test what changed since darktable (v1.0.55 to v1.0.61).
* **Plain draft:** `--draft shotcut --dist resolute --host trixie` (26.1.30+ds-2ubuntu1) built and started in a `debian:trixie` container: `loader_in_bin` (Shotcut builds `melt-7`'s path from `applicationDirPath()`), `binpatch_files: usr/bin/shotcut`, the Qt6 `qt.conf` and MLT/frei0r defaults, `melt-7` auto-wrapped. A clip opened and played, and export ran the bundled `melt-7`. Two gaps: Qt printed "QSqlDatabase: can not load requested driver 'QSQLITE'" (Shotcut's thumbnail database; the drivers are only Recommends of `libqt6sql6`), and Shotcut's `ffmpeg`/`ffprobe` jobs (Convert, Reverse, screen capture, subtitles, `FfmpegJob`, `FfprobeJob`) use `QFileInfo(applicationDirPath(), "ffmpeg")`, never `PATH`; Ubuntu's package does not depend on FFmpeg, so `usr/bin/ffmpeg` was missing.
* **`--draft` (`drafter._QT_SQL_DRIVERS`, `_SIBLING_PROGRAM_PACKAGES`, `DebInspection.qt_sql_drivers`, `.sibling_programs`):** driver names (`QSQLITE`, `QPSQL`, ...) in the inspected ELF files add `libqt6sql6-sqlite` (Qt5 `libqt5sql5-sqlite`) when the app links Qt SQL; server drivers become commented-out suggestions. Whole NUL-delimited strings `ffmpeg`, `ffprobe`, `mediainfo` in files that look up their own executable (`_SELF_EXE_RE`) add `ffmpeg`/`mediainfo`. A table rather than every package name: matching all bare strings of `usr/bin/shotcut` against resolute's package names gave 54 hits (`file`, `time`, `black`, `delta`...). Other resolute drafts checked: Krita (`libkritaui` names `ffmpeg`; Krita only Suggests it, and also searches `PATH`) and digiKam now get `ffmpeg`, Kate gets the SQLite driver (`katesqlplugin`); Kdenlive, OBS and Audacity drafts are unchanged. Verified recipes were not changed.
* **Smoke test (`smoketest.missing_host_libraries`, `left_to_host_check`, `SmokeResult.missing_host_libs`):** in the build container without `libjack.so.0`, MLT printed "failed to dlopen .../libmltavformat.so (libjack.so.0: cannot open shared object file)", only an INFO line, and the build said "Warnings: none" although Shotcut could open no media. Now a "cannot open shared object file" line naming a library that the bundle lacks and the exclude lists leave to the host (`data/excludelist`, host-only sonames, excluded packages) is a WARNING. Unknown libraries (`libDeckLinkAPI.so`) stay INFO. Kdenlive has the same JACK dependency through MLT.
* **Recipe:** `verified_yml/resolute_on_trixy/Shotcut-resolute.yml`, the v1.0.62 draft with header comments only.
* **Checked in a `debian:trixie` container** (excludedeblist packages, `xvfb`, `dbus`, `libjack-jackd2-0`, normal user, `SDL_AUDIODRIVER=dummy` for playback without a sound server): the v1.0.62 draft built (252 MB, smoke test still running after 10 s); a test clip opened and played; Export wrote an MP4 through `melt-7`; Properties > Convert ran the bundled `ffmpeg` and wrote the file; `db.sqlite3` was created with no QSQLITE message. Without `libjack-jackd2-0` the new WARNING appears. Not checked: real audio, hardware encoding, Glaxnimate and Whisper (separate programs Shotcut looks for; not packaged or optional).
* **Docs & Tests:** `README.md`, `manual.md` (draft, smoke test lines, Shotcut pattern, test list), this file. Added 10 tests (327 total) in `tests/test_v1062.py`; the recipe count test expects 82.

## v1.0.63 (2026-12-23)
First part of the list offered after v1.0.62 (the user: "ok add also window and icon matching in the list"): the smoke test's window check, window and icon matching, and the pinned AppImage runtime.
* **Window check (`x11.py`, `smoketest.SmokeResult.windows`, `log_window_check`):** a small read-only X11 client (stdlib `socket`/`struct`) asks the test Xvfb twice a second for its viewable top-level windows, with size, title, `WM_CLASS` and `_NET_WM_ICON`. Xvfb runs without `-auth`, so a local client needs no cookie. A running app with no window is a WARNING; at the end the root window is read with `GetImage` and written as `<work_dir>/smoke-test-screenshot.png` (`zlib` PNG). If the display cannot be asked, one INFO line and the rest of the test goes on.
* **Window and icon matching (`smoketest.window_match`, `read_desktop_keys`; recipe key `startup_wm_class:`, `appdir.set_startup_wm_class`):** docks match windows to launchers by `WM_CLASS` and `StartupWMClass=`, falling back to the `.desktop` file name, which AppImage integrators change. A match by `StartupWMClass=` is INFO, a match by file name only is INFO with the suggested `startup_wm_class:` line, no match is a WARNING with it. The suggestion is the class of the biggest window. The new key writes `StartupWMClass=` into `[Desktop Entry]` (replacing an old value, never in `[Desktop Action]` groups) right after desktop validation.
* **Icon report (`appdir.desktop_icon_report`):** after `.DirIcon`: missing or absolute `Icon=` is a WARNING; no hicolor copy, or only bitmaps under 128 px without an SVG, is INFO.
* **Pinned runtime (`tools.runtime_name`, `packager.ensure_runtime_file`):** `appimagetool` gets `--runtime-file` with type2-runtime `20251108` (SHA256-pinned, x86_64 and aarch64; the newest dated tag besides "continuous"). `PYDEB2AI_RUNTIME_FILE` picks another file.
* **Checked in a `debian:trixie` container** (normal user, `xvfb`, `dbus`, the host libraries the builds list): Font Manager (trixie) showed its window after 1.0 s and matches `com.github.FontManager.FontManager.desktop` through its `StartupWMClass=font-manager`; qpwgraph (trixie) showed its window after 0.5 s with `WM_CLASS` `qpwgraph`, which matches neither its missing `StartupWMClass=` nor `org.rncbc.qpwgraph.desktop`, so it gets the WARNING with `startup_wm_class: qpwgraph`. The screenshots show the real windows. Both AppImages were packaged with the pinned runtime (downloaded and SHA256-checked once).
* **Docs & Tests:** `README.md`, `manual.md` (new section, key table, pinned runtime, test list), `examples/example.yml`, this file. Added 17 tests (344 total) in `tests/test_v1063.py`; the packager tests mock the runtime download.

## v1.0.64 (2026-12-23)
Second part of the list: the bundle manifest with `--outdated`, and the shared `.deb` cache.
* **Manifest (`manifest.build_manifest`, `write_manifest`):** written in the prepare phase right after `post_script:` (so a recipe script cannot remove it) as `usr/share/pydeb2ai/manifest.json`: format 1, generator, UTC build time, host OS, app and version, recipe path and text, arch, dist, `bundle_libc`, source lines (`build_sources_list`, PPAs expanded), every `AptResolver.entries` package (name, version, source, SHA256, URL or `local`, `pinned` for `name=version`), and `other_debs` (active `.deb`s with no index entry). Plain JSON: machine data, not edited by hand (the comment rule is for the exclude lists).
* **`--outdated PATH...` (`cli.run_outdated`, `manifest.check_outdated`, `log_outdated`):** AppImage files are asked with `<AppImage> --appimage-extract usr/share/pydeb2ai/manifest.json` in a temp dir (type2 runtime and uruntime both take a path pattern); directories give their `*.AppImage`, or an AppDir its manifest. One `AptIndex` per (source lines, arch). Newer version -> WARNING with the rebuild command; pinned/gone/unchecked -> INFO. Exit code 1 only when nothing could be checked.
* **Shared cache (`AptResolver(shared_cache=)`, `_take_from_shared`, `_add_to_shared`, `apt._link_or_copy`, `prune_shared_cache`):** only SHA256-checked remote `.deb`s; taking re-checks the SHA256 and touches the mtime (the prune clock); an app's existing cached `.deb` is added on its next build; files unused for 90 days are pruned after each APT phase. `--deb-cache DIR`/`PYDEB2AI_DEB_CACHE`, `--no-deb-cache`. The per-app `./<app>/` cache and its indexing are unchanged.
* **Checked in a `debian:trixie` container** (one cache dir for both builds): Font Manager downloaded 202 `.deb`s; gThumb right after took 96 of its 130 from the shared cache and downloaded 34. `--outdated /w/out/` read both manifests out of the AppImages (pinned runtime's `--appimage-extract`), read the trixie, security, updates and backports indexes once, and reported both up to date (202 and 130 packages). gThumb's window matched `org.gnome.gThumb.desktop` only by file name (class `Org.gnome.gThumb`).
* **Docs & Tests:** `README.md`, `manual.md` (two new sections, options), this file. Added 13 tests (357 total) in `tests/test_v1064.py`.

## v1.0.65 (2026-12-23)
Last part of the list: signed APT indexes, several recipes in one run, `--lint`; plus what the release check found.
* **Signed indexes (`release.py`; `AptIndex.update_from_sources(verify=)`, `read_index_dir(expected=)`, `AptIndex.releases`):** every line's `InRelease` is fetched first (in parallel), checked with `sqv` (Debian 13's APT verifier; the `debian:trixie` image has no `gpgv`) or `gpgv`, against `[signed-by=]` or `/etc/apt/trusted.gpg(.d)`, `/etc/apt/keyrings`, `/usr/share/keyrings` (not `*removed*`; `.asc` dearmored for gpgv). Verified lines pass `{Packages URL: SHA256}` to `read_index_dir`, which tries only signed files and raises `ReleaseVerificationError` on a mismatch. A BAD signature (sqv "manipulated", gpgv `BADSIG`) stops the build; no key, no InRelease, expired `Valid-Until`, unsigned or other verifier errors are one INFO line per line. `--no-verify-release`/`PYDEB2AI_NO_VERIFY_RELEASE=1`. In a trixie container: Debian trixie + security verified with `sqv`; Ubuntu resolute "no key" until `ubuntu-keyring` was installed, then verified; deb-multimedia "no key" (its keyring package was not installed).
* **Several recipes (`cli.expand_recipe_args`, `run_batch`, `_build_info`, `_smoke_summary`):** `recipe` takes any number of files or directories; each build is the normal `run_build` with its own log; a table at the end (result, time, AppImage size, warnings, smoke test with window match). `--log` refused and `-o` must be a directory with several recipes. Exit 1 if any failed.
* **`--lint` (`lint.py`):** see the module line. Run on all 82 verified recipes: 7 recipes had `include_debs:` entries that do nothing since v1.0.53 removed them from `data/excludedeblist` (`python3`, `python3-minimal`, `libpython3-stdlib` in the Pdfarranger and Qgis recipes; `libatk1.0-0t64`, `libgdk-pixbuf-2.0-0`, `libgtk-3-0t64` in DvdStyler); removed (no build changes). A test keeps the verified recipes free of lint errors and warnings.
* **Manifest redaction (`manifest.redact`):** `user:password@` in URLs (sources, package origins, the recipe text) is written as `***@`: a private repository's token must not travel inside a shared AppImage.
* **Release check fixes:** the suite under `python:3.9-slim` (the README promises 3.9+) failed twice, both older than this release: `sys.stdlib_module_names` is 3.10+, so on 3.9 the missing-Python-module report listed `os` & co. (`report._stdlib_module_names` now reads the stdlib dir), and 3.9's glob skips dangling links, so `drop_python_sitecustomize_links` missed Ubuntu's `/etc` link (now checks each `python3*` dir). All 384 tests pass on 3.9 (17 skipped there for missing tools) and on 3.13. Window titles drop COMPOUND_TEXT escape sequences (Dia's GTK 2 title).
* **All 25 buildable trixie recipes in one run** (`debian:trixie` container, normal user, one shared cache; QGIS, Pdfbooklet, Weasis and Zoom left out as before): 25 built in 12 min; 19 kept running with a window. The other six are the container, not the bundle: GNOME Disks needs udisks, Mumble aborts without PipeWire's `client.conf`, MuPDF needs a file argument, Xsane aborts in D-Bus without SANE's daemon, Grub Customizer runs `pkexec`, WebHTTrack is a server that opens a browser. Window matching: Dia, Font Manager, HexChat and Okular match through `StartupWMClass=`; 14 matched by file name only and GhostWriter and qpwgraph not at all, so those 16 trixie recipes got `startup_wm_class:` with the class the test saw.
* **All 25 buildable forky recipes in one run** (`debian:forky` container, same setup): 25 built in 13m49s, the same six container-only stops as on trixie, and the same 16 apps without a class match with the same classes (VLC and QDirStat are Qt6 there and still report `vlc` and `QDirStat`), so the 16 `forky_on_forky` recipes got the same `startup_wm_class:` lines. The user's first v1.0.65 run (forky_on_trixy gThumb on trixie: signed index OK, pinned runtime, manifest, window after 1.1 s, `Warnings: none`) suggested the same class, so the 8 `forky_on_trixy` recipes of those apps (same forky packages) got it too. `--lint` over all recipes: 0 errors, 0 warnings.
* **Docs & Tests:** `README.md` (features, module tree), `manual.md` (several recipes, `--lint`, signed indexes, options, test list), this file. Added 27 tests (384 total) in `tests/test_v1065.py` and `tests/test_v1065_release.py` (real `gpg` keys, checked by `sqv` and `gpgv` in a trixie container).

## v1.1.0 (2026-12-23)
The first tagged release (the user's "yes" to naming it 1.1.0 and running the tests on every pull request), plus two fixes the first CI run found.
* **Release:** git tag `v1.1.0` on `main` after this change and the beginner guide (`appimage-basics.md`) are merged, and a GitHub Release with the notes from `CHANGELOG.md` and the ZIP of the tree (`pydeb2ai-v1.1.0.zip`, made with `git archive --prefix=pydeb2ai-v1.1.0/`). Versions 1.0.1 to 1.0.65 were never tagged.
* **`CHANGELOG.md`:** new, user-facing notes per release; this file stays the engineering log.
* **CI (`.github/workflows/tests.yml`):** the `unittest` suite on `ubuntu-24.04` with Python 3.9 (the oldest supported) and 3.13 (trixie's), for every pull request, every push to `main` and by hand. The runner gets `desktop-file-utils`, `dpkg-dev`, `gcc`, `gnupg`, `gpgv`, `xterm`, `xvfb` and `zstd`; tests needing anything else (`sqv`) skip themselves.
* **First CI run (ubuntu-24.04, ext4):** 2 of 387 tests failed on both Pythons, both passing in the sandbox (overlayfs). (1) `test_symlink_in_bin_is_replaced_by_copy`: AppRun's `find` fallback for the loader returns entries in directory order, so on ext4 it took the `usr/bin/ld-linux-x86-64.so.2` symlink. `_SH_FIND_LOADER` now searches `-type f` first and only then any entry; the result runs the same file (`/proc/self/exe` follows links), but the choice no longer depends on the file system, and an absolute `lib64` link to the host's loader can no longer win. (2) `test_daemon_leaving_the_session_is_stopped`: `setsid sleep 120 &` then `exit 0`; the poll saw the launcher gone while the daemon still ran the host's `setsid` in its new session (not yet `exec`'d), so it reported a quit after 0.01 s. `run_smoke_test` now waits `QUIT_GRACE_SECONDS` (0.5 s, one more poll) with nothing of the app running before it stops; `seconds` is still the time the quit was first seen.
* **Docs & Tests:** `README.md` (CI, Releases, layout), `manual.md` (version, CI, test list), this file. Added 3 tests (387 total) in `tests/test_v110.py`: the version in `__init__.py` matches `manual.md` (header, ZIP name, `--version` line), `ai_log.md` (Current State and the last section) and the first `CHANGELOG.md` entry.

## v1.1.1 (2026-12-23)
The user's Links2 build from a plain `--draft links2` (trixie on trixie) stopped in `appimagetool`: "links2{.png,.svg,.xpm} defined in desktop file but not found", hidden in 153 recap "warnings".
* **XPM icons (`appdir.ensure_diricon`):** `links2` ships only `usr/share/pixmaps/links2.xpm`, and the search took PNG and SVG files only. The last fallback now takes `<Icon>.xpm` from `usr/share/icons` or `usr/share/pixmaps`: converted to `<Icon>.png` with ImageMagick's `convert` when it is installed (thumbnailers prefer a PNG `.DirIcon`), copied as `<Icon>.xpm` otherwise (appimagetool accepts it). When no icon of that name exists at all, a WARNING says so before `appimagetool` stops (a `post_script:` may still add one).
* **Packaging-tool failures (`packager._raise_tool_failure`):** the full output of a failing `appimagetool` or `uruntime` now goes to the debug log at DEBUG; only the last 6 lines are ERROR lines (with a "last 6 of N output lines" header), and the exception, so the `FAILED` line, ends with the line that names the cause (the last one with "not found", "error", "failed", "cannot" or "missing", else the last line). Before, every line of appimagetool's architecture scan was an ERROR, and the recap showed eight of them.
* **OpenSSL CA store (`appdir.link_openssl_dir`):** the user's first v1.1.1 Links2 build asked "The server ... doesn't have a valid certificate" for every HTTPS site. libcrypto's OPENSSLDIR `/usr/lib/ssl` is `././lib/ssl` after `binpatch`, i.e. `usr/lib/ssl` in the AppDir, and only Debian's `openssl` package fills it (links to `/etc/ssl`); the user's draft build had it through the uncommented `ca-certificates` Recommends, the recipe without it did not (strace: `././/lib/ssl/cert.pem` ENOENT). Whenever a `libcrypto.so.*` is bundled, the build now adds the missing `certs`, `cert.pem`, `openssl.cnf` and `private` links the `openssl` package would (INFO `OpenSSL: linked ...`); existing entries stay. `-dump` hides the problem (it accepts a bad certificate silently): checked with `-ssl.certificates 2`, which fails without the links and loads the page with them.
* **Links2 recipe (`verified_yml/trixy_on_trixy/Links2.yml`):** the plain draft plus `startup_wm_class: Links` (the smoke test's class); no `ca-certificates`/`openssl` needed now. In a `debian:trixie` container: built (23 MB), the smoke test saw the "Links" window after 0.5 s (graphics mode through `xlinks2`, which runs `links2 -g` from the bundled `usr/bin`), `Warnings: none`, and `AppRun -ssl.certificates 2 -dump https://deb.debian.org/debian/` loaded the page.
* **Docs & Tests:** `README.md` (recipe count), `manual.md` (version, icons, `convert`, native sets, test list), `CHANGELOG.md`, this file. Added 8 tests (395 total) in `tests/test_v111.py` and `tests/test_appdir.py`.

## v1.1.2 (2026-12-24)
The user's Gnuplot and Genius builds from plain drafts (trixie on trixie) stopped with "No .desktop file found in AppDir".
* **Cause:** Debian's `gnuplot` is a metapackage for `gnuplot-qt` (or `-x11`/`-nox`), which ships `usr/bin/gnuplot-qt`, the `gnuplot_qt`/`gnuplot_x11` helpers and data, but no `.desktop` file, no icon, and no `usr/bin/gnuplot`: that link is made by `update-alternatives --install /usr/bin/gnuplot gnuplot /usr/bin/gnuplot-qt 100 --slave /usr/share/gnuplot/gnuplot.gih ...` in its `postinst`, which never runs in an AppDir.
* **Alternatives (`appdir.read_deb_control_member`, `parse_alternatives`, `apply_debian_alternatives`):** after extraction, each extracted `.deb`'s `postinst` (`dpkg-deb --info DEB postinst`, or `ar` + `tar`) is read for `update-alternatives --install LINK NAME PATH PRIO [--slave LINK NAME PATH]...` with literal paths (`shlex`, line continuations joined; paths with `$`, backticks or globs skipped). Per link the highest priority whose program is in the AppDir wins, as in dpkg's automatic mode, with its slaves whose targets are bundled; relative links, never over an existing file. The Gnuplot build also got Adwaita's `x-cursor-theme` link `usr/share/icons/default/index.theme`, which Debian makes the same way.
* **Terminal launcher (`appdir.write_fallback_desktop`, `_placeholder_icon_png`):** right before desktop validation (after `script:`, which can still add a real one), an AppDir with no `.desktop` file at all gets `<lowerapp>.desktop` (`Exec=` the `usr/bin` program named after the app, else the shortest `<lowerapp>*`; `Terminal=true`; `Categories=Utility;`) and, without an icon of that name, a 256 px RGBA placeholder PNG (a green `>_` on a dark rounded square, written with `zlib`/`struct`). No program to point at is a clear error naming `script:`. `ensure_diricon` writes the same placeholder for a `.desktop` whose icon is missing (still a WARNING), so appimagetool no longer stops there.
* **Version (`packager.extract_version_from_deb_name`):** repack markers with a number were cut to their letters only, so `6.0.2+dfsg1` became `6.0.21`. Now `+dfsg`, `.dfsg`, `+ds` and `+repack` with any number are dropped (not `+dsx`): `gnuplot-6.0.2`, and Shotcut's `26.1.30+ds` is `26.1.30`.
* **`--draft` (`DebInspection.desktop_files`):** no `.desktop` file in the app's packages adds a `# Note` (the build writes a terminal launcher and a placeholder icon). With `binpatch: true` it adds a comment that AppRun then works in `usr/`, so file names typed inside the program are relative to it. Checked: the draft-built gnuplot wrote `set output "rel.png"` into `AppDir/usr/` (a read-only mount in the AppImage), not the user's directory.
* **Gnuplot recipe (`verified_yml/trixy_on_trixy/Gnuplot.yml`):** the draft without `binpatch`; gnuplot's own variables point at the AppDir (`GNUPLOT_DRIVER_DIR`, `GNUHELP`, `GNUPLOT_PS_DIR`, `GNUPLOT_LUA_DIR`, `GNUPLOT_LIB`). In a `debian:trixie` container (normal user): built (77 MB, `gnuplot-6.0.2.glibc2.38`), `Warnings: none`, smoke test "quit by itself (exit code 0)" (stdin is `/dev/null`); from a work directory, `set output "rel.png"` wrote there, `load "colors_podo.gp"` found the bundled file, `help splot` worked, and the `qt`, `wxt` and `x11` terminals drew a 3D plot on Xvfb (screenshots checked).
* **Genius recipe (`verified_yml/trixy_on_trixy/Genius.yml`):** the user's plain `--draft genius` failed the same way (no `.desktop` file, no icon). Unchanged, it builds with v1.1.2 (7 MB, `Warnings: none`). `binpatch` stays: `usr/bin/genius` only knows `/usr/share` for `genius/gel/lib.cgel` and has no variable for it. In the container `Factors(2^32+1)` and `NumericalIntegral(sin,0,pi)` gave the right results (library loaded), and `AppRun t.gel` from a work directory ran the file; `load t.gel` at the prompt fails (cwd is `usr/`), `load /full/path/t.gel` works. Noted in the recipe header.
* **Gnome-genius recipe (`verified_yml/trixy_on_trixy/Gnome-genius.yml`):** the GTK 3 version, from the user's plain `--draft gnome-genius` built and run with v1.1.2 on their trixie machine: `Warnings: none`, window "Genius 1.0.27" after 0.5 s, still running after 10 s. It ships a `.desktop` file; the draft plus `startup_wm_class: Gnome-genius`, the class the smoke test suggested.
* **Docs & Tests:** `README.md` (recipe count), `manual.md` (version, lifecycle step 9b, icons, native sets, test list), `CHANGELOG.md`, this file. Added 15 tests (410 total) in `tests/test_v112.py`; the recipe count tests expect 86 and Gnuplot, Genius and Gnome-genius in the trixie set.
