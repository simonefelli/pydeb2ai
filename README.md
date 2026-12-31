# pydeb2ai

**`pydeb2ai`** is a clean, zero-external-Python-dependency modular Python 3 tool for converting Debian (`.deb`) packages and YAML recipes into portable Type 2 AppImages.

> **Attribution & Origin:** `pydeb2ai` is derived from [`AppImageCommunity/pkg2appimage`](https://github.com/AppImageCommunity/pkg2appimage) (originally authored by Simon Peter and AppImageCommunity contributors). It is a ground-up Python rewrite maintaining backwards compatibility with existing `pkg2appimage` YAML recipes while replacing fragile shell/sed/awk pipelines with validated YAML parsing, an in-memory Debian APT resolver, and an automated `unittest` suite.

For the full user guide, recipe reference, and troubleshooting walkthroughs, see **[`manual.md`](manual.md)** and the commented template in **[`examples/example.yml`](examples/example.yml)**. New to AppImages? **[`appimage-basics.md`](appimage-basics.md)** explains the core concepts (self-mounting images, FUSE, ELF, the libc question, the loader trick and its shims, GTK, Qt and Python bundling) without assuming deep Linux knowledge.

---

## Features

* **Zero Python package dependencies:** Runs on standard Debian Python 3 (stdlib only; no `pip` or virtualenv needed).
* **Real YAML parsing & schema validation:** Supports multiline block scalars (`|`, `|-`, `>`), one-line flow lists (`wrap_bins: [mpv]`), inline `#` comments (preserving URL fragments), legacy single-line bash commands in `script:` blocks, and catches structural mistakes like an unindented `exclude:` with exact line numbers and hints.
* **Fast in-memory APT resolver:**
  * Decompresses `Packages.xz` (preferred), `Packages.gz`, and uncompressed `Packages` in memory (`lzma`/`gzip`), avoiding noisy 404 round-trips on Debian `security`/`updates`/`backports` suites.
  * Full Debian Policy §5.6.12 version comparison (epochs `1:...` and `~` pre-release sorting).
  * Resolves `Pre-Depends`, `Depends`, `Provides` virtual packages, multi-arch `:any` qualifiers, and `|` alternatives.
  * Tracks active `.deb`s in a deduplicated set so stale cached `.deb`s never leak into fresh AppDirs.
  * Stops with a clear error when a PPA or `sources:` line can't be read, instead of quietly taking an older package from the main archive.
  * Checks every downloaded or cached `.deb` against the `SHA256:` in the APT index; a bad cached file is downloaded again, a bad download stops the build.
  * Checks each source's signed `InRelease` with the host's `sqv` or `gpgv` and APT keys, and every `Packages` file against it (v1.0.65), so the whole chain from the archive key to each `.deb` is verified; a bad signature or a changed index stops the build.
  * Downloads the `.deb`s and the APT indexes 6 at a time (v1.0.56, `-j`/`--jobs N`): the first Kdenlive build's downloads went from about 5 minutes to under 1.
  * Shares checked `.deb`s between recipes (v1.0.64, `~/.cache/pydeb2ai/debs`, hard links): a second GTK or Qt app downloads only what the first one did not have.
* **Several recipes in one run, and `--lint` (v1.0.65):** `pydeb2ai verified_yml/trixy_on_trixy/` builds every recipe of the directory and ends with a table (result, time, size, warnings, smoke test and window match per recipe). `pydeb2ai --lint RECIPE...` finds recipe lines that are wrong, do nothing (an `include_debs:` entry nothing excludes) or are no longer needed (an `env:` value the build sets by itself), without building.
* **Bundle manifest and `--outdated` (v1.0.64):** every AppImage carries `usr/share/pydeb2ai/manifest.json` (recipe, sources, every bundled package with version and SHA256). `pydeb2ai --outdated out/` reads it back from each AppImage, compares it with the sources' current indexes and lists which AppImages to rebuild for updates, and with which packages.
* **Opt-in `glibc` bundling (`--bundle-libc` / `bundle_libc: true`) & `wrap_bins:`:** Generates a loader-aware POSIX `/bin/sh` `AppRun` using `ld-linux --library-path` plus automated `glycin` `bwrap`, `python3` `--argv0`, `QtWebEngineProcess`, GStreamer `gst-plugin-scanner`, and declarative `wrap_bins:` helper-ELF shims, which also take glob patterns for apps with many plug-in programs such as GIMP (enabling Debian Forky/Ubuntu apps to run on Debian Trixie). Every other program in the AppDir's bin dirs that the app may run by name is wrapped automatically, and so is every helper elsewhere that a bundled file names (KDE's `kioworker`, glib's `gio-launch-desktop`). With `loader_in_bin: true` the app starts through a copy of the loader in `usr/bin`, so apps that find their files from their own executable's path (Krita, Blender) work without hand fixes; `--draft` adds the key itself when the app's binaries look up their executable. A bundled GStreamer is pinned to its own plugins, and bundled MLT/frei0r/LADSPA plugins to the AppDir, automatically.
* **Host check (v1.0.48):** the build runs on the machine the AppImage is for, so it compares what the bundle needs with what that host has: library packages the exclude lists leave to the host are bundled when the host's version is older than a bundled package's `Depends` ask for (or missing), and excluded libraries are kept when the host's copy lacks symbols or symbol versions (`GLIBCXX_3.4.34`) bundled files use. Every decision is logged with its reason, so cross-release recipes no longer need hand-written `include_debs:`/`include_libs:` lists for libstdc++, Pango, Fontconfig, HarfBuzz, Wayland or libgpg-error. `host_check: false` or `--no-host-check` turns it off.
* **Qt6 `qt.conf` and plugin/data directories (v1.0.59, ideas from [sharun](https://github.com/VHSgunzo/sharun)):** a bundled Qt6 gets a `qt.conf` in `usr/bin` and next to the bundled loader (Qt's executable under `bundle_libc`), and AppRun sets the bundled Qt6 plugin and QML dirs, so recipes no longer need `QT_PLUGIN_PATH`, `QML_IMPORT_PATH` or the QtWebEngine path variables. `GEGL_PATH`, `BABL_PATH`, `TCL_LIBRARY`/`TK_LIBRARY`, `LIBDECOR_PLUGIN_DIR`, Imlib2, folks and libmagic paths are set whenever those directories are bundled.
* **Host `LD_PRELOAD` and debug log (v1.0.61, also from sharun):** under `bundle_libc` AppRun drops the host's `LD_PRELOAD` (built for the host's glibc; `PYDEB2AI_KEEP_LD_PRELOAD=1` keeps it), and `APPIMAGE_DEBUG_LOG` also lists the environment the app starts with.
* **KDE helpers (v1.0.60):** a bundled KIO's `kioexec` is linked where KIO looks first, so a bundled KDE app no longer falls back to the host's copy (or to nothing on a host without KDE); `kioworker` was already found next to the bundled KIO. The compiled-in path report now also reads the UTF-16 strings Qt code uses.
* **Clean environment for host programs (v1.0.52):** AppRun saves the host's values of the variables it changes, and the programs of the host that the app opens through `xdg-open` or a GLib `.desktop` launch (browser, file manager) get them back, so they no longer load the AppImage's Python, gconv modules or plug-ins. `restore_host_env: false` or `PYDEB2AI_KEEP_ENV=1` turns it off.
* **Smoke test after each build (v1.0.55):** the finished app is started on a private `Xvfb` display, with a throw-away home and its own session bus, for 10 seconds. The build log reports an early quit, loader errors in the app's output and libraries the app loaded from the building machine that the bundle lacks (usually `dlopen()` gaps). Since v1.0.62 it also warns when the app could not open a library the AppImage leaves to the host and the machine lacks (Shotcut's MLT needs the host's `libjack.so.0` to open any media). It never fails the build; `--no-smoke-test` or `smoke_test: false` skips it.
* **Window and icon matching (v1.0.63):** the smoke test asks its display which windows the app opened (a small X11 client in plain Python, no extra packages). It warns when a running app never showed a window, saves a screenshot next to the log (`<app>/smoke-test-screenshot.png`), and checks that the window's `WM_CLASS` matches the `.desktop` file's `StartupWMClass=`. Docks use that match for the window's icon and to group it with its launcher, and AppImage integrators rename the `.desktop` file, so a file-name match is not enough. When nothing matches, the log gives the `startup_wm_class: <Class>` recipe line that fixes it. The build also reports a missing, absolute or blurry-only `Icon=`.
* **Pinned tool downloads (v1.0.52):** `appimagetool` and `uruntime` (and, up to v1.1.5, the upstream `AppRun`) come from fixed releases and are checked against a SHA256 on download and on every cached use. Since v1.0.63 the AppImage runtime that `appimagetool` puts at the head of each AppImage is pinned too (type2-runtime `20251108`), instead of the moving "continuous" release.
* **Bundled WebKitGTK & gjs apps:** A bundled WebKitGTK (`webkitgtk-6.0`, `webkit2gtk-4.x`) is pointed at its own helper processes, which are wrapped under `bundle_libc`, with WebKit's `bwrap` sandbox switched off by default. gjs launchers (`#!/usr/bin/gjs -m`) keep their options, run through the bundled loader and find gjs's private typelibs (verified with Foliate). `Exec=env NAME=VALUE app` launchers (Audacity) are unpacked by AppRun, so the app still starts through the bundled loader. Apps bundling GTK 4.20+ get `GDK_DISABLE=icon-nodes`, which fixes blank symbolic icons with some icon themes.
* **Declarative recipe shortcuts:** `prune_docs: true` drops doc/man/info trees, and `binpatch_files:` relocates `/usr` in just the listed app binaries (safe with `bundle_libc: true`) while making `AppRun` `cd` into `usr/`. Together they replace the boilerplate `rm`/`sed` lines most recipes used to carry in `script:`.
* **Declarative `env:` & private library auto-detection:** Optional top-level `env:` key injects environment variables into generated POSIX `/bin/sh` `AppRun` scripts, while `detect_private_lib_dirs()` automatically adds package-private shared-library directories (e.g. `usr/lib/x86_64-linux-gnu/font-manager`) to `LIB_PATH` / `LD_LIBRARY_PATH`.
* **Custom output path & runtime backend:** Override the output path via `-o` / `--output PATH` or `output:` in the recipe, and optionally switch from the default `appimagetool` (SquashFS) backend to **`--runtime uruntime` / `--dwarfs`** (or `runtime: uruntime` in YAML) for DwarFS compression and automatic FUSE-less fallback.
* **Automated AppDir polish & safety checks:** Compiles GLib schemas and MIME databases, preserves isolated `gstreamer-1.0/` plugin directories, builds relocatable `gdk-pixbuf` `loaders.cache`, normalizes `.desktop` files (CRLF stripping, invalid `Version=` removal, relative `Icon=` extension stripping, trailing semicolons, `Exec=` path cleanup including quoted programs and `sh -c "..."` wrappers since v1.1.3), points absolute links to bundled files (fonts) inside the AppImage, starts programs that need root (GParted, GSmartControl) through `pkexec` with `root_launcher:`, resolves `.DirIcon` PNG/SVG fallbacks, warns at build time if the AppDir requires a newer `glibc` than the host without `bundle_libc: true`, and streams live `mksquashfs` progress bars during `appimagetool` packaging.
* **Tested on 1,116 apps:** during development a plain `--draft` of 1,116 Debian trixie, Ubuntu resolute and Debian forky apps was built and started on a clean trixie desktop, round after round, with fixes in between. [`tested-apps.md`](tested-apps.md) lists each app with its latest result (897 work); these are container tests, not verified recipes. Since v1.1.24 drafts also add the optional packages that finished recipes add (`data/extras`: Brasero's burning tools, Xsane's OCR, ...).
* **Structured logging, timing summary & recipe drafting (`--draft`):** Prints concise `INFO` output, a fixed 70-character live progress bar (`mksquashfs` / `mkdwarfs`), and a phase-by-phase build timing summary (`APT | extract | prepare | package`) to the terminal, writes compact `DEBUG` traces (filtering noisy `curl`/TUI frames on success while keeping full logs on failure) to `./pydeb2ai-<recipe>-<timestamp>.log`, and includes a `--draft` generator with automatic GTK/Qt/Python/GStreamer/PipeWire detection, `wrap_bins:` for the app's own `usr/libexec` helpers, GStreamer playback plugins for cross-release apps that link GStreamer without depending on any plugins, the packages of libraries the app loads at runtime with `dlopen()` (e.g. FFmpeg's `libavformat` for Audacity), the KDE platform theme for KDE Frameworks apps, the Qt SQLite driver and programs the app runs from its own directory (Shotcut's `ffmpeg`, v1.0.62), and the app's remaining `Recommends:` as commented-out lines. After each build it reports which libraries the host must provide (with likely package names), anything neither bundled nor left to the host, bundled directories that bundled files only know by their host `/usr` path (v1.0.59), and the ten largest bundled packages. The closing summary repeats every warning of the run in one short line each.

---

## Quick Start

### Host Requirements (Debian)
Install everything `pydeb2ai` uses on Debian trixie with one command:
```sh
sudo apt install python3 desktop-file-utils imagemagick xvfb dbus-daemon \
    libglib2.0-bin shared-mime-info libgdk-pixbuf-2.0-0 \
    sqv debian-archive-keyring ubuntu-keyring fuse3
```
* `python3` (3.9+)
* `dpkg-deb` (or `ar` + `tar` + `zstd`)
* `desktop-file-validate` (`desktop-file-utils`)
* `sqv` or `gpgv` and the archive keyrings (`debian-archive-keyring`; `ubuntu-keyring` for Ubuntu sources on Debian), to check the signed APT indexes. Both come with APT; without them the indexes are used unverified, with an INFO line.
* Optional: `xvfb` and `dbus-daemon` (the smoke test after each build), `convert` (`imagemagick`, for SVG/XPM-to-PNG `.DirIcon` fallback), `glib-compile-schemas`, `update-mime-database`, `gcc` (only for legacy `union: true` recipes)

### Running Built AppImages (FUSE 3 & FUSE-less Fallback)
* **Default (`appimagetool` / SquashFS):** Uses the modern `AppImage/type2-runtime`, which works natively with **`fuse3`** (`fusermount3`) on Debian Trixie, Ubuntu 24.04+, and other modern distros—**legacy `libfuse2` is not required**. On hosts without FUSE, pass `--appimage-extract-and-run` (or set `APPIMAGE_EXTRACT_AND_RUN=1`).
* **Optional (`--runtime uruntime` / `--dwarfs`):** Packs the AppDir with **DwarFS** (often noticeably smaller on 50 MB+ Qt6/GTK4 bundles) using [`VHSgunzo/uruntime`](https://github.com/VHSgunzo/uruntime), which mounts via FUSE when available and automatically falls back to extraction with cleanup when FUSE is absent.

### Usage
```bash
# Build an AppImage from a recipe (outputs to ./out/ by default)
./pydeb2ai ./Qgis.yml

# Save the AppImage to a custom path and filename
./pydeb2ai -o ./builds/QGIS-LTR.AppImage ./Qgis.yml

# Save the AppImage to a custom directory (keep default versioned filename)
./pydeb2ai -o ./builds/ ./Qgis.yml

# Validate recipe & resolve dependencies without downloading or packaging
./pydeb2ai --dry-run ./Qgis.yml

# Draft a starter YAML recipe by querying Debian or Ubuntu APT indexes
./pydeb2ai --draft hardinfo --dist forky -o Hardinfo.yml
./pydeb2ai --draft geeqie --dist stonking -o Geeqie-stonking.yml

# Bundle target glibc (e.g. Debian Forky app on Debian Trixie host)
./pydeb2ai --bundle-libc ./Pdfarranger.yml

# Pack with DwarFS via uruntime (smaller on large bundles + automatic FUSE-less fallback)
./pydeb2ai --dwarfs ./Sigil.yml

# Build every recipe of a directory, with a summary table at the end
./pydeb2ai verified_yml/trixy_on_trixy/

# Check recipes for wrong or outdated lines without building
./pydeb2ai --lint verified_yml/*/

# List which built AppImages have package updates and need a rebuild
./pydeb2ai --outdated out/

# Check version or all CLI options
./pydeb2ai --version
./pydeb2ai --help
```

### Where Files Go, and Cleaning Up
A build writes the AppImage to `./out/`, a debug log `./pydeb2ai-<recipe>-<timestamp>.log`, and a work directory `./<app>/` with the app's `.deb`s and the unpacked `<app>.AppDir`. Checked `.deb`s are also shared between recipes in `~/.cache/pydeb2ai/debs` (`$XDG_CACHE_HOME/pydeb2ai/debs` when that is set), next to the pinned `appimagetool` and runtime.

The shared cache cleans itself: each build deletes `.deb`s unused for 90 days, and every cached `.deb` is checked against the index before use. The `./<app>/` directories do not: they keep every superseded `.deb` version. To free disk space, with no build running, delete `./<app>/*.deb` and `./<app>/<app>.AppDir`, and if you like empty the shared cache with `./pydeb2ai --clean-deb-cache` (v1.1.15: it shows the size and asks first; `--yes` skips the question) (on one file system the two hold the same files as hard links, so emptying only the cache frees little). The next builds just download again. Details: [manual.md, Where pydeb2ai Keeps Files](manual.md#where-pydeb2ai-keeps-files-and-when-to-clean-up).

---

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

GitHub runs the same suite on Python 3.9 and 3.13 for every pull request and every push to `main` (`.github/workflows/tests.yml`).

## Releases

Releases are tagged `vX.Y.Z` and published on the repository's GitHub Releases page with a ZIP and a `.tar.gz` of the tree; what changed is in [`CHANGELOG.md`](CHANGELOG.md).

---

## Project Layout

```text
pydeb2ai/
├── .github/workflows/tests.yml  # CI: the test suite on Python 3.9 and 3.13 for every pull request
├── pydeb2ai                 # Executable launcher
├── src/pydeb2ai/
│   ├── __init__.py          # Package version, and a reading guide to the modules
│   ├── cli.py               # CLI flags, logging, build orchestration
│   ├── recipe.py            # Zero-dependency YAML parser & schema validator
│   ├── debver.py            # Debian Policy §5.6.12 version comparator
│   ├── apt.py               # In-memory Packages indexer, dependency resolver, shared .deb cache
│   ├── release.py           # Signed InRelease check (sqv/gpgv) and Packages SHA256 list
│   ├── hostcheck.py         # Host check: bundle what the building host has too old
│   ├── lists.py             # [section] rules of the exclude lists (glibc, host-only), data/extras
│   ├── drafter.py           # Automatic starter YAML recipe drafter (--draft)
│   ├── apprun.py            # POSIX /bin/sh AppRun generators & private lib detection
│   ├── appdir.py            # .deb extraction, desktop/icon/cache/shim/blacklist helpers
│   ├── report.py            # Read-only build reports (ELF reader, host libs, helpers, Python)
│   ├── packager.py          # Version/glibc scan, output routing & appimagetool packaging
│   ├── smoketest.py         # Post-build smoke test: start the app under Xvfb, report problems
│   ├── x11.py               # Tiny read-only X11 client: windows, WM_CLASS, screenshot (smoke test)
│   ├── manifest.py          # Bundle manifest in each AppImage and --outdated
│   ├── lint.py              # --lint: recipe lines that are wrong, no-ops or outdated
│   └── tools.py             # Pinned, SHA256-checked downloads of appimagetool/runtime/uruntime/AppRun
├── data/
│   ├── excludedeblist       # Base Debian packages excluded by default ([sections], # comments)
│   ├── excludelist          # Base shared libraries excluded by default ([sections], # comments)
│   └── extras               # Known optional packages that --draft adds per app (v1.1.24)
├── tests/                   # Automated unittest suite (incl. offline end-to-end build test)
├── verified_yml/            # 111 recipes: 45 Trixie-on-Trixie, 28 native Forky-on-Forky, 12 Forky-on-Trixie, 14 Ubuntu Stonking-on-Trixie (12 not yet verified), 12 Ubuntu Resolute-on-Trixie
├── examples/
│   └── example.yml          # Commented reference recipe template
├── manual.md                # Comprehensive user & recipe authoring manual
├── appimage-basics.md       # Beginner guide to AppImage concepts (FUSE, ELF, glibc, GTK/Qt/Python)
├── tested-apps.md           # Apps tried with plain drafts so far (not verified) and their latest result
├── ai_log.md                # Current architecture overview & release-by-release change log
├── LICENSE                  # MIT License
├── CHANGELOG.md             # User-facing release notes
└── README.md
```

---

## License

MIT License — see `LICENSE`. Derived from `AppImageCommunity/pkg2appimage`.
