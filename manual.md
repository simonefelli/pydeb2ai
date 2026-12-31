# `pydeb2ai` User Manual

**Version:** `1.1.25`  
**Target Environment:** Debian GNU/Linux (tested on Debian 13 Trixie, x86_64, Python 3.13, glibc 2.41)  
**Dependencies:** Python 3.9+ standard library only (zero external Python packages); generated `AppRun` scripts are pure POSIX `/bin/sh`.

---

## Table of Contents

1. [Overview & How `pydeb2ai` Works](#1-overview--how-pydeb2ai-works)
2. [Installation & Host Prerequisites](#2-installation--host-prerequisites)
3. [Command-Line Interface Reference](#3-command-line-interface-reference)
4. [YAML Recipe Schema Reference](#4-yaml-recipe-schema-reference)
5. [Build Lifecycle (Step-by-Step)](#5-build-lifecycle-step-by-step)
6. [`bundle_libc: true` Mode (Running Newer Debian Apps on Older Hosts)](#6-bundle_libc-true-mode-running-newer-debian-apps-on-older-hosts)
7. [Automatic Shims & AppDir Polish](#7-automatic-shims--appdir-polish)
8. [Customizing Output Paths & Filenames](#8-customizing-output-paths--filenames)
9. [Library & Package Exclusion / Override Rules](#9-library--package-exclusion--override-rules)
10. [Real-World Recipe Patterns](#10-real-world-recipe-patterns)
11. [Debugging, Logging & Troubleshooting](#11-debugging-logging--troubleshooting)
12. [Running the Test Suite](#12-running-the-test-suite)

---

## 1. Overview & How `pydeb2ai` Works

> New to AppImages, shared libraries or glibc? Read [`appimage-basics.md`](appimage-basics.md) first: it explains the concepts this manual assumes.

`pydeb2ai` converts Debian `.deb` packages—downloaded from APT repositories, fetched from GitHub releases, or supplied locally—into self-contained **Type 2 AppImages**.

It replaces legacy shell-script pipelines with a modular Python 3 engine while keeping generated AppImages 100% independent of host Python (all generated `AppRun` scripts and runtime shims are pure POSIX `/bin/sh`).

Key design principles:
* **Zero Python third-party dependencies:** Works out of the box with Debian's system `python3`.
* **Deterministic builds:** Only `.deb` packages resolved in the current run (`active_debs`) are extracted into `<app>.AppDir`, preventing stale cached `.deb` files from leaking into new builds.
* **Strict recipe validation:** Catches common YAML indentation errors (such as an unindented `exclude:` block) with exact line numbers before any network traffic occurs.
* **Cross-release portability:** With `bundle_libc: true`, applications from Debian Testing (`forky`) can be packaged and run cleanly on Debian Stable (`trixie`) without upgrading host `glibc`.

Which apps are known to work from a plain `--draft`: [`tested-apps.md`](tested-apps.md) lists the 1,116 apps tried during development (trixie, resolute and forky packages on a trixie host) with each one's latest result. They are tested in containers, not verified like the recipes in `verified_yml/`.

---

## 2. Installation & Host Prerequisites

### Extracting `pydeb2ai`
```sh
unzip pydeb2ai-v1.1.25.zip -d pydeb2ai
cd pydeb2ai
./pydeb2ai --version
```

The launcher script `./pydeb2ai` is executable (`0755`) and automatically adds `./src` to `sys.path`.

### Installing the Required Packages (Debian Trixie)
One command installs everything `pydeb2ai` uses on a Debian trixie host (most of it is already there on a desktop install):
```sh
sudo apt install python3 desktop-file-utils imagemagick xvfb dbus-daemon \
    libglib2.0-bin shared-mime-info libgdk-pixbuf-2.0-0 \
    sqv debian-archive-keyring ubuntu-keyring fuse3
```
* Needed for every build: `python3`, `desktop-file-utils` (`dpkg` is always installed).
* Used when present, recommended: `imagemagick` (icon conversion), `xvfb` and `dbus-daemon` (the smoke test after each build; `dbus-run-session` is in `dbus-daemon`), `libglib2.0-bin`, `shared-mime-info` and `libgdk-pixbuf-2.0-0` (schemas, MIME database and pixbuf cache), `sqv` and the keyrings (signed APT indexes; `ubuntu-keyring` only for Ubuntu sources such as resolute), `fuse3` (to run the AppImages you build).
* Only for legacy `union: true` recipes: `build-essential`.

### Required Host Tools
| Tool | Debian Package | Purpose |
| :--- | :--- | :--- |
| `python3` (3.9+) | `python3` | Runs `pydeb2ai` |
| `dpkg-deb` | `dpkg` | Reads `.deb` control metadata and extracts archives |
| `desktop-file-validate` | `desktop-file-utils` | Validates `.desktop` files before packaging |

### Running Built AppImages (FUSE Requirements)
* **Default (`appimagetool` / SquashFS):** Built AppImages embed `AppImage/type2-runtime`, which uses **`fuse3`** (`fusermount3`) natively on modern Linux distributions (Debian Trixie, Ubuntu 24.04+, etc.)—**legacy FUSE 2 (`libfuse2` / `libfuse2t64`) is not required**. On systems without FUSE, run with `--appimage-extract-and-run` or `APPIMAGE_EXTRACT_AND_RUN=1`.
* **Optional (`--runtime uruntime` / `--dwarfs`):** Built AppImages embed `VHSgunzo/uruntime` with a **DwarFS** filesystem (`zstd` level 19). `uruntime` uses FUSE when available and automatically falls back to extraction (with post-exit cleanup) when FUSE is unavailable, requiring no FUSE package on target systems. Because `uruntime` adds a few MiB of runtime overhead compared to `type2-runtime` (~944 KiB), DwarFS is most beneficial on medium-to-large bundles (50 MB+, such as Qt6/WebEngine or GTK4 apps).

### Optional Host Tools
| Tool | Debian Package | Purpose |
| :--- | :--- | :--- |
| `convert` | `imagemagick` | Converts SVG icons to 256×256 PNG (and, since v1.1.1, XPM-only icons to PNG) for `.DirIcon` fallback |
| `glib-compile-schemas` | `libglib2.0-bin` | Compiles bundled GSettings XML schemas |
| `update-mime-database` | `shared-mime-info` | Compiles bundled MIME databases |
| `gdk-pixbuf-query-loaders` | `libgdk-pixbuf-2.0-0` | Generates `loaders.cache` for native (non-`bundle_libc`) builds. Since v1.1.6 the bundled copy is used first, then one in `PATH` or `/usr/lib/<triplet>/gdk-pixbuf-2.0/` (where Debian keeps it) |
| `Xvfb`, `dbus-run-session` | `xvfb`, `dbus-daemon` | The smoke test after each build (v1.0.55): a private X display and session bus for the app. Without `Xvfb` the test is skipped with an INFO line |
| `sqv` or `gpgv` | `sqv` / `gpgv` | Check each source's signed `InRelease` (v1.0.65). One of them comes with APT on every Debian or Ubuntu system. Without either, the indexes are used unverified, with an INFO line |
| APT keyrings | `debian-archive-keyring`, `ubuntu-keyring` | The keys `sqv`/`gpgv` check against. Building from Ubuntu sources on Debian needs `ubuntu-keyring`; a PPA needs its key in `/etc/apt/keyrings` and `[signed-by=...]` on its `sources:` line |
| `ar`, `tar`, `zstd` | `binutils`, `tar`, `zstd` | Fallback extraction when `dpkg-deb` is missing |
| `gcc`, `strip` | `build-essential` | Only needed for legacy `union: true` recipes |
| `appimagetool` | *(auto-downloaded)* | Automatically cached to `~/.cache/pydeb2ai/appimagetool-<arch>.AppImage` if not on `PATH` |

On the machines that **run** the AppImages, `pkexec` (`polkitd`, `pkexec`) is needed only for apps built with `root_launcher:` (GParted, GSmartControl), and the libraries the build's `Host must provide` line names must be installed (for example `libjack-jackd2-0` for Audacity, Kdenlive and Shotcut).

---

## 3. Command-Line Interface Reference

```text
pydeb2ai [OPTIONS] RECIPE [RECIPE...]
```
Several recipes, or directories of recipes (their `*.yml`/`*.yaml`, sorted), are built one after the other, each with its own debug log; a failed build does not stop the next. A summary table ends the run (v1.0.65):
```
==== Summary of 3 builds (14m02s, 2 ok, 1 failed) ====
  Recipe            Result  Time    Size   Warnings  Smoke test
  Font-Manager.yml  ok      1m31s   48M    0         running, window matches
  Qpwgraph.yml      ok      52.1s   31M    1         running, window does not match
  Broken.yml        FAILED  2.30s   -      -         Recipe validation failed: Line 3: ...
```
The exit code is 1 when any build failed. With several recipes `-o` must be a directory and `--log` is refused (each build writes its own default log).

| Flag | Environment Variable | Description |
| :--- | :--- | :--- |
| `RECIPE` | — | Path to a local YAML recipe file (e.g. `Qgis.yml`). |
| `--runtime NAME` | — | Packaging runtime backend: `appimagetool` (SquashFS, default) or `uruntime` (DwarFS). Overrides recipe `runtime:`. |
| `--dwarfs` | — | Shorthand for `--runtime uruntime` (pack AppImage with DwarFS via `uruntime`). |
| `-o PATH`, `--output PATH` | — | Override the output AppImage file path or directory. Takes precedence over recipe `output:`. |
| `--bundle-libc` | `BUNDLE_LIBC=true` | Force `bundle_libc: true` mode (bundles target `glibc` + `ld-linux` and generates a loader-aware `AppRun`). |
| `--arch ARCH` | `ARCH=x86_64` | Override target architecture (`x86_64`, `aarch64`, `i686`, `armv7l`). Defaults to host `platform.machine()`. |
| `--log FILE` | `PYDEB2AI_LOG=FILE` | Write full `DEBUG` log to a specific file instead of `./pydeb2ai-<recipe>-<timestamp>.log`. |
| `--no-log` | — | Disable writing a debug log file to disk. |
| `--dry-run` | — | Validate the recipe, fetch APT indexes, and resolve the full dependency tree without downloading `.deb`s or building the AppImage. |
| `--no-host-check` | — | Skip the host check (v1.0.48): bundle and prune exactly as the exclude lists and the recipe say, as before. Same as `host_check: false`. |
| `--no-smoke-test` | — | Do not start the finished app after the build (v1.0.55, see [Smoke Test After Each Build](#smoke-test-after-each-build-v1055)). Same as `smoke_test: false`. |
| `--smoke-test-seconds N` | — | How long the smoke test lets the app run (default `10`; `0` skips the test). |
| `-j N`, `--jobs N` | — | Download up to `N` `.deb`s and APT indexes at the same time (v1.0.56, default `6`; `1` downloads one by one as before). A higher value helps on a slow-to-answer mirror; the result is the same whatever the value. |
| `--allow-unknown-keys` | — | Disable strict YAML key validation (useful for experimental or third-party recipes). |
| `--deb-cache DIR` | `PYDEB2AI_DEB_CACHE` | Directory of `.deb`s shared by every recipe's build (v1.0.64, default `~/.cache/pydeb2ai/debs`, see [Shared `.deb` Cache](#shared-deb-cache-v1064)). |
| `--no-deb-cache` | — | Keep downloaded `.deb`s only in the app's own directory, as before v1.0.64. |
| `--clean-deb-cache` | — | Show the [shared `.deb` cache](#shared-deb-cache-v1064)'s size, ask `Delete these N file(s)? [y/N]`, then delete its `.deb`s (v1.1.15). Honours `--deb-cache`/`PYDEB2AI_DEB_CACHE`. Builds nothing. |
| `-y`, `--yes` | — | With `--clean-deb-cache`: delete without asking (needed in scripts: without a terminal it does not ask and stops). |
| `--outdated PATH...` | — | List the bundled packages that have newer versions in the sources recorded in these AppImages, AppDirs, manifest files or directories of AppImages (v1.0.64, see [Bundle Manifest and `--outdated`](#bundle-manifest-and---outdated-v1064)). Builds nothing. |
| `--lint RECIPE...` | — | Check recipes (files or directories) for lines that are wrong, do nothing or are no longer needed, without building (v1.0.65, see [Recipe Lint](#recipe-lint---lint-v1065)). Exit code 1 when a recipe has an error. |
| `--no-verify-release` | `PYDEB2AI_NO_VERIFY_RELEASE=1` | Do not check the sources' signed `InRelease` files (v1.0.65, see [Signed APT Indexes](#signed-apt-indexes-v1065)). |
| `--draft PKG` | — | Query Debian APT indexes for `PKG`, inspect its dependency tree, and emit a starter YAML recipe (to stdout or `-o`). |
| `--dist SUITE` | — | Target Debian suite for `--draft` (e.g. `trixie`, `forky`; defaults to host suite). |
| `--host SUITE` | — | Host Debian suite for `--draft` cross-release detection (defaults to `/etc/os-release`). |
| `--source LINE` | — | Append an extra APT `deb ...` source line for `--draft` (repeatable). |
| `--no-inspect` | — | Skip downloading/inspecting the root `.deb` during `--draft` (fast metadata-only mode). |
| `-v`, `--verbose` | — | Print `DEBUG` messages to the console in addition to the log file. |
| `-V`, `--version` | — | Print `pydeb2ai v1.1.25` and exit. |

### Common CLI Examples
```sh
# Standard build (writes to ./out/<AppName>-<Version>-<Arch>.AppImage)
./pydeb2ai Font-Manager.yml

# Dry-run dependency resolution check (read-only, no downloads)
./pydeb2ai --dry-run Pdfbooklet.yml

# Build and save directly to a custom filename
./pydeb2ai -o ./dist/FontManager.AppImage Font-Manager.yml

# Build and save into a custom directory (keeping the versioned filename)
./pydeb2ai -o ./dist/ Font-Manager.yml

# Verbose console output with custom log path
./pydeb2ai -v --log /tmp/qgis-build.log Qgis.yml

# Draft a starter Forky-on-Trixie recipe by querying Debian APT indexes
./pydeb2ai --draft hardinfo --dist forky --host trixie -o Hardinfo.yml

# Draft an Ubuntu recipe that pulls the app from a PPA
./pydeb2ai --draft gthumb --dist resolute --source "deb https://ppa.launchpadcontent.net/ubuntuhandbook1/gthumb/ubuntu resolute main" -o Gthumb-resolute.yml
```

Since v1.0.59 a Qt6 draft has no `QT_PLUGIN_PATH`, `QML_IMPORT_PATH` or QtWebEngine path lines: the build writes a Qt6 `qt.conf` and sets the bundled plugin and QML dirs itself (see [Automatic Shims](#7-automatic-shims--appdir-polish)). Before, Qt looked next to its executable, which is `ld-linux` under `bundle_libc`, and in its compiled-in `/usr` path (Kdenlive's splash and welcome screens failed with "plugin qtquickcontrols2plugin not found"). QtWebEngine apps still get `QTWEBENGINE_DISABLE_SANDBOX: "1"`. Every Qt6 app also gets `qt6-image-formats-plugins` (WebP, TIFF, ...: Kdenlive's splash is a WebP). KDE Frameworks apps (they depend on `libkf6iconthemes6`) get `plasma-integration` and `QT_QPA_PLATFORMTHEME: "kde"`: only the KDE platform theme recolours Breeze icons for the active colour scheme, and the host's platform theme cannot load under `bundle_libc`, so with a dark scheme the toolbar icons were dark on dark. The app's `Recommends:` that the draft does not add are listed under `packages:` as commented-out lines (`# - frei0r-plugins`), ready to uncomment. For KDE apps that use the Sonnet spell checker, `--draft` adds its backend plugins (`sonnet6-plugins` for KF6, `sonnet-plugins` for KF5), which apps only recommend; the dictionaries come from the host. Under `bundle_libc`, `--draft` also lists the ELF helper programs the app ships in `usr/libexec/` (except glycin loaders) under `wrap_bins:`. If the app links GStreamer directly but depends on no plugin packages, it adds the common playback set: `gstreamer1.0-plugins-base`, `-good`, `-libav`, `-gl`, `-pulseaudio`, plus `-gtk4` or `-gtk3` for the toolkit. It then notes this in the draft header.

`--draft` also looks for libraries the app loads at runtime with `dlopen()`, which are never package dependencies. It collects the library names (`libmp3lame.so.0`, or `libavformat.so.%d` for "any major version") written as strings in the app's own binaries and modules, including the UTF-32 strings wxWidgets uses. It then adds the matching packages that are not already in the dependency tree and are not left to the host by the exclude lists. For Audacity this adds `libavformat62` (FFmpeg import/export) and notes it in the draft header. The `/usr/lib/debug/.dwz/...` debug link that Ubuntu and Debian binaries carry no longer counts as a hardcoded `/usr` path for `binpatch_files:`, and neither does the host's time zone data (`/usr/share/zoneinfo`, `/usr/lib/zoneinfo`, since v1.0.54): the bundle has no tzdata, so relocating it would hide the host's.

Since v1.0.39 `--draft` inspects the app's whole source package, not only the root `.deb`. It reads the `Source:` field and also downloads the sibling packages the draft bundles (dependencies or Recommends built from the same source, skipping `-dev`/`-doc` and architecture-independent `_all.deb` packages: for OBS Studio `libobs0t64` and `obs-plugins`). In all of them it checks every ELF file under `usr/lib`, so it finds:
* **More `binpatch_files:`.** The app's shared libraries and plugins with compiled-in `/usr` paths (OBS's `libobs.so.30` and `obs-plugins/obs-ffmpeg.so`, GIMP's `libgimpbase`). Each entry has a comment line naming the paths found (`# has /usr/share/obs`). Libraries in `usr/lib` or `usr/lib/<triplet>` are always listed one by one, never as a `*.so` glob that would also patch the bundled glibc.
* **More `wrap_bins:`.** Dynamically linked, executable programs outside the `bin` directories, which `auto_wrap_bins` does not reach (OBS's `obs-ffmpeg-mux`, GIMP's plug-ins). Two or more in one directory become `dir/*`; one per directory under a common parent becomes `parent/*/*` (GIMP's `plug-ins/*/*`).
* **QML modules.** For Qt apps that use QML, the modules the app's `.qml` files import are mapped to `qml6-module-*` (Qt5: `qml-module-*`) packages and added when the app does not depend on them (Krita: `qml6-module-qtquick-controls`, `-layouts`, `-shapes`, `-window`). When the full module id has no package the last part is dropped (`QtQml.Models` -> `qml6-module-qtqml`).
* **Qt SQL drivers (v1.0.62).** The drivers are plugins in their own packages that `libqt6sql6` only recommends. When an app that links Qt SQL names `QSQLITE` in its files, `libqt6sql6-sqlite` (Qt5: `libqt5sql5-sqlite`) is added; without it Shotcut logged "QSqlDatabase: can not load requested driver 'QSQLITE'" and had no thumbnail database. Server drivers (`QPSQL`, `QMYSQL`, `QODBC`, `QIBASE`) become commented-out suggestions.
* **Programs run from the app's own directory (v1.0.62).** Some apps build a helper's path from their executable's directory (Qt's `applicationDirPath()` + `"ffmpeg"`) and never search `PATH`, so on Debian they use the host's `/usr/bin/ffmpeg` and in an AppImage they find nothing. When a file that looks up its own executable has `ffmpeg`, `ffprobe` or `mediainfo` as a whole string, the draft adds the package (`ffmpeg`, `mediainfo`). Shotcut needs FFmpeg for Convert, Reverse, screen capture and subtitles but does not depend on it. This is a short table on purpose: a bare word in a binary that matches some package name is usually something else.

Recommends built from the app's own source package are added to `packages:` rather than commented out (OBS's `obs-plugins`). `libvlc5` is never added as a `dlopen()` library: it does nothing without VLC's plugin tree. Every addition is logged as an `INFO Draft: ...` line with its reason.

Since v1.0.40, for apps that use Python, `--draft` adds the `python3-*` packages the app recommends instead of commenting them out: they are what its Python scripts import, and the bundled Python cannot use the host's modules (Inkscape's extensions need `python3-lxml`, `-numpy`, `-scour`, ...). Under `bundle_libc`, an app that pulls in `libgcrypt20` also keeps `libgpg-error0` (`include_debs:`/`include_libs:`): the host's copy can be too old for the bundled libgcrypt (resolute's libgcrypt 1.12 needs libgpg-error 1.56, trixie has 1.51; Inkscape failed at startup with "undefined symbol: gpgrt_add_post_log_func").

Since v1.0.41, for apps that use Python, `--draft` also reads the app's own `.py` files and adds the `python3-<module>` package of each module they import at the top of a file, because apps that embed Python often do not depend on them (Blender's glTF exporter needs `python3-numpy`, its downloader `python3-requests`). Imports inside a function or `try:` block are usually optional and are listed as commented-out packages (Blender's `python3-openimageio`, `python3-zstandard`). Standard-library modules, modules the app ships itself and imports in test files are skipped. `--draft` no longer adds ROCm's HIP runtime (`libamdhip64-*`) as a runtime-loaded library: it pulls in LLVM (about 200 MB) and is useless without GPU kernels, which Debian and Ubuntu do not ship. Since v1.0.42 each added or suggested Python package is logged with the file that imports it, e.g. `Draft: added python3-numpy (`numpy` imported by usr/lib/blender/scripts/addons_core/io_scene_gltf2/blender/exp/tree.py)`, and lines of docstring prose such as "import it into the drawing" no longer count as imports.

Since v1.0.44, under `bundle_libc`, `--draft` adds `loader_in_bin: true` when the app looks up its own executable: an ELF file of the app or its sibling packages reads `/proc/self/exe` (Blender, GIMP, OBS's `libobs`, Inkscape's `libinkscape_base`) or imports Qt's `QCoreApplication::applicationDirPath()`/`applicationFilePath()` (Krita, Kdenlive). The draft names the files in a comment above the key and in the log (`Draft: loader_in_bin (own executable looked up by usr/bin/krita, ...)`). The loader copy costs about 250 KB and the sandbox showed no harm where it was not needed: the verified GIMP, Kdenlive, OBS Studio and Inkscape recipes built with the key start and work as before (GIMP plug-ins and exports, Kdenlive's QML welcome screen, OBS's modules, Inkscape's Python extensions). Audacity's files have neither, so its draft does not get the key.

### Runtime Environment Variables (When Running the Built AppImage)
* `APPIMAGE_DEBUG_LOG=/tmp/app.log` — Supported by `bundle_libc` `AppRun` scripts; logs `HERE`, `LOADER`, `LIB_PATH`, `TARGET_BIN`, `SCRIPT_INTERP`, arguments, and full stdout/stderr to the specified file. Since v1.0.61 the log also lists the whole environment the app starts with (sorted, after AppRun's changes), like sharun's `SHARUN_PRINTENV`; it can contain tokens from your session, so check it before sharing.
* `PYDEB2AI_KEEP_LD_PRELOAD=1` — (v1.0.61, `bundle_libc` only) keep the host's `LD_PRELOAD`. By default AppRun drops it (sharun does the same): the preloaded host libraries (gtk3-nocsd, gamemode, MangoHud, a Steam overlay) were built for the host's glibc and toolkit, but the bundled loader would resolve all their dependencies through the bundle. Host programs the app opens get the host's value back like the rest of the environment. A recipe that needs a preload sets `LD_PRELOAD` in `env:`, which still applies.
* `PYDEB2AI_KEEP_ENV=1` — Host programs the app opens (browser, file manager, terminal through `xdg-open` or a GLib launch) keep the AppImage's environment instead of getting the host's back (v1.0.52, see [Host Programs Get the Host's Environment](#host-programs-get-the-hosts-environment-v1052)). For comparing behaviour; normally not needed.
* `PYDEB2AI_ROOT_LAUNCHER_AS_USER=1` — (v1.1.3, `root_launcher:` apps only) start the program as the current user instead of asking `pkexec` for root. The smoke test sets it; it is also handy to look at such an app without a password prompt.

Environment variables read at **build time**:
* `NO_GLIBC_VERSION=1` — omits the `.glibc2.xx` suffix from the generated `VERSION` string.
* `XDG_CACHE_HOME` — moves `~/.cache/pydeb2ai` (pinned tools and the shared `.deb` cache) to `$XDG_CACHE_HOME/pydeb2ai`, as other desktop programs do.
* `PYDEB2AI_DEB_CACHE`, `PYDEB2AI_NO_VERIFY_RELEASE`, `PYDEB2AI_LOG`, `BUNDLE_LIBC`, `ARCH` — the same as the options in the table above.
* `PYDEB2AI_RUNTIME_FILE=/path/to/runtime` — use another AppImage runtime file instead of the pinned one (see [Pinned Tool Downloads](#pinned-tool-downloads-v1052)).

---

## 4. YAML Recipe Schema Reference

> **Tip:** A complete, heavily commented starter template is included in **`examples/example.yml`**.

`pydeb2ai` uses a strict, zero-dependency YAML parser that supports comments (`#`, while preserving `#fragment` inside URLs), multiline block scalars (`|`, `|-`, `>`), one-line flow lists (`wrap_bins: [mpv, ffmpeg]`, `exclude: []`), double-quoted escapes (`\"`, `\\`, `\n`, `\t`), and legacy raw bash lines inside `script:` blocks. A mapping placed under a list key (e.g. `packages:` followed by `foo: bar`) is rejected with its line number.

### Top-Level Keys

| Key | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `app` | string *(required)* | — | Application name. Used for the build directory (`./<app>/`), AppDir (`./<app>/<app>.AppDir`), and default package name. |
| `lowerapp` | string | `app.lower()` | Lowercase identifier used to match `.deb` version, `.desktop`, and icon files. |
| `bundle_libc` | bool | `false` | Bundle target `libc6` / `ld-linux` and generate a loader-aware `AppRun`. |
| `wrap_bins` | list | `[]` | Helper ELF binaries (bare name like `mpv`/`ffmpeg` or AppDir-relative path) to auto-wrap with a bundled `ld-linux --library-path` POSIX `/bin/sh` shim under `bundle_libc: true` (ignored with a warning otherwise). A symlink inside the AppDir wraps its target (`melt` -> `melt-7`, since v1.0.35). An entry with glob characters wraps every ELF program it matches (`usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/*/*` for GIMP's plug-ins, v1.0.36); the `<name>.bin` backups have no execute bit, since only ld-linux runs them. Non-ELF scripts (such as custom arg-filtering wrappers) are skipped. Programs in the bin dirs are wrapped anyway (`auto_wrap_bins`), so this is for helpers elsewhere (`usr/libexec/...`). Accepts `- item` lines or `[mpv, ffmpeg]`. |
| `restore_host_env` | bool | `true` | Give host programs the app opens the host's environment back (v1.0.52, see [Host Programs Get the Host's Environment](#host-programs-get-the-hosts-environment-v1052)). Set `false` to let them inherit AppRun's variables, as before. |
| `smoke_test` | bool | `true` | Start the finished app for a few seconds after packaging and report an early quit, loader errors and libraries it loaded from the host that the bundle lacks (v1.0.55, see [Smoke Test After Each Build](#smoke-test-after-each-build-v1055)). Set `false` for apps that cannot start without hardware or arguments, or pass `--no-smoke-test`. |
| `startup_wm_class` | string | — | Write `StartupWMClass=<value>` into the AppImage's `.desktop` file (v1.0.63). Docks and task bars match a window to its launcher, and show the launcher's icon for it, by this key; without it they compare the window's class with the `.desktop` file name, which AppImage integrators change. The smoke test prints the value to use (see [Window and Icon Matching](#window-and-icon-matching-v1063)). Since v1.1.10 `--draft` writes it when the app's `.desktop` file has no `StartupWMClass=` and is not named after its `Exec=` program: the value is the program's name, which Qt and GTK use as the window's `WM_CLASS` instance (`startup_wm_class: ktouch` for `org.kde.ktouch.desktop`). |
| `host_check` | bool | `true` | Compare what the bundle needs with what the building host has (v1.0.48, see [Host Check](#host-check-v1048)): packages `data/excludedeblist` leaves to the host are bundled when the host's version is older than a bundled package asks for (or missing), and libraries `data/excludelist` would delete are kept when the host's copy lacks symbols or symbol versions bundled files use. Each decision is logged with its reason. Set `false` (or pass `--no-host-check`) to build exactly as before. |
| `auto_wrap_bins` | bool | `true` | Under `bundle_libc: true`, wrap every dynamically linked program in `usr/bin`, `usr/sbin`, `usr/games`, `bin` and `sbin`, except the `.desktop` `Exec=` program (AppRun starts it), symlinks, scripts and static executables (v1.0.35). Since v1.0.47 also every such program outside those dirs that another bundled file names (KDE's `kioworker`, glib's `gio-launch-desktop`, `dconf-service`). Set `false` to wrap only `wrap_bins:`. |
| `loader_in_bin` | bool | `false` | Under `bundle_libc: true`, put a copy of the bundled `ld-linux` in `usr/bin` and start the app and every shim through it (v1.0.43). Programs run as `ld-linux prog`, so their own executable (`/proc/self/exe`, Qt's `applicationDirPath()`) is the loader; with the copy in `usr/bin`, apps that find their files from their executable's directory (`<dir>/../share`, `<dir>/../lib/...`: Krita, Blender) find them in `usr/` as in a normal install. Off by default, so existing recipes start as before; since v1.0.44 `--draft` adds it for apps that look up their own executable. Apps that re-run `/proc/self/exe` with their own options (Audacity's plugin host) still need a recipe fix, now in `usr/bin`. |
| `runtime` | string | `appimagetool` | Optional packaging backend: `appimagetool` (SquashFS, default) or `uruntime` (DwarFS via `VHSgunzo/uruntime`). Overridden by `--runtime` / `--dwarfs`. |
| `output` | string | `""` | Default output file path or directory (overridden by CLI `-o` / `--output`). |
| `env` | mapping | `{}` | Declarative environment variables exported in the generated POSIX `/bin/sh` `AppRun`. `$HERE` is expanded at runtime to the mounted AppDir path. Keys must be valid shell names (`[A-Za-z_][A-Za-z0-9_]*`). |
| `ingredients` | mapping | `{}` | Package sources, target packages, local `.deb`s, exclusions, and overrides. |
| `script` | list of strings/blocks | `[]` | Shell commands executed inside `<app>.AppDir` via `bash -ex` **after** `.deb` extraction and `AppRun` generation, **before** `.desktop` validation and library blacklisting. |
| `post_script` | list of strings/blocks | `[]` | Shell commands executed inside `<app>.AppDir` via `bash -ex` **after** library blacklisting and `.DirIcon` setup, immediately before `appimagetool`. |
| `include_debs` | list | `[]` | Top-level alias for `ingredients.include_debs`. |
| `include_libs` | list | `[]` | Top-level alias for `ingredients.include_libs`. |
| `binpatch` | bool | `false` | Replaces `/usr` with `././` across all files under `usr/` (preserving `/usr/bin/env`) and makes AppRun `cd "$HERE/usr"`. Use cautiously—under `bundle_libc: true` use `binpatch_files:` instead so the bundled `libc` is untouched. |
| `binpatch_files` | list | `[]` | Targeted `binpatch`: relocates `/usr` → `././` only in the listed AppDir-relative files/globs (e.g. `usr/bin/smplayer`, `usr/lib/x86_64-linux-gnu/gthumb/extensions/*.so`), right after extraction and before `script:`. Safe with `bundle_libc: true`. A pattern matching nothing fails the build. Implies `chdir_usr: true` (since v1.1.24 AppRun then also keeps output-file arguments such as `-o out.png` in your folder). Since v1.1.3 `--draft` writes it for native recipes too, instead of `binpatch: true`. Since v1.1.9 a shell script (`#!/bin/sh`, `bash`, `dash`, ...) is rewritten instead: its `/usr` paths become `${_pydeb2ai_usr}/...`, set from AppRun's stable link or the script's own location (see the `--draft` notes below). |
| `auto_binpatch_files` | bool | `true` | When AppRun already works in `usr/` (`binpatch_files:`, `chdir_usr:`, a bundled WebKitGTK), also relocate the bundled files that name a bundled `/usr` dir this host lacks, if every other `/usr` path they name is bundled or missing on the host as well (v1.1.3, see [Automatic `binpatch_files`](#automatic-binpatch_files-v113)). Set `false` to relocate only what `binpatch_files:` lists. |
| `root_launcher` | string | — | AppDir-relative program that must run as root (`usr/libexec/gpartedbin`). The `.desktop` file then starts `usr/bin/pydeb2ai-run-as-root`, which asks `pkexec` to run the AppImage as root (v1.1.3, see [Programs That Need Root](#programs-that-need-root-v113)). `--draft` writes it when the app's launcher script runs a bundled program through `pkexec`. |
| `chdir_usr` | bool | `false` | AppRun runs `cd "$HERE/usr"` before launching so `././share/...` paths resolve inside the AppDir. Relative arguments naming existing files (and a relative `APPIMAGE_DEBUG_LOG`) are made absolute first. Implied by `binpatch` and `binpatch_files`. |
| `prune_docs` | bool | `false` | Deletes `usr/share/{doc,man,info,lintian,bug}` right after extraction, before `script:`. Leave off for apps whose built-in help lives in `usr/share/doc` (e.g. htmldoc). |
| `union` | bool | `false` | Legacy `libunionpreload.so` mode (not recommended on glibc 2.41 / Debian Trixie). |
| `updateinformation` | string | `""` | Passed to `appimagetool -u` for AppImageUpdate delta metadata. |
| `enable_di` | bool | `false` | Legacy `pkg2appimage` compatibility flag. |

### `ingredients:` Keys

| Key | Type | Description |
| :--- | :--- | :--- |
| `dist` | string | Debian/Ubuntu suite name (e.g. `trixie`, `forky`). Required whenever resolving dependencies from APT repositories. |
| `sources` | list | Standard APT `deb` lines (e.g. `deb https://deb.debian.org/debian trixie main contrib non-free non-free-firmware`). `[signed-by=...]` brackets are accepted and ignored. |
| `ppas` | list | Launchpad PPA shorthand (`user/ppa`), expanded automatically to `deb https://ppa.launchpadcontent.net/...` (Launchpad's HTTPS PPA host). A PPA or `sources:` line whose index can't be read stops the build (v1.0.46). |
| `packages` | list | Root packages to resolve and bundle (supports `pkg=exact_version`). Defaults to `[lowerapp]` if omitted. |
| `package` | string | Single-package alternative to `packages:`. |
| `debs` | list | Local `.deb` file paths (relative to current directory or absolute) or direct HTTP/HTTPS `.deb` URLs. Indexed automatically so their `Depends:` are resolved from `sources:`. |
| `ghreleases` | list | GitHub `owner/repo` slugs to fetch the newest matching `amd64`/`x86_64` `.deb` release asset (via the GitHub REST API, falling back to scraping the releases page when the API is rate-limited). |
| `exclude` | list | Additional Debian package names to skip during dependency resolution (e.g. `mesa-libgallium`, `gnupg`, `procps`). |
| `include_debs` | list | Debian packages normally blocked by `data/excludedeblist` that you explicitly want bundled (e.g. `libstdc++6`, `python3`, `libfontconfig1`). |
| `include_libs` | list | Shared library filenames normally stripped by `data/excludelist` that you explicitly want kept (e.g. `libstdc++.so.6`, `libharfbuzz.so.0`, `libfreetype.so.6`). |
| `pretend` | list | Legacy `pkg2appimage` compatibility: packages treated as already satisfied (added to the resolver exclusion set). |
| `script` | list | Commands run inside `./<app>/` before `ingredients.debs` acquisition. |
| `post_script` | list | Commands run inside `./<app>/` after dependency download and before AppDir extraction. |

### Writing Readable `script:` Blocks
Single-line `script:` items are passed verbatim to `bash` (no YAML unquoting, preserving legacy `pkg2appimage` syntax). For multi-line shell or embedded Python scripts, use YAML literal block scalars (`- |`):

```yaml
script:
  - rm -rf usr/share/doc usr/share/man usr/share/info
  - |
    cat <<'EOF' > usr/bin/my-wrapper
    #!/bin/sh
    exec my-tool --flag "$@"
    EOF
    chmod +x usr/bin/my-wrapper
```

---

## 5. Build Lifecycle (Step-by-Step)

Understanding the exact execution order helps when writing `script:` or `post_script:` hooks:

1. **Recipe Parse & Validation:** Parses YAML and rejects unknown/misindented keys.
2. **Work Dir Setup:** Creates `./<app>/` (its `.deb`s are kept across runs) and wipes `./<app>/<app>.AppDir` for a clean build. See [Where pydeb2ai Keeps Files](#where-pydeb2ai-keeps-files-and-when-to-clean-up) for what stays on disk afterwards.
3. **Acquisition & APT Resolution:**
   * Fetches `ghreleases`, runs `ingredients.script`, copies/downloads `ingredients.debs`.
   * Indexes local `.deb`s via `dpkg-deb -f` and remote APT `Packages.gz`/`Packages.xz` in memory. Since v1.0.65 each source's signed `InRelease` is checked first and every `Packages` file against it (see [Signed APT Indexes](#signed-apt-indexes-v1065)).
   * Recursively resolves `Pre-Depends`, `Depends`, `Provides` virtual packages, and `|` alternatives, honoring `excludedeblist`, `exclude`, `bundle_libc`, and `include_debs`.
   * **Host check, packages (v1.0.48):** compares the versioned `Depends` of every resolved package on packages left to the host with the host's `/var/lib/dpkg/status`, and resolves the library packages the host has too old or not at all (see [Host Check](#host-check-v1048)). Runs in `--dry-run` too.
   * Downloads missing `.deb`s into `./<app>/` (skips already-cached files), after the whole tree (host check included) is resolved and 6 at a time since v1.0.56 (`--jobs`). The log shows `Downloading N .deb(s) (X MiB), 6 at a time...`, one `DOWNLOADED [i/N]` line per file and the time taken. A download that fails with a network error is tried twice more before the build stops. Since v1.0.47 every `.deb` from an APT index, downloaded or cached, is checked against the index's `SHA256:`; a cached file that doesn't match is downloaded again, a download that doesn't match stops the build. Since v1.0.64 a `.deb` missing from `./<app>/` is first looked for in the [shared `.deb` cache](#shared-deb-cache-v1064), and every checked `.deb` is added to it.
   * If `--dry-run` is set, prints the summary and exits here.
4. **Extraction:** Runs `ingredients.post_script`, then extracts only the `active_debs` into `<app>.AppDir`.
5. **Initial AppDir Setup:**
   * Copies hicolor icons and initial `<lowerapp>.png` icon.
   * Relocates a bundled WebKitGTK (`webkitgtk-6.0`, `webkit2gtk-4.1`/`4.0`): release WebKit builds start their helper processes only from the compiled-in `/usr/lib/<triplet>/<webkit dir>`, so that one path is rewritten to the same-length `././/lib/...` inside the `libwebkit*gtk` libraries. AppRun then always runs `cd "$HERE/usr"` and sets `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1`, because WebKit's `bwrap` sandbox cannot see the AppImage mount (an `env:` value wins). Book or web content is then not isolated from the user's session.
   * Detects private shared-library directories and writes `AppRun` (with `cd "$HERE/usr"` when `chdir_usr`, `binpatch` or `binpatch_files` is set, or WebKitGTK is bundled).
   * Copies matching `*<lowerapp>.desktop` files to AppDir root.
   * Writes `qt.conf`: for Qt4/Qt5 `usr/bin/qt.conf`; for a bundled Qt6 (v1.0.59) in `usr/bin` and next to every bundled loader (see [Automatic Shims](#7-automatic-shims--appdir-polish)). Legacy `pulseaudio` aux dirs are flattened *before* `AppRun` is written (keeping `gstreamer-1.0/` plugins isolated), so `AppRun`'s library path never lists removed directories.
   * Applies `prune_docs: true` and `binpatch_files:` (declarative replacements for the usual first lines of `script:`).
6. **Recipe `script:`:** Runs user commands with `cwd=<app>.AppDir`.
7. **Desktop Normalization & Validation:** Picks the main `.desktop` file: a file at the AppDir root wins (the first by name, which is also the one AppRun reads); otherwise, since v1.1.4, the file named after the app (`<app>.desktop`, `org.example.<app>.desktop`, or after the app name without its last `-part`, so `emacs.desktop` for `emacs-gtk`), then (since v1.1.8) files whose `Exec=` program the AppDir has over files whose program it lacks, then files shown in menus over `NoDisplay=true` ones, then the shortest name. KDE Connect's shortest file was `kcm_kdeconnect.desktop`, a System Settings page (`Exec=systemsettings kcm_kdeconnect`), and the AppImage quit with "systemsettings: not found"; it now gets `org.kde.kdeconnect.app.desktop`. Up to v1.1.3 it was the first by name, and Emacs got `emacs-mail.desktop` (the mail composer). Strips CRLF, removes non-spec `Version=` lines (outside `1.0`–`1.5`), ensures trailing `;` on list keys, adds `Categories=Utility;` with a WARNING when the file has no `Categories=` (v1.1.4: appimagetool refused Wine's only `.desktop` file), runs `desktop-file-validate`, and strips directory prefixes from `Exec=`.
8. **Caches & Automatic Shims:**
   * Compiles GLib schemas (`glib-compile-schemas`) and MIME DB (`update-mime-database`).
   * Generates relocatable `gdk-pixbuf` `loaders.cache`. Since v1.1.6 native builds do too (with the bundled `gdk-pixbuf-query-loaders`), and the native AppRun uses it: before, native AppImages used the host's loader list, and Xiphos' SVG icons were missing on a host without `librsvg2-common` ("Could not load a pixbuf from .../bullet-symbolic.svg").
   * Under `bundle_libc: true`, installs shims for `glycin` (`usr/bin/bwrap`), `python3` (`--argv0`), `QtWebEngineProcess`, GStreamer's `gst-plugin-scanner` and WebKitGTK's `WebKitWebProcess`/`WebKitNetworkProcess`/`WebKitGPUProcess` when present.
9. **Version Detection & Library Pruning:**
   * Detects app version from `VERSION` file or `<lowerapp>_*.deb`.
   * Applies optional `binpatch` / `union`.
   * **Host check, libraries (v1.0.48):** decides which `data/excludelist` libraries to keep: those from packages the host check bundled, and those whose host copy is missing or lacks symbols or symbol versions bundled files use.
   * Strips blacklisted system libraries (`data/excludelist`), honoring `bundle_libc`, `include_libs` and the host check, and removes `usr/include`, `usr/lib/cmake`, `usr/lib/pkgconfig`, and the `*.la` files in the library dirs (`usr/lib`, `usr/lib/<triplet>`, `lib/...`). Since v1.1.4 `*.la` files in other dirs are kept, with `installed=no`: they are libtool modules, and libltdl opens a module through its `.la` file. ImageMagick's 130+ format modules (`coders/png.la`) are loaded that way; without them the AppImage could read no image at all ("no decode delegate for this image format"), and with `installed=yes` libltdl tried the host's copy in the compiled-in `libdir` first.
9b. **Command-line programs without a `.desktop` file (v1.1.2):** when no `.desktop` file exists anywhere in the AppDir after `script:` (gnuplot), the build writes `<app>.desktop` with `Exec=` the `usr/bin` program named after the app (else the shortest `usr/bin/<app>*`), `Terminal=true` and `Categories=Utility;`, plus a generic placeholder icon (a `>_` prompt) when no icon of that name is bundled. Both are INFO lines. A GUI app that lacks a `.desktop` file should put its own at the AppDir root in `script:`. Earlier, right after extraction, the links that the packages' `update-alternatives --install` calls would make (`usr/bin/gnuplot -> gnuplot-qt` and its `--slave` links) are created from their `postinst` text: the highest priority whose program is bundled wins, and an existing file is never replaced (INFO `Debian alternatives ...`).
10. **Icon Finalization & `post_script:`:** Strips icon extensions in `.desktop`, ensures `.DirIcon` PNG (highest-res PNG or 256×256 SVG conversion; since v1.1.1 an XPM-only icon such as Links2's `usr/share/pixmaps/links2.xpm` is converted to PNG with `convert`, or copied as `<Icon>.xpm`, and an icon that is not in the AppDir at all is a WARNING; since v1.1.2 the build then writes a generic placeholder `<Icon>.png` instead of letting appimagetool stop), runs `post_script:`, and normalizes permissions (`chmod -R a+rX`). It also clears setuid/setgid bits: AppImages are mounted `nosuid`, so the bits never apply, and appimagetool warns about each such file (e.g. PAM's `usr/sbin/unix_chkpwd`, pulled in through polkit).
11. **Type 2 Packaging:** Writes the [bundle manifest](#bundle-manifest-and---outdated-v1064) (`usr/share/pydeb2ai/manifest.json`), scans ELF binaries for highest `GLIBC_2.x` symbol, invokes cached `appimagetool`, and moves the final `.AppImage` (and any `.zsync`) to the resolved output target. The file is named after the `.desktop` file's `Name=`; since v1.1.11 only portable characters stay (ASCII letters, digits, `._+-`; spaces become `_`, accents and symbols such as `™` go), so MAME's AppImage is `MAME_Arcade_Emulator-...AppImage`, not `MAME™_...`. A build with `updateinformation:` keeps appimagetool's name, because its `.zsync` file names the AppImage.
12. **Smoke Test (v1.0.55):** starts the AppDir's `AppRun` under `Xvfb` for 10 seconds and logs what went wrong (see [Smoke Test After Each Build](#smoke-test-after-each-build-v1055)). It runs after packaging, so nothing the app writes can end up in the AppImage, and it never fails the build.

---

## 6. `bundle_libc: true` Mode (Running Newer Debian Apps on Older Hosts)

When packaging an app from Debian Testing (`forky`, glibc 2.43) to run on Debian Stable (`trixie`, glibc 2.41), standard AppImages fail with `GLIBC_2.42 not found`.

Setting `bundle_libc: true` (or passing `--bundle-libc`) solves this cleanly:
* Unblocks `libc6` and `libc-bin` from `excludedeblist`, and keeps every glibc library during library pruning: `ld-linux*`, `libc.so.*`, `libm.so.*`, `libdl.so.*`, `libpthread.so.*`, `librt.so.*`, `libresolv.so.*`, `libnss_*.so.*`, `libutil.so.*`, and since v1.0.53 also `libmvec.so.*`, `libanl.so.*`, `libBrokenLocale.so.*`, `libthread_db.so.*` and `libc_malloc_debug.so.*` (parts of two glibc releases must not be mixed).
* Generates a loader-aware POSIX `/bin/sh` `AppRun` that locates the bundled `ld-linux*.so.*` and executes the target binary via:
  ```sh
  exec "$LOADER" --library-path "$LIB_PATH" "$TARGET_BIN" $BIN_ARGS "$@"
  ```
* Automatically exports `GCONV_PATH`, `GSETTINGS_SCHEMA_DIR`, relocatable `GDK_PIXBUF_MODULE_FILE`, `PYTHONHOME`/`PYTHONPATH`/`PYTHONDONTWRITEBYTECODE=1`, `GI_TYPELIB_PATH`, and `LIBHEIF_PLUGIN_PATH`. Since v1.0.40 it also raises the soft open-file limit (`ulimit -n`) to the hard limit, at most 65536 (native AppRuns too): GtkSourceView 4 with libxml2 2.15 keeps about 700 language files open, and Inkscape crashed with "Too many open files" under the usual 1024. Since v1.0.41 the wrapped Python keeps its versioned name (`usr/bin/python3.14`) as a link to the `python3` shim: Blender looks for it to set `sys.executable`, and without it took `python` from `PATH`, which inside an activated venv made the venv Python's prefix (the bundled numpy was not found). Since v1.0.42, when Python is bundled, AppRun also removes from `PATH` every directory whose parent holds a `pyvenv.cfg` (a virtual environment's `bin`, activated or only added to `PATH`) and unsets `VIRTUAL_ENV`, so no app can pick the venv's Python. `GI_TYPELIB_PATH` also lists private typelib dirs such as gjs's `usr/lib/<triplet>/gjs/girepository-1.0` (`GjsPrivate`), after the public ones.
* Detects `#!` script entrypoints (Python, gjs, shell launchers) and runs them through the bundled interpreter, keeping the shebang's options (`#!/usr/bin/gjs -m`, `#!/usr/bin/env -S gjs -m`). An ELF interpreter such as `gjs` is started through the bundled `ld-linux`; a shim such as the bundled `python3` is run directly.
* Handles `Exec=env NAME=VALUE ... prog` launchers (Audacity: `env GDK_BACKEND=x11 audacity %F`). AppRun sets the variables itself and runs `prog` through the bundled loader; before v1.0.33, `env` started `prog` with the host's loader and the bundled libraries were never found. A variable that is already set (by the recipe's `env:` or the user) keeps its value. `env` with options (`-u`, `-i`, `-S`) is left as it is.
* The loader is found by the name `ld-linux*.so.<digit>`, so an alias such as Audacity's `ld-linux-x86-64.so.2-h` symlink to AppRun is never picked by mistake.
* **`loader_in_bin: true` (v1.0.43):** the kernel's idea of the running program is the loader, not the app, because AppRun runs `ld-linux --library-path ... app`. An app that builds paths from its executable's directory then looks under `usr/lib/<triplet>/`. With this key the build copies the loader to `usr/bin/ld-linux-*.so.<N>` (a real copy: `/proc/self/exe` resolves symlinks), and AppRun and every shim (`python3`, `wrap_bins:`, auto-wrapped helpers, glycin `bwrap`) prefer that copy, so `/proc/self/exe` is in `usr/bin`. Without the key nothing changes. It costs about 250 KB.
* `--draft` also scans script launchers in `usr/bin/` for hardcoded `/usr/share` / `/usr/lib` paths (including a bare `'/usr/share'` prefix, as in Foliate) and lists them in `binpatch_files:`. Since v1.1.4 it also scans the app's executable helper scripts under `usr/lib` (Wine's `usr/lib/wine/wineserver` runs `/usr/lib/wine/wineserver64`) for full paths the package itself ships, and ELF files for `/usr/libexec/<helper>` paths of helpers the package ships and for a NUL-terminated bare `/usr/libexec` when the package has a `usr/libexec` dir (Ptyxis builds `/usr/libexec` + `ptyxis-agent`; without the relocation it stopped at start with "Failed to spawn ptyxis-agent"). Patching a launcher's shebang is safe: AppRun picks the interpreter by its basename.
* Since v1.1.6 `--draft` writes no `binpatch_files:` for apps that find their files by themselves or through their own variables, and sets those variables: Neovim (finds its runtime from its own path), LMMS (`LMMS_PLUGIN_DIR`), GNU Octave (`OCTAVE_HOME`). Relocated, AppRun changed into `usr/` and relative file names broke (`lmms -r song.mmpz -o song.wav` wrote `AppDir/usr/song.wav`).
* Since v1.1.7 `--draft` treats an app as Qt5 when it depends on Qt5 directly and gets Qt6 only through a library (k4dirstat via polkit-qt6), and the build lists the bundled `qt5/plugins` after `qt6/plugins` in `QT_PLUGIN_PATH` when both are bundled (each Qt skips the other's plugins). Before, k4dirstat stopped with "Could not find the Qt platform plugin xcb".
* Since v1.1.7 `--draft` adds Recommends with `-plugin` in their name that are built from the same source package as one of the app's direct dependencies: lxmusic depends on `xmms2-core` and only recommends `xmms2-plugin-alsa` (and the MP3/Vorbis decoders), and without an output plugin the XMMS2 daemon quit at once. The draft also checks the app's own Perl modules (`usr/share/perl5`, `usr/lib/<triplet>/perl5`) for full `/usr` paths the package ships and lists them in `binpatch_files:` (Frozen Bubble's `Games/FrozenBubble/Config.pm` names `/usr/share/games/frozen-bubble`). `vifm` is a self-locating app since v1.1.7 (`VIFM_APPDIR_ROOT`), so it opens in your folder, not in `AppDir/usr`.
* Since v1.1.8 `--draft` also checks the app's own Python modules (`usr/lib/python3*/dist-packages`, and `.py` files under `usr/share/<dir>`) and its launcher scripts in `usr/sbin`, `usr/games` and `usr/libexec` for full `/usr` paths the package ships, and a `usr/bin` script for a `/usr/libexec/<name>` the package ships. Secrets' `gsecrets/const.py` sets `PKGDATADIR = "/usr/share/secrets"` (it stopped with "Failed to open file /usr/share/secrets/resources.gresource"); Luanti's `usr/games/luanti` is a shell script ending in `exec /usr/libexec/luanti/luanti` ("not found"). Luanti's launcher goes into `binpatch_files:`. Python constants are rewritten instead by a `script:` `sed` that builds the path from the module's own location (`os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../../../share/secrets")`), one comment line per module, because some apps join a relocated `././share` path to their module dir (Catfish). Python modules are no longer put in `binpatch_files:`.
* Since v1.1.9 a shell script in `binpatch_files:` (or under `binpatch: true`) is no longer patched to `././`, which only works while AppRun keeps `usr/` as the current folder. Its `/usr` paths become `${_pydeb2ai_usr}/...`, and a line after the `#!` line sets `_pydeb2ai_usr` to `PYDEB2AI_USR`, or, when the script runs outside AppRun, to the `usr/` next to the script. `PYDEB2AI_USR` is a link with a fixed path, `~/.cache/pydeb2ai/stable/<app>/usr`, that AppRun points at the AppDir's `usr/` on every start, so symlinks the script makes keep working when the AppImage is mounted somewhere else next time. Debian's Fritzing launcher links its parts library into `~/.local/lib/fritzing`; as `././/share/...` the links pointed nowhere and Fritzing said "Unable to find parts git repository". Paths in single quotes, quoted heredocs and after another word (`${DESTDIR}/usr`) keep the old `././`, comments are left alone, and `/usr/bin/<prog>` of a program the AppDir lacks stays the host's command.
* Since v1.1.10 the build prefers the `.desktop` files of the recipe's first package (`ingredients: packages:`) over those of its dependencies, both when copying matching files to the AppDir root and when ranking. `gnome-shell-extension-manager` depends on gnome-shell, whose gnome-control-center ships the shorter `org.gnome.Settings.desktop`, and the AppImage started GNOME Settings instead of Extension Manager (`com.mattjakeman.ExtensionManager.desktop`).
* Since v1.1.10 a bundled Qt6 `qt.conf` also gets `Qml2Imports = lib/<triplet>/qt5/qml` when the AppDir has Qt5 QML modules. A Qt5 app whose libraries pull in Qt6 reads the same `qt.conf`, and Qt5 took its QML dir from there: KTouch found no Qt5 module and showed "has encountered a runtime error" (`QtObject is not a type`). Qt6 reads that key only without `QmlImports`, so Qt6 programs are not affected.
* Since v1.1.12 the generated AppRun sets `GUILE_LOAD_PATH`, `GUILE_LOAD_COMPILED_PATH` and `GUILE_SYSTEM_EXTENSIONS_PATH` to the bundled `usr/share/guile/<version>` (and `site/<version>`) and `usr/lib/<triplet>/guile/<version>/{ccache,site-ccache,extensions}` dirs when a `libguile-*.so` is bundled; a value the host already has stays after them. libguile has its dirs compiled in as `/usr/...`, and on a host without Guile 3.0 GnuCash aborted right after its splash screen with no message.
* Since v1.1.12 a bundled Debian/Ubuntu matplotlib finds its data inside the AppImage. Debian patches `get_data_path()` to fall back to `/usr/share/matplotlib/mpl-data` and reads `matplotlibrc` only from `/etc`; the build rewrites that `return` line to the same dir found from the module's own location, and AppRun sets `MATPLOTLIBRC` to the bundled `usr/share/matplotlib/mpl-data/matplotlibrc` unless the user set it. Pitivi and Graphs stopped with "No such file or directory: '/usr/share/matplotlib/mpl-data/matplotlibrc'".
* Since v1.1.12 a bundled R (`usr/lib/R/bin/R`, from `r-base-core`) finds its home inside the AppImage: the launcher script computes `R_HOME_DIR` from its own location instead of `/usr/lib/R` (it ignores an `R_HOME` from the environment), `R_SHARE_DIR`, `R_INCLUDE_DIR` and `R_DOC_DIR` follow it, `usr/bin/R` becomes a link to the script, the `usr/lib/R/etc` links to the host's `/etc/R/...` point at the bundled `etc/R` copies, and `Renviron` (which the package's install script makes) is copied from `Renviron.ucf`. RKWard said "R backend has failed to start"; now its setup check reports the bundled R 4.5 as started.
* Since v1.1.12 the automatic `binpatch_files` (v1.1.3) also relocate a bundled `libpeas-2.so.*` or `libpeas-1.0.so.*` when its `libpeas-2/loaders` (or `libpeas-1.0/loaders`) dir is bundled and not empty. libpeas finds its plugin loaders by joining that subdir to its compiled-in libdir, so Liferea looked for its Python loader on the host ("Could not load plugin loader 'python'") and started without its Python plugins. Like every automatic relocation, this happens only when AppRun changes into `usr/`, that is when the recipe has `binpatch_files:` (Liferea's draft has one for its own binary).
* Since v1.1.12 `--draft` adds the `gir1.2-*` package of every GObject Introspection namespace the app asks for and its dependencies do not bring: `gi.require_version("Adw", "1")` in its Python code (also scripts in `usr/bin` without `.py`), `gi://Gtk?version=4.0` in GJS code, and the dependencies written in the header of its own `.typelib` files. The package name is `gir1.2-<namespace>-<version>` in lower case, or the usual Debian name for namespaces that share a package (`Gdk`/`Gsk` in `gir1.2-gtk-*`, `GstVideo` in `gir1.2-gst-plugins-base-1.0`); it is added only when the suite has it. Ubuntu's `graphs` depends on libadwaita but not on `gir1.2-adw-1`, and even on Ubuntu it stops with "Namespace Adw not available".
* Since v1.1.12 the draft's Python constant rewrite (v1.1.8) also scans the app's private module dirs under `usr/lib/` (not only `dist-packages` and `usr/share/*`). Pitivi keeps its code in `usr/lib/x86_64-linux-gnu/pitivi/python/`, and its `configure.py` has `PKGDATADIR = '/usr/share/pitivi'`: the AppImage stopped with "Error opening file /usr/share/pitivi/ui/...".
* Since v1.1.12 `--draft` also finds Qt SQL driver names stored as UTF-16 (`QStringLiteral("QSQLITE")`), not only as plain bytes, and adds the driver package as in v1.0.62. Kaidan names its driver that way and aborted with "QSqlDatabase: can not load requested driver 'QSQLITE'".
* Since v1.1.13 a `#!` launcher whose interpreter is not bundled (`#!/bin/sh`, `#!/bin/bash`) is started directly under `bundle_libc: true`, so the host's shell runs it and its commands find the bundled programs through `PATH`. Before, AppRun handed the text file to the bundled ld-linux and GPU-Viewer stopped with "invalid ELF header".
* Since v1.1.13 the `.desktop` repair no longer adds a trailing `;` to `Implements=`, and removes one that is there: desktop-file-validate 0.28 reads it as an empty interface name, and Nextcloud's build stopped at the desktop check.
* Since v1.1.13 an `Exec=gapplication launch <app-id> ...` line is rewritten to the program the bundled `usr/share/dbus-1/services/<app-id>.service` names (its `usr/bin` name when one links to it), keeping the `.desktop` arguments, and `DBusActivatable=true` is dropped: `gapplication launch` asks the session bus to start the app, which only works when the package is installed. gjs launchers' `imports.package.init({prefix: "/usr", libdir: ...})` paths become `(GLib.getenv("APPDIR") || "") + "/usr..."`, so gjs loads the app's GResource files from the AppImage. GNOME Maps quit with "The name org.gnome.Maps was not provided by any .service files" and then "Unable to load file ... resource:///org/gnome/Maps/src/main.js". `--draft` no longer guesses `startup_wm_class: gapplication`.
* Since v1.1.13 AppRun sets `LIBGWEATHER_LOCATIONS_PATH` to the bundled `usr/lib/<triplet>/gweather-locations/Locations.bin` (since v1.1.16 also `usr/lib/<triplet>/libgweather-4/Locations.bin`, where trixie keeps it) (unless the recipe sets it). libgweather has that path compiled in as `/usr/...`, and GNOME Maps aborted with "Failed to open database .../Locations.bin" on a host without `gweather-locations` as soon as it looked up a place.
* Since v1.1.13 `--draft` writes a note when the app's dependency tree has a package whose part runs as its own D-Bus daemon (evolution-data-server, ksystemstats, gnome-keyring, geoclue-2.0, gnome-online-accounts, localsearch): D-Bus starts only the host's copy, so a host without the package loses that part. GNOME Contacts on a host without Evolution Data Server closed its setup window.
* Since v1.1.21 quoted `/usr` data paths in bundled Perl code (`"/usr/share/<app>/..."`, `'/usr/libexec/<app>'`) become `(($ENV{APPDIR} // "") . "/usr/...")` when the AppImage has that path, as Python's already were (Auto Multiple Choice's help and icon dirs). Perl's own modules, POD, comment lines and text after `__END__` stay, so do the desktop's shared dirs and bundled programs. `prune_docs: true` keeps the `usr/share/doc/<name>` dirs that bundled Perl code names this way (AMC's HTML help).
* Since v1.1.21 a bundled `sensible-browser` (Debian's sensible-utils) is replaced by a small script that runs `$BROWSER` with the host's environment, else the desktop's default browser through `xdg-open`. Debian's own one fails on a desktop without an `x-www-browser` alternative, for example with Firefox installed by hand in the home dir (Auto Multiple Choice's Help menu: "x-www-browser: not found").
* Since v1.1.21 `--draft` sets `startup_wm_class:` to the `.desktop` file's name when it is an app ID (`org.gnome.Notes`) and the app uses GTK 4, which names its windows after the app ID (GNOME Notes, GNOME Mines, Déjà Dup). Under `bundle_libc` AppRun gives SDL games their window class (`SDL_VIDEO_X11_WMCLASS`, `SDL_APP_ID`: the `.desktop` file's `StartupWMClass=`, else the program's name), because SDL names its windows after the bundled loader (`ld-linux-x86-64.so.2`, FreedroidRPG); a value the user set wins.
* Since v1.1.21 a program that reads `$APPDIR` itself (its binary has the string `APPDIR`) is not relocated automatically (X-Moto, Mana: `$APPDIR././/share/...`), and when the AppImage has such a program, each `usr/share/games/<name>` gets a `usr/share/<name>` link (X-Moto reads `$APPDIR/usr/share/xmoto`). A bundled link to an `/etc` file the AppImage has and the build host lacks now points at the bundled file (Filius: `config/filius.ini -> /etc/filius.ini`).
* Since v1.1.22 `.desktop` files with `Type=` in the wrong case (`application`) are fixed, and `DBusActivatable=` is dropped from a file whose name is not an app ID (MystiQ, GearHead 2: desktop-file-validate stopped the build). A program whose real name ends in `.bin` is wrapped like any other (Kodi's `kodi.bin`, before it was taken for a wrapped program's moved copy and ran on the host's loader). AppImages with no ELF file at all build (`ARCH` is set for appimagetool: PixelMed's Java tools), and `--draft` adds `default-jre` when the app's launcher scripts run `java` but it depends on no Java runtime.
* Since v1.1.22 `--draft` sets `loader_in_bin: true` for programs that use SDL's `SDL_GetBasePath()`, which reads the same `/proc/self/exe` link (Blupimania, Planet Blupi: `<base>../share/<game>`). `.desktop` `Exec=` arguments naming `/usr` files the AppImage has point into it (Drascula's `scummvm -p /usr/share/scummvm/drascula/en`). `usr/bin` links to `qtchooser` point at the real Qt tool, and the Qt5 `qt.conf` prefix is the tree with plugins or QML, not `usr/lib/qt5` with only `bin/` (2FA Manager runs `qmlscene`). `/usr` paths stored as UTF-32 strings (wxWidgets' `wxT("...")`) are relocated like UTF-16 ones (QuteMol's images).
* Since v1.1.22 a relocated program that changes into its own data dir finds it again from there: each `usr/share/...` dir its relocated strings name gets a `share` link back to `usr/share` (Asylum: `chdir("././/share/games/asylum")` twice). Text config files (`.inp`, `.conf`, `.cfg`, `.ini`, `.rc`) that a relocated program names, or that sit in a dir it names, get their `/usr` paths relocated too (projectM's `config.inp`: `Preset Path = /usr/share/projectM/presets`).
* Since v1.1.25 a GNUstep app under `bundle_libc` runs through a copy of the bundled loader in `X.app/gnu-gnu-gnu/X`, so GNUstep finds the app's bundle and names the app and its windows after it (Gomoku, SimpleAgenda, Terminal). A `wrap_bins:` shim of the app's program uses the same copy.
* Since v1.1.25 shell scripts and Tcl scripts find the app's own `/etc/<name>` files in the AppImage (GNUmed, OpenRefine: `${_pydeb2ai_usr}/../etc/<name>`; pfm: `$::env(APPDIR)/etc/pfm.conf`), and Tcl scripts find their bundled `/usr` data (Magic's toolbar images). A config value under `/usr` that the Tcl script joins with its own folder is made relative (pfm's `languageDir`).
* Since v1.1.25 libraries in an absolute RUNPATH folder of a bundled program are on the library path (MusE's `/usr/lib/muse/modules`), `--draft` finds runtime libraries whose package name differs from the library name (`libmuparser2v5`, `libqhull-r8.0`), and Debian's JNA jars get the bundled `libjnidispatch` added, because Debian's JNA only looks for it in `/usr/lib/jni` (Xperia Flashtool).
* Since v1.1.25 a binpatched program that sets a child process's folder (`QProcess::setWorkingDirectory`) starts bundled tools by bare name through `PATH`, with `usr/<tool> -> bin/<tool>` links for its own exists() check (VYM's zip and unzip). Python `"/usr/share/<dir>/%s"` and `{}` format paths are relocated when the folder is bundled (Inkcut).
* Since v1.1.25 a launcher's `dpkg-architecture -qDEB_HOST_MULTIARCH` (or `-qDEB_HOST_ARCH`) is replaced by its value (GEOTRANS), `--draft` keeps programs that name their own `/usr/share/doc/<pkg>/<dir>` (xyscan) and sets `SIMUTRANS_BASEDIR`, and `.desktop` files get an `X-` prefix on unregistered categories (kgames) and lose action groups that `Actions=` doesn't list (McStas).
* Since v1.1.24 the AppRun of a recipe that changes into `usr/` (`binpatch_files:`, `chdir_usr:`) also makes the file name after an output option absolute when its folder exists where you started the AppImage: `-o out.png`, `--output out.pdf`, `--outfile=sub/x.ps`, `--output-file`, and `-f name.ext`. Up to v1.1.23 only existing files were rewritten, so a file the program was about to create (`htmldoc -f a.pdf a.html`) was written inside the AppImage and the program still reported success. Values with `=` or `,` (`-o key=value`) and names whose folder does not exist are left alone.
* Since v1.1.24 `--draft` writes no `binpatch_files:` for gnuplot and htmldoc and sets their own variables instead (`GNUPLOT_DRIVER_DIR`, `GNUHELP`, `GNUPLOT_PS_DIR`, `GNUPLOT_LUA_DIR`, `GNUPLOT_LIB`; `HTMLDOC_DATA`, `HTMLDOC_HELP`), as the verified recipes do: relocated, AppRun changed into `usr/` and gnuplot's `set output "x.png"` and htmldoc's PDFs landed there. For such apps under `bundle_libc` the draft also writes `chdir_usr: false`, so relocating a bundled library (libasound's `/usr/share/alsa` in a forky gnuplot) does not bring the folder change back.
* Since v1.1.24 `--draft` adds the app's known extras from `data/extras` (see [Known Extras for Drafts](#known-extras-for-drafts-v1124)): optional packages, excludes and variables that the finished recipes in `verified_yml/` add to a plain draft (Brasero's burning tools, Xsane's OCR, Sigil's dictionary, Kdenlive's effects). A `# Note` line lists what was added.
* Since v1.1.23 `.desktop` files are repaired in more ways before validation: keys that do not belong in a `[Desktop Action]` group are dropped (Aladin's `Terminal=`), a single-quoted `Exec=` word is unquoted (Cycle), `pkexec env VAR=$VAR` in front of the program is dropped with a warning (KSystemLog), a localized key without its base key gets one (Glob2's `GenericName[en_US]`), a missing `Type=` becomes `Type=Application` (TetraProc), and a relative `Icon=` path names the bundled file or its base name (Lomiri Radio's `assets/logo.png`).
* Since v1.1.23 every executable shell script under `usr/` whose `/usr` paths the AppImage all has is relocated like a `binpatch_files:` entry, wherever it is (Nexuiz's `usr/games/nexuiz`, WordNet's Tcl script `usr/share/wordnet/bin/wnb` and its sh line, Display Dhammapada); a script that also names a path only the host has, or a whole shared dir such as `/usr/share`, keeps its paths. `auto_binpatch_files: false` turns this off. A launcher's `/etc/alternatives/java` becomes the bundled runtime (JFractionLab).
* Since v1.1.23 `--draft` no longer byte-patches Python launchers in `usr/games` (pyRacerz, SolarWolf: the build relocates their paths), lists programs whose only `/usr` is a bare `"/usr"` or `"/usr/"` prefix joined to their data dir (GtkCrypto, Powermanga), and programs with UTF-32 `/usr` strings (Einstein); it adds a Doom engine's recommended IWAD (`freedoom` for Chocolate Doom), keeps the PyQt5 of a package that depends on it (Krop), and sets `loader_in_bin: true` for `/proc/self/exe` stored as code (Glob2). `prune_docs` keeps a `usr/share/doc/<name>` dir that a bundled program names (massXpert 3), Python's quoted `/usr/share/locale` is relocated when the app ships its own `.mo` file (Loook), and so is a quoted path to one bundled font or icon file. With `loader_in_bin`, a program in `usr/lib/<app>/` finds `../../share` through an AppDir-level `share` link (Notepadqq). OGRE's `plugins.cfg` `PluginFolder=` and `resources.cfg` locations point into the AppImage (Funguloids).
* Since v1.1.21 `--draft` adds the typelib packages that Perl code asks for with `Glib::Object::Introspection->setup(basename => ..., version => ...)`, and it looks for them in the app's architecture-independent packages of the same source too (up to 20 MB; Auto Multiple Choice's `auto-multiple-choice-common` asks for Notify 0.7).
* Since v1.1.20 Python paths in triple quotes (`"""/usr/lib/x"""`) are relocated like other strings, by the build and by the draft's `script:` lines (IDJC). Bundled Python scripts with `#!/usr/bin/python3` get `#!/usr/bin/env python3` when the AppImage ships that Python, so a script another program runs by its path uses the bundled interpreter, not the host's (system-config-printer).
* Since v1.1.20 a bundled perl under `bundle_libc` sees itself as the perl shim in `$^X`, not the bundled loader, so scripts that re-run perl with `exec($^X, ...)` work (Auto Multiple Choice). AppRun loads a one-line module through `PERL5OPT` for this; host programs get `PERL5OPT` back as it was.
* Since v1.1.20 a `.desktop` `Name=` with a `/` gives a plain AppImage file name (HelpMan's "Manuals / Guides / Tutorials" had stopped appimagetool).
* Since v1.1.19 the main `.desktop` file may carry a version number after the app's name (`org.kde.kmail2.desktop` for `kmail`; KMail's AppImage had started KTNEF), and `Actions=` names without a `[Desktop Action ...]` group are dropped instead of stopping the build (Kylin Burner).
* Since v1.1.19 a shell launcher's sibling programs named by their full path count for `--draft`'s `binpatch_files`, and the build also relocates the bundled shell scripts a patched launcher runs (DavMail's `davmail` → `davmail-server` → `/usr/bin/java`). When no package ships `usr/bin/java` but a Java runtime is bundled, the build links it.
* Since v1.1.19 the automatic `binpatch_files` for dependency libraries that name bundled dirs also runs under `bundle_libc` without `chdir_usr`, and turns `chdir_usr` on unless the recipe sets it (Image Analyzer's libmirage plugins). A binpatched program's own `/etc/<name>` dir that only the AppImage ships is read from it through a `usr/etc` link (Amphetamine).
* Since v1.1.19 AppRun starts the bundled D-Bus session services that the host's bus cannot start, such as evolution-data-server for GNOME Notes or GNOME Terminal's own server, and stops them when the app quits (the app's own server keeps running and quits by itself). Desktop services such as portals, keyrings, wallets, dconf, search and accessibility are left to the host.
* Since v1.1.19 `--draft` adds the plugin packages that a direct dependency library recommends when they are built from that library's own source (Kontact's `libgrantleetheme-plugins`), and links Endless Sky's data into `usr/`, where it looks for it.
* Since v1.1.18 Python data paths are relocated in more forms: a raw string (`r"/usr/share/x"`, eric), a bare `"/usr/share"` in a module that also names a data dir the AppImage ships (Hamster's `DATA_DIR`), and `os.path.join("/", "usr", ...)` (Bookletimposer). A Python launcher in `usr/bin` is no longer binpatched when the build can rewrite its paths, because `'.' + "/usr/share/x"` broke (Video Downloader). A program that reads `$APPDIR` itself (FreedroidRPG) is not binpatched either.
* Since v1.1.18 a shell launcher that a `usr/bin` link or a `.desktop` `Exec=` points to outside the bin dirs is relocated like the others (Kupfer, Fracatux), and such an `Exec=` program gets a `usr/bin` link. A Tcl script that sh restarts with `exec wish "$0"` gets its `/usr` and own `/etc` paths as `$::env(PYDEB2AI_USR)` instead of a shell line Tcl would read (tkrev). A binpatched game in `usr/games` gets a `usr/games/share` link for paths it opens after changing into its own folder (Lugaru).
* Since v1.1.17 the build rewrites `/usr` paths in bundled Tcl `pkgIndex.tcl` files to paths relative to the index (`$dir`), when they name a bundled file (Debian's Tk index loads `libtk8.6.so` by its full path), and binpatch also relocates `/usr/...` strings stored as UTF-16 (Qt's `QStringLiteral`) when they name a bundled file. A `wrap_bins:` pattern wraps only programs, never the shared libraries it matches. Python paths that the build or `--draft` rewrites are found from the module's real file (`realpath`), so they work when the module is started through a link. `.desktop` files are validated after the `Exec=` clean-up, which now also unwraps `sh -c '...'` (single quotes) and its `NAME=value` assignments (those naming `/usr` are dropped). Excluded libraries that a bundled Python module opens with ctypes by name (`'libusb-1.0.so.0'`) are listed among the libraries the host must provide.
* Since v1.1.17 `--draft` adds what a package recommends when it depends on nothing at all, since then its program comes from the recommended package (FreeDM's Doom engine).
* Since v1.1.16 AppRun puts the bundled `usr/lib/jni` dirs on `LD_LIBRARY_PATH` when a Java runtime is bundled (Java's `System.loadLibrary` searches it), appends the bundled `etc/xdg` to `XDG_CONFIG_DIRS` (after the host's), points `ASPELL_CONF` at the bundled `usr/lib/aspell`, and sets `TESSDATA_PREFIX` and `TCL8_6_TM_PATH` when those dirs are bundled. The build makes aspell's `.rws` word lists with the bundled aspell (Debian makes them in postinst), lets Perl's `diagnostics.pm` find `perldiag.pod` next to itself, and under `loader_in_bin` links `usr/bin/share` to `../share` for apps that open their relocated `././share/...` path from their own program directory. Also under `loader_in_bin`, the programs next to the app's real executable (when `usr/bin` or `usr/games` only links to it) get links in `usr/bin`, unless the name is taken, for apps that start helpers from their own directory (Hedgewars runs `usr/bin/hwengine`).
* Since v1.1.16 `--draft` relocates shell launchers that set `prefix=/usr` and build their paths from it, adds `gweather-locations` when the app uses libgweather 4, and names zeitgeist in its D-Bus daemon note.
* Since v1.1.15 Java apps work without a host Java: java-wrappers pick the bundled runtime, `/usr` entries in bundled jars' `Class-Path:` become relative, and a `usr/bin` link to an executable `.jar` becomes a `java -jar` launcher.
* Since v1.1.15 the build rewrites quoted `/usr/share/...` and `/usr/lib/...` paths in all bundled Python modules (not only the app's own) when the AppDir has that path, relative to the module's own location, and a bundled Python's `ctypes.util.find_library` looks in the AppImage first.
* Since v1.1.15 AppRun sets `TCLLIBPATH` to the bundled Tcl package dirs, a statically linked program is started without the bundled loader, and the Qt5 `qt.conf` names the bundled data dir when QtWebEngine's resources are bundled.
* Since v1.1.15 only one `.desktop` file is placed in the AppDir root, an empty `Icon=` and unregistered `OnlyShowIn`/`NotShowIn` values are removed, and `prune_docs` keeps doc files that other bundled files link to.
* Since v1.1.15 `--draft` adds GStreamer's playback plugins for apps that use GStreamer through GObject introspection, and the Qt SVG plugin for every Qt5 app.
* Since v1.1.14 the bundled Java runtime's programs (`java`, ...) are linked into `usr/bin` when it has them, as Debian's update-alternatives does, and the `/usr` paths of a bundled `usr/lib/java-wrappers` (sourced by Java launchers such as BaseX's) become `${_pydeb2ai_usr}`.
* Since v1.1.14 a Qt5 bundle gets its `qt.conf` (`Prefix` = the bundled `qt5` tree) next to every bundled loader too, not only in `usr/bin`: under `bundle_libc` Qt sees the loader as its executable, and without it Qt5 used the host's QML directory.
* Since v1.1.14 `imports.package.init` paths are also relocated in a gjs ES module without a `#!` line in `usr/share/<app>/` (GNOME Extensions' launcher runs `gjs -m <file>`).
* Since v1.1.14 the `.desktop` repair writes boolean keys (`StartupNotify=`, `Terminal=`, `NoDisplay=`, ...) in lower case; desktop-file-validate rejects `True`.
* Since v1.1.14 `--draft` adds a binary to `binpatch_files` when it names another program of its own package by its full `/usr/bin`, `/usr/sbin` or `/usr/games` path (xvier's `/usr/games/xvier_prog`).
* Since v1.1.14 a bundled `etc/openmw/` (openmw-data) is copied next to the program as OpenMW's local config, with `openmw.cfg`'s `/usr` paths written as `?local?<relative path>`: OpenMW builds its /etc path in code, where binpatch cannot reach it.
* Since v1.1.14 `--draft` adds `dde-qt6integration` (`dde-qt5integration` for Qt5) when the app uses Deepin's DTK widgets: without its `chameleon` style the app crashes at start.
* Since v1.1.14 the smoke test writes the app's output to `<app>/smoke-test-<app>.log` (it was `smoke-test-output.log`).
* Since v1.1.11 `binpatch`/`binpatch_files` keep two kinds of host path: `/usr/local/...` (no package ships it; also in shell scripts) and paths of polkit authentication agents (`polkit` or `policykit` anywhere in the path) the AppDir lacks. Riseup VPN's binary looks for its helper in `/usr/local/sbin` and for the session's polkit agent in `/usr/lib/mate-polkit`, `/usr/lib/policykit-1-gnome` and `/usr/lib/kde4/libexec`; as `././` paths those lookups pointed into the AppImage.
* Since v1.1.11 `--draft` warns (a `# Warning  :` line and a log WARNING) when the app's package installs polkit actions (`usr/share/polkit-1/actions/*.policy`) and has no `root_launcher:`. Such an app runs a helper as root through polkit, which only works when the host has the Debian package installed (Riseup VPN: "Could not find helpers. Please check your installation"; KDE Partition Manager's disk access).
* Since v1.1.10 the draft's Python constant rewrite (v1.1.8) skips files under the dirs `prune_docs: true` removes. Hatari ships an example in `usr/share/doc/hatari/hconsole/` that names its data dir; the `sed` line for it failed the build, because the file was gone when `script:` ran.
* Since v1.1.9 `--draft` warns (a `# Warning  :` line in the draft header and a WARNING in the log) when the app's binaries name a config file its package ships in `/etc` (in full, or as a bare `/etc` plus the file name, like Srain's `builtin.cfg`) or a `/var/games/<name>` dir. The AppImage cannot redirect either: Srain read the host's missing `/etc/srain/builtin.cfg` and showed `File "(null).css" not found`; Slash'EM stopped with "/var/games/slashem/perm_lock: No such file or directory", a dir only the Debian package's install creates.
* Since v1.1.8 `--draft` adds the GStreamer playback plugins (base, good, libav, gl, pulseaudio and the toolkit's video sink, with the `GST_PLUGIN_SYSTEM_PATH_1_0`/`GST_PLUGIN_SCANNER_1_0`/`GST_REGISTRY_1_0` paths) to native GUI apps too, whenever GStreamer is bundled and the app depends on no plugin package. A bundled libgstreamer looks for plugins only next to itself in the AppDir, never in the host's plugin dir, so Lollypop (GStreamer through Python GI) quit at start without `playbin`. Before, only `bundle_libc` drafts of apps linking libgstreamer directly got them.
* Since v1.1.8 a KDE Qt Quick app that gets `plasma-integration` (`QT_QPA_PLATFORMTHEME=kde`) also gets `qml6-module-org-kde-desktop`, the `org.kde.desktop` Qt Quick style that theme selects: Haruna showed no window ("module \"org.kde.desktop\" is not installed"). `qmmp` is a self-locating app since v1.1.8 (`QMMP_PLUGINS`): with its plugin paths relocated it still found no user interface plugin and quit.
* Since v1.1.7 the automatic `binpatch_files` also counts a bundled program named by its full path (`/usr/bin/xmms2d` in `xmms2-launcher`) when the host lacks it.
* Since v1.1.6 relocation keeps `/usr/bin/<prog>` and `/usr/sbin/<prog>` strings whose program the AppDir does not bundle: they are host commands. Claws Mail's default "local sendmail" command had become `././/sbin/sendmail -t -i`.
* Since v1.1.5, when the app depends on lilv (`liblilv-0-0`), `--draft` adds the app's Recommends that provide `lv2-plugin` (every one in a `|` group, because the app loads each plugin by its URI: EasyEffects' Bass Enhancer is Calf's), with a note: EasyEffects' effects are all LV2 plugins it only recommends (`lsp-plugins-lv2`, `mda-lv2`, `zam-plugins`).

### Important Pairing Rules for `bundle_libc: true`
* **Newer core libraries (C++ runtime, Pango, Fontconfig, HarfBuzz, Wayland, libgpg-error):** since v1.0.48 the build's [host check](#host-check-v1048) keeps the ones the building host has too old, so new recipes need no `include_debs:`/`include_libs:` for them, and `--draft` no longer writes them. Recipes made before v1.0.48 keep their lists; they still work, and the build log names the entries this host would not need. To build an AppImage for a host older than the one you build on, keep explicit lists (the check only knows the building host).
* **GPU drivers:** Always exclude `mesa-libgallium`, `libegl-mesa0`, and `libglx-mesa0` so the app uses the host's GPU driver stack rather than bundling hundreds of megabytes of mismatched Mesa drivers.
* **Helper programs and media:** List the app's own helper programs (under `usr/libexec/<app>/` or the app's `usr/lib` directories) in `wrap_bins:`; `--draft` does this automatically, and the build log warns about any it can see that are still unwrapped. Media playback needs the GStreamer plugin packages in `packages:`; the plugins that `data/excludedeblist` blocks (`-base`, `-good`, `-ugly`, `-pulseaudio`) also need `include_debs:`. The `GST_*` settings and the scanner wrapper are automatic.
* **Hardcoded `/usr` paths:** Never use global `binpatch: true` (it would rewrite the bundled glibc). List the app's own binaries/modules in `binpatch_files:` instead; this replaces the older `sed -i 's|/usr|././|g' ...` + `sed -i '/^EXEC_LINE=/i cd "$HERE/usr"' ./AppRun` script pair, which `--draft` no longer emits.

---

### Slimming Down a Recipe After Upgrading the Host (e.g. Trixie → Stable Forky)

A recipe targeting **Debian Forky** on a **Debian Trixie** host has to bridge a glibc and core-library ABI gap (e.g. Forky's newer `glibc`, `libstdc++6`, `libglib2.0`, or toolkit libraries that Trixie does not yet ship). That is why a cross-release recipe needs `bundle_libc: true` along with extra `include_debs:` / `include_libs:` overrides and bundled runtime packages.

Once your host itself is upgraded to **stable Debian Forky**, the host already provides that matching `glibc` and base system ABI. You can simplify the exact same recipe to produce a much smaller, faster-launching native AppImage:

| Recipe Setting | Forky App on Trixie Host (Cross-Release) | Forky App on Stable Forky Host (Native) |
| :--- | :--- | :--- |
| **`bundle_libc:`** | `true` (required for newer glibc & `ld-linux`) | Remove / `false` (uses host glibc directly) |
| **`include_debs:` / `include_libs:`** | Often needed for newer `libstdc++6`, `libgcc-s1`, `libglib2.0`, `libpango-*`, etc. | Remove any overrides that were only needed to bridge Trixie's older base libraries |
| **`exclude:` (Mesa / GnuPG / `procps`)** | Keep excluded (use host GPU drivers) | Keep excluded (use host GPU drivers) |
| **AppRun & Shims** | Loader-aware `AppRun` + `glycin`/Python/QtWebEngine libc shims | Lightweight native `AppRun` (no bundled loader) |
| **Typical Result** | Larger, self-contained across older hosts | Slimmer AppImage, fewer `.deb`s, faster startup |

**Quick migration checklist when moving a recipe to a matching host release:**
1. Remove `bundle_libc: true` (or omit `--bundle-libc`).
2. Remove `include_debs:` and `include_libs:` entries that only existed to satisfy Forky's newer ABI on Trixie.
3. Run `./pydeb2ai --dry-run YourRecipe.yml` to verify zero unresolved packages, then rebuild and test launch.
4. Keep `bundle_libc: true` only if you still plan to copy and run that AppImage on older hosts (such as Debian Trixie or Bookworm).

**Native recipe sets (v1.0.50):** `verified_yml/trixy_on_trixy/` and `verified_yml/forky_on_forky/` hold the same 28 apps as native recipes (no `bundle_libc`; the trixie set also has Dia since v1.0.56, Links2 since v1.1.1, Gnuplot, Genius and Gnome-genius since v1.1.2, and GParted, GSmartControl, HandBrake, SimpleScreenRecorder, Stellarium, Tux Paint and Wesnoth since v1.1.3, Emacs since v1.1.4, Catfish and GNU Octave since v1.1.5, and LMMS and Neovim since v1.1.6), for building and running on trixie and on forky. The forky set was made from the trixie set and the earlier Forky-on-Trixie recipes with this checklist; what forky itself changed:
* **Qt6 instead of Qt5:** forky's VLC (3.0.24-6) and QDirStat (2.0) are Qt6 builds, so their recipes point `QT_PLUGIN_PATH` at `qt6/plugins` and bundle `qt6-svg-plugins` and `qt6-image-formats-plugins` (with the Qt5 path VLC stops with "Could not find the Qt platform plugin xcb").
* **Packages missing from forky:** HexChat is gone from Debian testing and unstable, and XSane is in unstable only. Their forky recipes add the trixie suite as a fallback source: pydeb2ai takes the highest version, so everything forky has still comes from forky.
* **QGIS** comes from Debian forky itself (3.44); the trixie recipe keeps the qgis.org LTR repository.
* **SMPlayer:** forky's mpv 0.42 no longer accepts `--input-x11-keyboard`, which SMPlayer 25.6 passes, so the forky recipe keeps the mpv wrapper that drops it (without the bundled loader). trixie's mpv 0.40 needs none.
* Pdfbooklet, Weasis and Zoom still take the local `.deb` files named in `debs:`.

Since v1.1.6 every native AppDir gets the generated native script. Up to v1.1.5 a native recipe with no `env:`, `binpatch:`, private library directories or bundled typelibs got the upstream AppRun binary, which always changes into `AppDir/usr` before starting the program: `nvim notes.txt` opened an empty `AppDir/usr/notes.txt`, and `:w` wrote there. The script changes folder only when `chdir_usr` (or `binpatch`/`binpatch_files`) asks for it. It also sets `GI_TYPELIB_PATH` (v1.0.50: PDF Arranger stopped with "Namespace Gtk not available" under the upstream binary). Since v1.1.7, when the AppDir bundles `usr/bin/perl`, both AppRun kinds set `PERL5LIB` to the bundled Perl module dirs (in the order of Debian's `@INC`), and the native one runs a bundled `#!/usr/bin/perl` script with the bundled perl (its `#!` switches still apply). Before, Frozen Bubble ran on the host's perl and stopped with "Can't locate Data/Dumper.pm". Since v1.1.9 both AppRun kinds also set `GNUSTEP_CONFIG_FILE` when the AppDir has `etc/GNUstep/GNUstep.conf`: they write a copy whose `/usr` paths point into the AppDir to `$XDG_RUNTIME_DIR` (or `$TMPDIR`, `/tmp`), readable only by you (GNUstep ignores a config file others can write). Without it a GNUstep app found no display backend on a host without GNUstep (TextEdit.app: "Unable to find backend back").

### Host Check (v1.0.48)

pydeb2ai builds on the machine the AppImage will run on, so it no longer has to guess which host libraries are "recent enough". `data/excludedeblist` and `data/excludelist` still say what is normally left to the host; the host check then looks at the host itself and bundles what it actually lacks. On by default; `host_check: false` or `--no-host-check` turns it off.

1. **Packages (APT phase).** For every resolved package, each `Pre-Depends`/`Depends` relation on a package left to the host by `data/excludedeblist` is compared with the host's installed version from `/var/lib/dpkg/status` (or anything installed that `Provides` it). Debian's shlibs and symbols files raise these minimum versions exactly when a package uses newer symbols, so a too-old host package means missing symbols. A library package (`lib*`, `zlib1g`) the host has too old, or not at all, is resolved and bundled, with its own dependencies:
   `Host check: bundling libgpg-error0 (libgpgme45 needs libgpg-error0 (>= 1.50), host has 1.47-3build2.1)`.
   * Split source families (v1.0.53): the libraries of one source package share private ABI and are released together. When a bundled package pins an excluded one exactly (`libpangoxft-1.0-0` needs `libpango-1.0-0 (= 1.57.0-1)`) and the host's copy is another upstream release (or missing), the pinned package is bundled too. Once the check has bundled a package, the excluded packages of the same source that bundled packages depend on follow it on the same condition (`libpangoft2-1.0-0` after `libpango-1.0-0`). Another Debian revision of the same upstream version is accepted (`libcairo2` 1.18.4-1 on the host, 1.18.4-3 bundled). Packages that were never excluded do not start a family: a bundled `libxcb-render0` does not pull in `libxcb1`.
   * Other `=` pins and upper bounds (`<<`, `<=`) are skipped: they tie packages of one source together, not to a minimum ABI.
   * Graphics drivers (Mesa, `libgl1`, `libegl1`, `libgbm1`, `libdrm2`, ...) and, without `bundle_libc`, `libc6` are never bundled: installed but too old ones are a WARNING (`update the host, or use bundle_libc: true`), missing ones (a headless host's Mesa) go on the INFO line below.
   * Non-library packages (`fontconfig-config`, `dpkg`, `dictionaries-common`) are listed on one INFO line and left alone, as are library packages the recipe's `exclude:` names.
   * The recipe's own `exclude:` and `pretend:` entries are never overridden.
   * Without a dpkg database (a non-Debian host) this part is skipped with an INFO line.
2. **Libraries (prune phase).** Every `data/excludelist` library in the AppDir that a bundled file needs is compared with the host's copy (found through `ldconfig -p` and the usual lib dirs, same ELF class and machine):
   * libraries of packages the first step bundled are kept outright;
   * a library is kept when the host has no copy, when bundled files need a symbol version node the host's copy does not define (`GLIBCXX_3.4.34`, `GCC_15.0.0`), or when they use symbols the bundled copy defines and the host's lacks (`hb_ft_font_get_ft_face`, `wl_fixes_interface`, `FcConfigSetDefaultSubstitute`):
     `Keeping excluded library (host check): libharfbuzz.so.0: bundled files use 3 symbol(s) the host's copy lacks: hb_calloc, hb_free, hb_ft_font_get_ft_face (e.g. usr/lib/x86_64-linux-gnu/inkscape/libinkscape_base.so.1.4.3.0)`;
   * libraries that must match the host's drivers or daemons (`libGL`, `libEGL`, `libGLX`, `libGLdispatch`, `libOpenGL`, `libgbm`, `libdrm`, `libglapi`, `libjack`, `libpipewire-0.3`) are never kept; a host copy that lacks symbols is a WARNING, a missing one only appears in the `Host must provide` report. glibc is handled by `bundle_libc` as before.
3. **After pruning**, libraries left to the host are checked for symbol versions bundled files need: `WARNING Host check: the host's libfoo.so.1 lacks FOO_2 (needed by ...)`.
4. **Needless overrides.** INFO lines name the `include_debs:` entries whose every bundled use the host's version satisfies, and the `include_libs:` entries whose host copy covers every bundled use: `the entries may be unneeded here, not on older hosts`.

The check only knows the building host. An AppImage built on Debian forky and copied to a trixie machine needs the older host's view: build it there, or keep explicit `include_debs:`/`include_libs:`.

### Host Programs Get the Host's Environment (v1.0.52)
AppRun points many variables at the AppDir: `PYTHONHOME`, `GCONV_PATH`, `GDK_PIXBUF_MODULE_FILE`, `GSETTINGS_SCHEMA_DIR`, the GStreamer, MLT and Qt plugin paths, a recipe's `env:`, and `LD_LIBRARY_PATH` in native recipes. Every process the app starts inherits them, including the programs of the host it opens: the browser for a help link, the file manager, a text editor. Those then load the AppImage's plug-ins or Python instead of their own. In the sandbox, a host Python 3.13 started from the forky Pdfarranger AppImage (Python 3.14) stopped with `Fatal Python error: Failed to import encodings module`.

Since v1.0.52 (the idea comes from Anylinux-AppImages' `anylinux.so`, done here in plain `sh`):
* AppRun saves the host's value of every variable it may change as `PYDEB2AI_HOST_<NAME>` and lists the names in `PYDEB2AI_HOST_ENV_VARS`. When the app restarts itself through AppRun, the values saved the first time are kept.
* `usr/bin/xdg-open`, first on the app's `PATH`, runs the host's `xdg-open` with those values back (variables the host did not have are unset). A bundled `xdg-open` is kept as `usr/lib/pydeb2ai/xdg-open.bundled` and only used when the host has none.
* GTK/GLib apps launch `.desktop` applications through `gio-launch-desktop`; AppRun points GLib at `usr/lib/pydeb2ai/gio-launch-desktop` (`GIO_LAUNCH_DESKTOP`), which does the same for programs outside the AppDir.
* Programs the app starts directly (KDE's KIO on a Plasma desktop, a plain `fork`+`exec`) still inherit the AppImage's environment.
* Only AppImages with a generated AppRun get this; up to v1.1.5 minimal native recipes used the upstream AppRun binary and did not.

Turn it off with `restore_host_env: false` in the recipe, or with `PYDEB2AI_KEEP_ENV=1` when starting the AppImage.

### Smoke Test After Each Build (v1.0.55)
After packaging, the build starts the new app once and watches it for 10 seconds (an idea from [Anylinux-AppImages](https://github.com/pkgforge-dev/Anylinux-AppImages)' `--test`). It runs `<app>.AppDir/AppRun`, which holds the same files as the AppImage, so FUSE is not needed. The app gets:
* a private `Xvfb` display (nothing appears on the desktop) and no Wayland display;
* its own D-Bus session bus through `dbus-run-session`, so it cannot hand its start-up to a copy already running on the desktop;
* a throw-away `HOME` and XDG dirs, deleted afterwards, so it writes no settings into the user's home.

Then every process it started is stopped, including helpers that left its session. The log says:
* `Smoke test: the app was still running after 10 s`: it started. An app that quit by itself with exit code 0 is an INFO line (normal for a command-line tool). Since v1.1.8 it is a WARNING when the `.desktop` file does not say `Terminal=true` and the app printed a Python traceback (the line names the exception) or the window check saw no window: Lollypop and Secrets died of a Python exception with exit code 0 in under 2 s, and only an INFO line said so.
* `WARNING Smoke test: the app quit after 0.5 s with exit code 127` or `... was killed by signal 11`: it did not start. The app's whole output is in `<app>/smoke-test-<app>.log`, and its last 40 lines are in the debug log.
* `WARNING Smoke test: loader error in the app's output: ... error while loading shared libraries: ...` (also `symbol lookup error`, `undefined symbol`, `version 'X' not found`): a program or plug-in could not load, even if the main window stayed up.
* `Smoke test: the app printed: ...` (INFO): softer signs such as a module that did not load or a Python traceback.
* `WARNING Smoke test: libjack.so.0 is left to the host (exclude lists) but this machine lacks it, ...` (v1.0.62): the app printed "cannot open shared object file" for a library the AppImage leaves to the host, and the building machine does not have it. Whatever needed it did not load here, and it will not load on any other host without it either: MLT's FFmpeg module needs `libjack.so.0`, so Shotcut and Kdenlive open no media files on such a host. Install the host package (`libjack-jackd2-0` or `pipewire-jack` for JACK) and build again to check the rest.
* `WARNING Smoke test: loaded from the host but neither bundled nor left to the host by the exclude lists`: the app's processes loaded these libraries from the building machine, usually through `dlopen()`, which the build's `DT_NEEDED` reports cannot see. They work here and fail, or the feature is missing, on hosts without them. Add the package to `packages:`, or to `exclude:` if the host should provide it. The list leaves out what is the host's job anyway: graphics drivers and everything they load (Mesa's `libLLVM`), glibc's NSS modules, glibc itself without `bundle_libc`, the libraries of `data/excludelist` and of the packages `data/excludedeblist` or `exclude:` leave out, what those need in turn, and (since v1.0.58) what the host's plugins and modules on the INFO line below need: the desktop's GTK input-method modules bring `libFcitx5GClient` or `libibus` with them. Under `bundle_libc`, the host's `libc.so.6` or `ld-linux` in an app process is always listed, because then a program started with the host's loader.
* `Smoke test: host plugins/modules loaded into the app` (INFO): modules the bundled code found in the host's module dirs, such as the host's GIO modules (`gvfs`).

The libraries come from `/proc/<pid>/maps` of every running app process, sampled twice a second. Anylinux uses `LD_DEBUG=libs`; the maps give the same answer without slowing the app or mixing the loader's output into the app's. The test is skipped, with an INFO line, when `Xvfb` is missing (`sudo apt install xvfb`), for `--arch` builds for another architecture, with `--no-smoke-test`, `--smoke-test-seconds 0` or `smoke_test: false`. Some apps refuse to run as root (VLC, HexChat); a build as root says so next to a failed start. The timing summary shows the test as its own phase (`smoke test 13.3s`).

### Programs That Need Root (v1.1.3)
GParted and GSmartControl start from a launcher script that runs `pkexec /usr/sbin/gparted` or `pkexec /usr/sbin/gsmartcontrol`: the host's paths, so the bundled program never ran (and nothing at all ran where the app is not installed). With `root_launcher: <program>` the build writes `usr/bin/pydeb2ai-run-as-root` and points every `Exec=` of the AppImage's `.desktop` file at it (arguments and field codes kept). The launcher:
* runs the program directly when it is already root (`sudo -E ./GParted.AppImage` keeps working);
* otherwise runs `pkexec env DISPLAY=... XAUTHORITY=... LANG=... "$APPIMAGE" --appimage-extract-and-run ARGS`: root cannot enter the user's FUSE mount of the AppImage, so the AppImage file itself is started again as root, unpacked to a temporary directory; run from an unpacked AppDir it starts the AppDir's `AppRun`;
* without `pkexec` on the host, runs the program as the user with a message to start the AppImage as root.

`--draft` writes `root_launcher:` when the `.desktop` file's program is a shell script in the app's packages that calls `pkexec` (or `su-to-root`, `gksu`, `kdesu`, `beesu`) and names a bundled ELF program by its `/usr` path. The smoke test sets `PYDEB2AI_ROOT_LAUNCHER_AS_USER=1`, so the app starts as the building user instead of asking for a password (GParted then shows its window and its "root privileges are required" message). GParted's own script also masks systemd mount units and udev rules while it runs; the bundled `gpartedbin` started this way does not.

### Automatic `binpatch_files` (v1.1.3)
`binpatch_files:` relocates the app's own files; a library from another package can still read its data by the host path. Stellarium 24.3's `libindiclient` reads `/usr/share/indi/drivers.xml`, which the bundle has (`libindi-data`), and on a host without that package the app hung on its splash screen. When AppRun already works in `usr/`, the build now relocates such files too: every bundled file the report would list under "named only by their /usr path ... and this host lacks them", provided each other `/usr` path in the file is bundled or missing on the host as well. A file that also names something only the host has (`/usr/share/zoneinfo`, `/usr/share/X11/xkb`) is left alone, because `binpatch` changes every `/usr` in it: a whole-tree `binpatch: true` broke Stellarium's time zones that way. Driver dirs (`vdpau`, `dri`, `va`, `vulkan`, `gbm`) always stay the host's. The INFO line `binpatch_files (automatic): ...` names the files and dirs; `auto_binpatch_files: false` turns it off. Since this depends on what the building host has, a build on a host that has the dir keeps the file as it is.

### Window and Icon Matching (v1.0.63)
While the app runs, the smoke test asks the test display twice a second which top-level windows are visible, with their size, title, `WM_CLASS` and whether they set their own icon (`_NET_WM_ICON`). It uses a small X11 client written with the standard library (`src/pydeb2ai/x11.py`), so `x11-utils` or `python3-xlib` are not needed. The log says:
* `Smoke test: window(s) shown after 1.0 s: "Font Manager" 950x700 WM_CLASS=font-manager/font-manager` (INFO): what appeared, biggest window first.
* `WARNING Smoke test: the app kept running for 10 s but showed no window`: the app hangs before its window (a dialog it waits for would show), or needs longer to start (`--smoke-test-seconds 30`). Tray-only apps show this too. Since v1.1.6 a program whose `.desktop` file says `Terminal=true` (Neovim) gets an INFO line instead: it runs in the terminal its launcher opens, so it has no window of its own.
* `Smoke test: the window matches <id>.desktop (StartupWMClass=...)` (INFO): docks will show the launcher's icon for the window and group it with the launcher.
* `Smoke test: the window matches <id>.desktop only by file name` (INFO): fine on a normal install, but integrators (AppImageLauncher, appimaged) install the `.desktop` file under a new name, and then the window gets a generic icon. The line gives the `startup_wm_class:` value to add.
* `WARNING Smoke test: no window matches <id>.desktop (...)`: the window's class matches neither `StartupWMClass=` nor the file name (Qt apps on X11 often use the binary name: qpwgraph's window is `qpwgraph`, its file `org.rncbc.qpwgraph.desktop`). Add the `startup_wm_class: <Class>` line the warning gives; the class of the biggest window is suggested, so a splash screen does not count.
* `WARNING Smoke test: the app may be showing an error dialog instead of its window: ...` (v1.1.10): a window's title reads like an error ("error", "failed", "could not", "missing", ...). Before v1.1.10 an error dialog counted as the main window (PrusaSlicer's "Switching language failed"). Look at the screenshot. When the biggest window the app showed is lower than 150 pixels, the size of a message box, an INFO line says so: that is an error box (KTouch's "has encountered a runtime error") or a first-start question (LMMS asks for its working directory).
* `WARNING Smoke test: QML error in the app's output ...` (v1.1.10): a line such as `qrc:/.../main.qml:38:5: QtObject is not a type` or `module "org.kde.kirigami" is not installed`, usually a QML module that is not bundled or not found.
* `Smoke test: screenshot of the test display: <app>/smoke-test-screenshot.png` (INFO): the screen at the end of the test, for a quick look at what the app showed (an error dialog, an empty window).

Matching ignores case, as KDE's task manager does. Wayland compositors match the window's app id against the `.desktop` file name and also read `StartupWMClass=`; the test display is X11 only, so a Wayland-only problem is not seen. The display check is skipped, with an INFO line, if the display cannot be asked (the smoke test still runs).

Since v1.1.7 the build first repairs two kinds of `Icon=` that stopped it: an absolute path (`Icon=/usr/share/pixmaps/xastir/icon.png`) becomes `Icon=<app>`, with the file copied from the AppDir to the AppDir root (and into `usr/share/icons/hicolor` when its size is known); a `.desktop` file with no `Icon=` gets `Icon=<app>`. When the AppDir has no such icon the usual placeholder is written. Only the root `.desktop` file changes. Before, appimagetool failed ("(null){.png,.svg,.xpm} defined in desktop file but not found") or the build stopped writing the placeholder to the absolute path. The build itself checks the `.desktop` file's `Icon=` after `.DirIcon` is chosen: a missing `Icon=` or an absolute path (it does not exist once the AppImage is integrated) is a WARNING; no copy in `usr/share/icons/hicolor` (integrators then fall back to `.DirIcon`) and only bitmaps smaller than 128 px with no SVG (blurry on large docks) are INFO lines starting `Desktop icon:`.

### Bundle Manifest and `--outdated` (v1.0.64)
Every build writes `usr/share/pydeb2ai/manifest.json` into the AppDir, so each AppImage records how it was made: the pydeb2ai version, the build time and host, the recipe's path and full text, the architecture, the APT source lines (PPAs expanded), and every bundled package with its version, source package, the SHA256 of its `.deb` and its download URL (`"local"` for a recipe's own `.deb`). `.deb`s that came from no APT index (GitHub releases, `ingredients.debs` without `dist:`) are listed by file name. The file is plain JSON, about 100 bytes per package. Since v1.0.65 credentials in URLs (`https://user:token@host/...` in `sources:` or the recipe text) are written as `https://***@host/...`, because the AppImage is meant to be passed around.

```sh
pydeb2ai --outdated out/                       # every *.AppImage in out/
pydeb2ai --outdated ~/Apps/Kate-*.AppImage kdenlive/kdenlive.AppDir
```
For each AppImage, `--outdated` takes the manifest out with the AppImage runtime's own `--appimage-extract usr/share/pydeb2ai/manifest.json` (into a temporary directory; no FUSE needed), downloads the current indexes of the recorded source lines once for all AppImages that share them, and logs:
* `WARNING <app> (<file>): 3 of 640 bundled packages have newer versions; rebuild with `pydeb2ai <recipe>`: libfoo1 2.0-1 -> 2.0-2, ...` — rebuild it (the same recipe gives the new versions);
* `<app> (<file>): up to date (640 packages checked, built ...)`;
* INFO lines for packages the recipe pins with `name=version` although newer ones exist, packages no longer in the sources (renamed by a transition, or removed), and what could not be checked (local `.deb`s, GitHub releases).

It builds and changes nothing. AppImages built before v1.0.64 have no manifest and are reported as such. The exit code is 1 only when nothing could be checked.

### Shared `.deb` Cache (v1.0.64)
Each app's build keeps its `.deb`s in `./<app>/`, so before v1.0.64 the same Qt, KDE Frameworks or GTK packages were downloaded again for every app. Now every `.deb` whose SHA256 matched the APT index is also put into `~/.cache/pydeb2ai/debs` (a hard link when both are on the same file system, so it takes no extra space; a copy otherwise), and a build takes a `.deb` it lacks from there instead of downloading it, after checking its SHA256 against the index again. A copy that does not match is deleted and downloaded. The log says `Shared .deb cache: 96 .deb(s) taken from ... instead of downloaded` (gThumb after Font Manager in a trixie test: 34 downloads instead of 130). `.deb`s no build used for 90 days are deleted from the shared directory at the end of the APT phase. `--deb-cache DIR` (or `PYDEB2AI_DEB_CACHE`) moves it, `--no-deb-cache` turns it off. Local `.deb`s are never put there. The directory is `$XDG_CACHE_HOME/pydeb2ai/debs` when `XDG_CACHE_HOME` is set. When and how to empty it by hand is in the next section.

### Where pydeb2ai Keeps Files, and When to Clean Up
A build writes in the directory you start it from and in your cache directory:

| Path | What it holds | Size | Safe to delete? |
| :--- | :--- | :--- | :--- |
| `./out/` (or the `-o` target) | The finished AppImages (and `.zsync` files) | One AppImage per build | Only the AppImages you no longer want |
| `./<app>/*.deb` | The app's `.deb`s (and copies of its local ones), kept for its next build. A package update adds the new version's file; the old one stays and is never used again | Grows with every update | Yes, when no build runs: the next build takes them from the shared cache or downloads them |
| `./<app>/<app>.AppDir/` | The unpacked bundle of the last build, wiped at the start of the next one | The uncompressed bundle, several times the AppImage's size | Yes. `--lint` uses it to compare `env:` values (see [Recipe Lint](#recipe-lint---lint-v1065)) |
| `./<app>/smoke-test-<app>.log`, `smoke-test-screenshot.png` | The last smoke test's app output and screenshot | Small | Yes |
| `./pydeb2ai-<recipe>-<timestamp>.log` | One debug log per build | A few MB | Yes, once you no longer need it |
| `~/.cache/pydeb2ai/debs/` | The [shared `.deb` cache](#shared-deb-cache-v1064) | Hundreds of MB to several GB | Yes, when no build runs |
| `~/.cache/pydeb2ai/` (other files) | The pinned `appimagetool`, runtime and `uruntime` (and, from builds up to v1.1.5, the upstream `AppRun`) | A few MB | Yes; they are downloaded and checked again on the next build |

**The shared `.deb` cache normally needs no care.** At the end of its APT phase every build deletes the cached `.deb`s that were neither downloaded nor taken from the cache in the last 90 days (the app directories' copies are never touched), and every cached `.deb` is checked against the current index's SHA256 before it is used, so a damaged or outdated file is never bundled. Purging it by hand is only worth it:
* when you need disk space;
* after you stop building for a release (for example the cross-release recipes once the host itself is upgraded), if you do not want to wait the 90 days;
* when you want the next builds to download everything again from the mirrors.

```sh
./pydeb2ai --clean-deb-cache              # shows its size, asks, then deletes its .debs (v1.1.15)
./pydeb2ai --clean-deb-cache --yes        # the same without asking (scripts)
./pydeb2ai --clean-deb-cache --deb-cache DIR   # a cache moved with --deb-cache
```
It prints how many files the cache holds, their size and how much deleting them frees at once (see the hard links below), and deletes only the `.deb` files (and left-over `.part` downloads) in that directory, never other files or the app directories' copies. No build may be running. By hand, `du -sh ~/.cache/pydeb2ai/debs` shows the size and `rm -f ~/.cache/pydeb2ai/debs/*.deb` empties it.

**Clearing only the shared cache often frees little.** On one file system a cached `.deb` and the copy in `./<app>/` are hard links to the same file, so its space is only freed when both are gone. `find ~/.cache/pydeb2ai/debs -links 1` lists the cached `.deb`s that no app directory holds any more (the ones deleting the cache would free at once). To free the most space, also delete the `.deb`s in the app directories, which keep superseded versions forever:
```sh
rm -f ./*/*.deb                           # every app's .debs, in the directory you build in
rm -rf ./<app>/<app>.AppDir               # an app's unpacked bundle
```
`./<app>/` also holds copies of a recipe's local `.deb`s (`ingredients.debs`, such as Zoom's or Pdfbooklet's), GitHub release assets and whatever an `ingredients.script:` downloaded. Deleting those copies is fine as long as the original files the recipe names still exist: they are copied again on the next build. Do not delete the originals, which cannot be downloaded again. After a clean-up the next builds download again, which is slower but gives the same AppImages.

### Signed APT Indexes (v1.0.65)
Each `.deb` has been checked against the `SHA256:` of its `Packages` index since v1.0.47, but the index itself was trusted as downloaded, and most mirrors are plain http. Since v1.0.65 the build closes the chain the way APT does: for every source line it downloads the suite's `InRelease`, checks its signature with the host's own tool and keys, and checks each `Packages` file against the SHA256 list inside the signed text before reading it.
* The tool is `sqv` (what APT itself uses since Debian 13) or else `gpgv`; one of them is installed wherever APT is.
* The keys are the line's `[signed-by=...]` keyring when it has one, else the keys APT trusts on the host: `/etc/apt/trusted.gpg(.d)`, `/etc/apt/keyrings` and `/usr/share/keyrings` (never the `*removed*` keyrings). `.asc` keys work too.
* `INFO Signed indexes: InRelease signature OK for 4 of 4 source line(s)`: verified.
* `INFO Signed indexes: not verified, <reason>: <line>`: the build goes on as before for that line. Reasons: no key on this host (Ubuntu's archive on Debian needs `sudo apt install ubuntu-keyring`; a PPA needs its key in `/etc/apt/keyrings` and `[signed-by=...]` on a `sources:` line), no `InRelease` file, an expired `Valid-Until` (an out-of-date mirror), or neither `sqv` nor `gpgv` installed.
* A **bad signature**, or a `Packages` file whose SHA256 differs from the signed list, stops the build with an ERROR: the files were changed after the archive signed them (a broken mirror or proxy, or tampering).
* Since v1.1.8 a `Packages` file whose SHA256 differs is first fetched once more from the archive's `by-hash/SHA256/<hash>` copy, the way APT reads indexes, with an INFO line when that copy matches. While a mirror syncs, its `InRelease` can already be new and the `Packages` file still old: on 2026-12-25 deb.debian.org served such a pair for trixie-backports, and every trixie build stopped until the mirror caught up.

`--draft` and `--outdated` read their indexes the same way. `--no-verify-release` or `PYDEB2AI_NO_VERIFY_RELEASE=1` skips the check.

### Recipe Lint (`--lint`, v1.0.65)
```sh
pydeb2ai --lint verified_yml/*/      # every recipe of every set
pydeb2ai --lint Kate-resolute.yml
```
Every release has made some recipe lines unnecessary. `--lint` reads the recipes and the exclude lists, builds nothing and changes nothing, and reports with the recipe line number:
* ERROR: the recipe does not load, or cannot build (`dist:` with no `sources:`/`ppas:`, `packages:` without `dist:`).
* WARNING: lines that do nothing or work against the build: `include_debs:` entries that `data/excludedeblist` does not list (bundled anyway), `include_libs:` entries `data/excludelist` does not list, glibc in either under `bundle_libc`, `wrap_bins:`/`loader_in_bin:` without `bundle_libc`, `binpatch: true` with `bundle_libc`, `union: true`, and `env:` values equal to what the build sets by itself.
* INFO: lines probably no longer needed or with a simpler form: `include_debs:` entries the host check bundles by itself when the building host's copy is too old, graphics driver packages in `include_debs:`, `script:` lines that `prune_docs:`, `binpatch_files:` or `startup_wm_class:` do, `name=version` pins, `smoke_test: false`, and `env:` values that override the build's own.

`env:` is compared with the exact automatic values (Qt6 plugin and QML dirs, GEGL/babl, Tcl/Tk, MLT, GTK 4.20, GStreamer under `bundle_libc`, ...) only when the recipe was built before in the current directory: the values depend on what the AppDir holds, so lint reads `./<app>/<app>.AppDir`. Without it one INFO line lists the recipes whose `env:` was not compared. The exit code is 1 when any recipe has an error.

### Pinned Tool Downloads (v1.0.52)
`appimagetool` (1.9.1) and the `uruntime` builder and runtime header (v0.8.5) (and, up to v1.1.5, the upstream `AppRun` binary) are downloaded from fixed releases and checked against a SHA256 written in `src/pydeb2ai/tools.py`, on download and every time the cached copy in `~/.cache/pydeb2ai` is used. A damaged cached copy is downloaded again; a download with the wrong SHA256 stops the build. Before, they came from the moving "continuous"/"latest" releases and the first cached copy was used forever without a check. An `appimagetool` (or `uruntime-appimage-dwarfs-<arch>`) on `PATH` or in the working directory is still used as is, unchecked: that is how to use a newer release. Since v1.0.63 the AppImage runtime that `appimagetool` writes at the head of each SquashFS AppImage is pinned too (`runtime-<arch>` of type2-runtime's dated release `20251108`) and passed with `--runtime-file`; before, `appimagetool` downloaded it from the moving "continuous" release on every build, unchecked. `PYDEB2AI_RUNTIME_FILE=/path/to/runtime` uses another runtime file instead (unchecked, your choice).

## 7. Automatic Shims & AppDir Polish

`pydeb2ai` automatically handles several notoriously tricky Debian packaging details so recipes stay concise:

* **Private Library Directory Detection (`apprun.py`):** Scans immediate subdirectories of `usr/lib*` and `lib*` multiarch bases for package-private shared libraries (`lib*.so*`, such as `usr/lib/x86_64-linux-gnu/font-manager`), ignoring standard multiarch dirs and plugin directories (`gstreamer-1.0`, `gio`, `gdk-pixbuf-2.0`, `qt6`, `sane`, `python3.*`, etc.), and appends them to `LIB_PATH` / `LD_LIBRARY_PATH`. Since v1.0.26 the same directories are also added to every `bundle_libc` helper shim (`python3`, `QtWebEngineProcess`, glycin `bwrap`, `wrap_bins:`), which all share one search path (`BUNDLED_LIB_DIRS`) and exit with a clear error (code 127) if the bundled `ld-linux` is missing.
* **Declarative Helper-Binary Wrapping (`wrap_bins:` under `bundle_libc: true`):** Moves each listed ELF binary to `<name>.bin` and creates an executable POSIX `/bin/sh` wrapper invoking the bundled `ld-linux` with `--library-path` (including detected private library dirs) and `--argv0 "$0"`. Already-wrapped or custom shell wrappers created in `script:` are safely skipped.
* **Automatic helper wrapping (v1.0.35, `auto_wrap_bins:`):** AppRun starts the app through the bundled loader, but every program the app then runs by name comes from `PATH` (`$HERE/usr/bin` first) and the kernel starts it with the host's loader and glibc. Kdenlive runs `melt`, `kdenlive_render`, `ffprobe`, `mediainfo` and `update-mime-database` like this; each failed or needed `wrap_bins:`. Now every dynamically linked program (one with an ELF `PT_INTERP`) in the bin dirs is wrapped, except the `.desktop` `Exec=` program, symlinks (their targets are wrapped), scripts and static executables. The log shows one `Auto-wrapped N helper program(s)` line; `auto_wrap_bins: false` turns it off.
* **Named helpers outside the bin dirs (v1.0.47, `auto_wrap_bins:`):** a program under `usr/lib` or `usr/libexec` whose name appears in another bundled file is usually started by its full path, bypassing AppRun and `PATH`. These are now wrapped too and logged as `Auto-wrapped N helper program(s) named by bundled binaries`. Kdenlive v1.0.45 still warned about six (`kioworker`, `kioexec`, `gio-launch-desktop`, `dconf-service`, libv4l's `ov511-decomp`/`ov518-decomp`); started without the wrapper, `kioworker` failed with "libKF6KIOCore.so.6: cannot open shared object file". Programs found only by scanning a directory, such as GIMP's plug-ins, are named nowhere and still need `wrap_bins:`. `gdk-pixbuf-query-loaders` (run at build time) and `gst-ptp-helper` are left alone.
* **KDE helpers (v1.0.60):** KDE Frameworks look for their helper programs in the compiled-in `/usr/lib/<triplet>/libexec/kf6`, the host's. Checked one by one in a trixie container without KDE (resolute Kate, trixie and forky Okular): KIO finds `kioworker` next to the bundled `libKF6KIOCore` first, so remote files (`kate http://...`) open with the bundled worker; Okular's Share menu runs its Purpose plugins inside the app; KCrash's `drkonqi` crash dialog and `kconf_update` are optional. Only `kioexec` (opening a remote file in an app that takes local files only) was the host's: KIO looks for it in the app's own directory first, so when `kioexec` is bundled the build links it into `usr/bin` and next to the bundled loader (the directories that get a Qt6 `qt.conf`), logged as `KIO: linked ...`. `kioexec` and `kioworker` are wrapped as named helpers under `bundle_libc`.
* **Bundled MLT, frei0r and LADSPA (v1.0.35):** When the AppDir has `usr/lib/<triplet>/mlt-7`, AppRun sets `MLT_REPOSITORY`, `MLT_DATA`, `MLT_PROFILES_PATH` and `MLT_PRESETS_PATH`; with bundled frei0r or LADSPA plugins (`usr/lib/frei0r-1`, `usr/lib/ladspa`), `FREI0R_PATH` and `LADSPA_PATH`; since v1.1.5, with bundled LV2 plugins (`usr/lib/lv2/*.lv2`), `LV2_PATH`. All modes; a recipe's `env:` value wins. The automatic relocation of v1.1.3 (`auto_binpatch_files`) leaves files in `lv2` dirs and lilv's plugin path alone: relocated to a relative path, lilv aborted EasyEffects ("attempt to map invalid URI").
* **Qt6 `qt.conf` (v1.0.59, idea from sharun's `lib4bin`):** Qt reads `qt.conf` from its executable's directory, and without one uses the install paths compiled into libQt6Core, all in the host's `/usr`. Under `bundle_libc` Qt's executable is the bundled `ld-linux` (`/proc/self/exe` follows the `lib64` symlink to `usr/lib/<triplet>/`), so when `libQt6Core.so.6` is bundled the build writes the same paths into `qt.conf` in `usr/bin` (native AppDirs, `loader_in_bin`) and next to every bundled loader, and since v1.0.61 next to every program that links Qt6: a native AppDir starts those directly (`usr/lib/qt6/libexec/QtWebEngineProcess`, Sigil's `usr/lib/<triplet>/sigil/sigil`), and the native trixie GhostWriter's WebEngine process found no resources without it. Each key points into the AppDir when the bundle has that directory and otherwise keeps the host path: `LibraryExecutables` and `Data` find a bundled `QtWebEngineProcess` and its resources, `Translations` points into the bundle only when it has Qt's own `qtbase_*.qm` catalogues. `Plugins` and `QmlImports` keep the host's directories as a fallback (input-method plugins such as fcitx5's); the bundled ones come first through `QT_PLUGIN_PATH` and `QML_IMPORT_PATH`, which AppRun now sets whenever `usr/lib/<triplet>/qt6/plugins` or `qt6/qml` is bundled, plus `QTWEBENGINE_LOCALES_PATH` for bundled QtWebEngine locales. Qt 6 prefers a plugin built for its exact version whatever the search order, and skips platform plugins built for another minor version. A recipe's `env:` values win, so recipes that set these by hand build as before; checked in trixie Docker with resolute Kate, forky GhostWriter (WebEngine preview) and native Qpwgraph without their Qt `env:` lines.
* **Plugin and data directories (v1.0.59, from sharun's table of variables):** libraries that find their modules through a variable, and otherwise through a compiled-in `/usr` path (the host's), get it whenever the AppDir has the directory: `GEGL_PATH` (`usr/lib/<triplet>/gegl-0.*`), `BABL_PATH` (`babl-0.*`), `TCL_LIBRARY`/`TK_LIBRARY` (`usr/share/tcltk/tcl*`, `tk*`), `LIBDECOR_PLUGIN_DIR`, `IMLIB2_LOADER_PATH`/`IMLIB2_FILTER_PATH`, `FOLKS_BACKEND_PATH`, `MAGIC` (the bundled `magic.mgc`, only with a bundled libmagic), and since v1.0.61 `pandoc_datadir` (`usr/share/pandoc`: Debian's pandoc reads its templates and data files from the compiled-in `/usr/share/pandoc`, so without it GhostWriter's Pandoc preview failed with "Could not find data file" on hosts without `pandoc-data`). All modes; a recipe's `env:` value wins. The GIMP recipe no longer sets `GEGL_PATH`/`BABL_PATH`.
* **`glycin` `bwrap` Shim (`bundle_libc: true`):** When `usr/libexec/glycin-loaders/` is present (modern GTK 3/4 / `gdk-pixbuf`), installs a `/bin/sh` shim at `usr/bin/bwrap` that launches the bundled glycin loader directly through the bundled `ld-linux`.
* **Bundled GStreamer (`bundle_libc: true`):** When `usr/lib/<triplet>/gstreamer-1.0/` holds plugins, AppRun sets `GST_PLUGIN_SYSTEM_PATH_1_0` (bundled plugins only), `GST_PLUGIN_SCANNER_1_0` (bundled scanner) and `GST_REGISTRY_1_0` (`/tmp/<app>-gst-registry.bin`, so the host's `~/.cache/gstreamer-1.0` registry is never touched). `gst-plugin-scanner` is wrapped like a `wrap_bins:` entry, because GStreamer starts it as a separate program that would otherwise load the host's older libgstreamer (`undefined symbol: gst_state_get_name` with Ubuntu 26.04's GStreamer 1.28 on trixie's 1.26). Any `GST_*` value set in the recipe's `env:` wins.
* **`python3` `--argv0` Shim (`bundle_libc: true`):** Renames the bundled `usr/bin/python3.<minor>` to `usr/bin/python3.bin` and wraps `usr/bin/python3` with `$LOADER --library-path "$LIB_PATH" --argv0 "$HERE/usr/bin/python3"` so `sys.executable` and `multiprocessing.spawn` work inside the AppImage.
* **`QtWebEngineProcess` Shim (`bundle_libc: true`):** Scans `usr/lib/**/QtWebEngineProcess` (Qt5 and Qt6), moves it to `QtWebEngineProcess.bin`, and wraps it with a bundled `ld-linux` `/bin/sh` shim so child WebEngine render processes don't crash on the host's older glibc.
* **Relocatable `gdk-pixbuf` Cache:** Runs `gdk-pixbuf-query-loaders` (via bundled `ld-linux` when `bundle_libc: true`) to produce a relative `loaders.cache`, which `AppRun` rewrites into `${XDG_RUNTIME_DIR:-/tmp}/appimage-pixbuf-loaders-<PID>.cache` at launch. Copies whose PID is no longer running are removed on the next launch, so they no longer pile up.

---

## 8. Customizing Output Paths & Filenames

By default, built AppImages are moved into `./out/<AppName>-<Version>-<Arch>.AppImage`.

You can override this in two ways:
1. **CLI flag:** `./pydeb2ai -o <PATH> MyRecipe.yml` (or `--output <PATH>`)
2. **Recipe key:** Top-level `output: <PATH>` in the YAML file

**Precedence:** CLI `-o` / `--output` > recipe `output:` > default `./out/`.

### Path Behavior
* **Explicit file path** (e.g., `-o ./mypath/MyApp.AppImage` or `output: ~/Apps/FontManager.AppImage`):
  * Parent directories are created automatically.
  * The AppImage is saved to that exact path and filename.
  * If a `.zsync` file was generated, it is renamed alongside it (`MyApp.AppImage.zsync`).
* **Directory path** (trailing slash like `-o ./mypath/`, or an existing directory):
  * Keeps `appimagetool`'s default versioned filename and saves it inside that directory.

---

## 9. Library & Package Exclusion / Override Rules

`pydeb2ai` ships with two curated filter lists under `data/` that operate at **two different stages** of the build pipeline (a third file there, `data/extras`, only feeds `--draft`: see [Known Extras for Drafts](#known-extras-for-drafts-v1124)):

| File | Build Stage | What It Filters | Recipe Override |
| :--- | :--- | :--- | :--- |
| **`data/excludedeblist`** | **Before download** (APT resolution) | Entire Debian **packages** (`.deb` names such as `libc6`, `libstdc++6`, `libfontconfig1`) | `include_debs:` (and `exclude:` to skip extra packages) |
| **`data/excludelist`** | **After extraction** (AppDir pruning) | Individual **shared libraries** (`.so` filenames such as `libX11.so.6`, `libz.so.1`, `libEGL.so.1`) | `include_libs:` |

### Known Extras for Drafts (v1.1.24)

`data/extras` is a third list in the same format, read only by `--draft`. Its `[sections]` are named after the package the draft is for (the `app:` name), and each entry adds one line to the draft:

| Entry | Adds |
| :--- | :--- |
| `name` | `name` under `packages:` (skipped when the suite has no such package) |
| `+name` | `name` under `include_debs:`, for a package `data/excludedeblist` leaves to the host, and under `packages:` if no dependency pulls it in |
| `!name` | `name` under `exclude:` |
| `KEY=value` | `KEY: "value"` under `env:` (`$HERE` is the AppDir, `{triplet}` the multiarch dir); a value the draft already sets is kept |

The entries come from the finished recipes: for 24 of the 99 verified recipes a plain v1.1.23 draft already worked, and the recipe only added optional features or size trims. With the list the draft is the recipe. The draft's `# Note` line names every entry it added; delete the ones you don't want. Script lines (MuPDF's `mutool` launcher, PDF Arranger's size trims) are not in the list: copy those recipes instead.

### Why Both Lists Exist

* **`excludedeblist` keeps builds fast and dependency trees lean.** Skipping a base `.deb` during APT resolution prevents downloading it *and* stops its entire transitive dependency chain from being pulled into the AppDir.
* **`excludelist` acts as the final safety net.** Even with `excludedeblist`, a host-sensitive `.so` can still land in the AppDir — for example, inside a multi-library `.deb` the app genuinely needs, inside a third-party/proprietary `.deb` (such as `zoom_amd64.deb`), or via a package whose Debian name changed across releases (e.g. `t64` transitions) while its `.so` SONAME stayed the same. `excludelist` strips those by filename right before `appimagetool` runs.

### Editing the Lists

Both files are plain text: one name per line, `#` starts a comment (on its own line or after an entry), and a `[name]` line starts a section (v1.0.57). Every entry sits in a section; most sections only group entries, but a few carry a rule the code reads from the file, so a category is edited in one place:

| File | Section | Rule |
| :--- | :--- | :--- |
| `data/excludedeblist` | `[glibc]` | Bundled under `bundle_libc: true`; never bundled by the host check. |
| `data/excludedeblist` | `[graphics]` | Always the host's: the host check never bundles them, it only warns. |
| `data/excludelist` | `[glibc]` | Kept under `bundle_libc: true` (all of glibc); skipped by the host check. |
| `data/excludelist` | `[graphics]`, `[audio]` | Always the host's (drivers, glvnd, JACK, PipeWire): the host check never keeps them. |

Adding a name to one of these sections is all it takes to apply the rule to it. A list without sections still works: entries before the first `[name]` line are read as before, and the rules fall back to built-in defaults. The comments were trimmed in v1.0.57 to what explains an entry today; pkg2appimage's history (old distribution bug reports, commented-out entries) is gone. `data/excludedeblist` matches package names exactly, so a line naming a package by an old name (`libasound2` instead of `libasound2t64` after the t64 transition) blocks nothing: check new names against the current suites. v1.0.53 reviewed both lists against trixie, forky and resolute:

* **Removed** names no current suite has (`gksu`, `kde-runtime`, `libpango1.0-0`, the old Mesa names, `mime-support`), `libcidn.so.1` (gone from glibc) and the second `libgpg-error.so.0` line.
* **Renamed** `libgcc1` -> `libgcc-s1`, `libasound2` -> `libasound2t64`, `mime-support` -> `media-types` (their libraries were already pruned; now the packages are not downloaded either).
* **Added** what `--draft` used to write into every recipe's `exclude:`: the GPU driver stack (`mesa-libgallium`, `libegl-mesa0`, `libglx-mesa0`, the glvnd libraries `libegl1`, `libglx0`, `libgles2`, `libopengl0`, `libglvnd0`, `mesa-vulkan-drivers`), the GnuPG tools, `procps`, plus `libpam-systemd` and `libc-bin`; and the libraries `libGLESv2.so.2`, `libGLESv1_CM.so.1` (glvnd dispatchers, host-only like `libGLX.so.0`) and `libc_malloc_debug.so.0`. `--draft` no longer repeats excludes the list already makes; the old recipe lines stay harmless.
* **Added in v1.1.11:** a `[session]` section with `gnome-shell`, `gnome-shell-common`, `gnome-session-bin` and `gnome-session-common`. An app that manages the desktop session talks to the host's running shell over D-Bus; GNOME's Extension Manager depends on gnome-shell, and bundling it added gnome-control-center and about 130 MB (274 MB AppImage, 143 MB now) that never ran.
* **Bundled on purpose** (not listed): GTK 3/2, ATK, gdk-pixbuf, CUPS. pkg2appimage listed them under pre-t64 names that stopped matching, and every verified GTK recipe bundles them.

### Pairing `include_debs:` and `include_libs:`

Both `include_debs` and `include_libs` can be placed either under `ingredients:` or at the top level of the recipe.

> **Important:** If you force-include a package with `include_debs:` whose `.so` filename is also listed in `data/excludelist`, you must also list that `.so` filename in `include_libs:`. Otherwise `pydeb2ai` will download and extract the package in Stage 1, and then delete its shared library in Stage 2 (since v1.0.48 only when the host's copy serves every bundled use, see [Host Check](#host-check-v1048)).

Since v1.0.48 the [host check](#host-check-v1048) adds both kinds of override by itself where the building host needs them, so a recipe only needs these lists for libraries the check cannot see a need for, or to build for an older host than the one it runs on.

---

## 10. Real-World Recipe Patterns

All patterns below have been built and verified end-to-end on Debian 13 (Trixie):

Since v1.0.49 the verified cross-release recipes list no `include_debs:`/`include_libs:` for libstdc++, Pango, Fontconfig, HarfBuzz, Wayland or libgpg-error: the build's [host check](#host-check-v1048) keeps the ones the building host has too old. The lists left are functional: `glib-networking` (TLS), GStreamer plugins, the bundled Python.

### A. Debian Forky GTK 4 App (`Font-Manager.yml`)
```yaml
app: font-manager
bundle_libc: true

ingredients:
  dist: forky
  packages:
    - font-manager
    - libgtk-4-common
    - glib-networking
  include_debs:
    - glib-networking
  exclude:
    - mesa-libgallium
    - libegl-mesa0
  sources:
    - deb https://deb.debian.org/debian forky main contrib non-free non-free-firmware

script:
  - cp usr/share/applications/com.github.FontManager.FontManager.desktop .
  - cp usr/share/icons/hicolor/scalable/apps/com.github.FontManager.FontManager.svg .
```

### B. Debian Forky Qt6 + QtWebEngine App (`GhostWriter.yml`)
No `script:` block required. `pydeb2ai` wraps `QtWebEngineProcess`, and since v1.0.59 its Qt6 `qt.conf` and AppRun defaults find the plugins, the WebEngine process, its resources and locales, so it needs no `env:` (since v1.0.61; the recipes also leave out the Perl `libtext-multimarkdown-perl`, which fails on GhostWriter's `--smart`):
```yaml
app: ghostwriter
bundle_libc: true

ingredients:
  dist: forky
  packages:
    - ghostwriter
    - qt6-svg-plugins
    - elementary-xfce-icon-theme
    - pandoc
    - cmark
    - libre2-11
  exclude:
    - mesa-libgallium
    - libegl-mesa0
    - libglx-mesa0
  sources:
    - deb https://deb.debian.org/debian forky main contrib non-free non-free-firmware
```

### C. Native Debian Trixie App with Local `.deb` (`Pdfbooklet.yml`)
```yaml
app: pdfbooklet
prune_docs: true

env:
  PYTHONWARNINGS: ignore::SyntaxWarning

ingredients:
  dist: trixie
  sources:
    - deb https://deb.debian.org/debian trixie main contrib non-free non-free-firmware
    - deb https://security.debian.org/debian-security trixie-security main contrib non-free non-free-firmware
  debs:
    - ./pdfbooklet_3.1.7_all.deb
  exclude:
    - gnupg
    - procps

script:
  - sed -i '1s|^#!.*python3|#!/usr/bin/env python3|' usr/bin/pdfbooklet
```

### D. Ubuntu 26.04 GTK4 App from a PPA, with Video (`Gthumb-resolute.yml`)
`verified_yml/resolute_on_trixy/Gthumb-resolute.yml` runs gthumb 4 from `ppa:ubuntuhandbook1/gthumb` on trixie. The PPA is just one more `sources:` line, and pydeb2ai's resolver picks its higher-versioned `gthumb`. `wrap_bins:` covers gthumb's own `video-thumbnailer`; the GStreamer playback plugins are listed in `packages:`; the GStreamer settings and scanner wrapper are automatic.

**GTK 4.20+ apps and icon themes:** newer GTK draws symbolic icons with its own SVG-to-render-node converter. With the elementary-xfce 0.21 icon theme, some icons render blank in the bundled GTK 4.22 (Home, Documents, Downloads, Public, Videos, the Back/Forward/Up arrows); with Adwaita every icon shows. A GTK 4.22 app installed natively behaves the same. Since v1.0.32, when the AppDir bundles GTK 4.20 or newer, AppRun sets `GDK_DISABLE=icon-nodes`, which makes GTK use its older icon loader and fixes this (verified with Foliate). Set `GDK_DISABLE` in `env:` to override.

### E. An App That Restarts Itself (`Audacity-resolute.yml`)
`verified_yml/resolute_on_trixy/Audacity-resolute.yml` runs Audacity 3.7.7 (wxWidgets on GTK3) from Ubuntu 26.04 on trixie. It is the `--draft` output plus two additions, both caused by the same fact: under `bundle_libc` the process's own executable (`/proc/self/exe`) is the bundled `ld-linux`, not the app.
* Audacity derives its data prefix from its executable's location, so it would look for `/usr/share/audacity` on the host. `AUDACITY_PATH` in `env:` points it at the bundled data (Nyquist effects, presets, translations).
* Audacity checks newly found plugins in a child process started as `"<own executable>" --host <port>`. `ld-linux` rejects `--host`, so each check timed out after about 15 seconds and the plugin was disabled as incompatible. The recipe's `script:` changes that command in `lib-module-manager.so`, keeping its length, to `<ld-linux>-h --host <port>`, and makes `ld-linux-x86-64.so.2-h` a symlink to AppRun, which starts Audacity properly.

The recipe does not use `loader_in_bin: true` (v1.0.43). With it the loader is `usr/bin/ld-linux-x86-64.so.2`, so the `-h` link would have to be `usr/bin/ld-linux-x86-64.so.2-h`.

Audio comes from the host: `libasound` and `libjack` are excluded, so ALSA uses the host's PipeWire/PulseAudio plugins, and `libjack.so.0` must be installed on the host (`libjack-jackd2-0`).

### F. An App That Runs Helper Programs (`Kdenlive-resolute.yml`)
`verified_yml/resolute_on_trixy/Kdenlive-resolute.yml` runs Kdenlive 25.12.3 (Qt6/KF6, MLT 7) from Ubuntu 26.04 on trixie. Kdenlive does its real work in other programs and libraries it finds at runtime, so the `--draft` output needed these additions:
Since v1.0.45 the recipe lists neither the helpers nor the MLT paths below: `auto_wrap_bins` (v1.0.35) wraps the helpers and AppRun sets the MLT, frei0r and LADSPA paths for bundled plugins. It also uses `loader_in_bin: true` and bundles `qml6-module-qtquick-effects`, as the v1.0.44 `--draft` does; since v1.0.49 `libgpg-error0` is bundled by the host check instead of the recipe.
* **Helper programs in `wrap_bins:`** (automatic since v1.0.35, see `auto_wrap_bins`). Kdenlive renders with `kdenlive_render` and `melt`, probes media with `ffprobe`/`mediainfo` and registers its MIME types with `update-mime-database`, all found through `PATH`. Under `bundle_libc` each must be wrapped, or the kernel starts it with the host loader and glibc (`update-mime-database: ... libxml2.so.16: cannot open shared object file`). `melt` is a symlink, so the real ELF `melt-7` is listed; `wrap_bins:` skips symlinks.
* **MLT paths in `env:`.** MLT hardcodes `/usr` for its modules, profiles and presets, and its frei0r and LADSPA effects: `MLT_REPOSITORY`, `MLT_DATA`, `MLT_PROFILES_PATH`, `MLT_PRESETS_PATH`, `FREI0R_PATH`, `LADSPA_PATH`. Kdenlive's recommended effect packages (`frei0r-plugins`, `swh-plugins`, `mediainfo`) are added to `packages:`.
* **KDE platform theme.** With no platform theme, Qt draws the Breeze icons in their light-theme colours, so with the dark colour scheme Kdenlive picks on first run the toolbar icons (New, Open, Save, Paste) were invisible. The host's platform theme cannot be used under `bundle_libc`, so the recipe bundles `plasma-integration` and sets `QT_QPA_PLATFORMTHEME=kde`, which recolours icons for the active scheme. Kdenlive's own "force Breeze icons" settings did not help.
* `qt6-image-formats-plugins` for the WebP splash image, and `breeze-wallpaper` (39 MB) excluded.

`libOpenGL.so.0` is left to the host by `data/excludelist`; install `libopengl0` if Kdenlive stops with that error. Known harmless: about 80 `plugin not available: ...` lines, effects Kdenlive hides on purpose or whose plugins are not packaged; QML `TypeError: Cannot read property ... of undefined` lines from `Ruler.qml`/`Timeline.qml` while the timeline loads and closes.

### G. An App With Plug-in Programs (`Gimp-resolute.yml`)
`verified_yml/resolute_on_trixy/Gimp-resolute.yml` runs GIMP 3.2.2 (GTK3, GEGL/babl) from Ubuntu 26.04 on trixie (needs v1.0.36). GIMP's plug-ins are separate programs that GIMP starts itself, so the `--draft` output needed these additions:
* **Install paths in `env:`.** `libgimpbase` has `/usr/share/gimp/3.0`, `/etc/gimp/3.0` and `/usr/lib/<triplet>/gimp/3.0` compiled in, and the plug-ins use the same library, so `binpatch_files:` on the executables is not enough: `GIMP3_DATADIR`, `GIMP3_SYSCONFDIR`, `GIMP3_PLUGINDIR`, `GIMP3_LOCALEDIR`. Without them the first start ends with "User installation failed". GEGL and babl look for their modules in `/usr/lib/<triplet>` too; since v1.0.59 the build sets `GEGL_PATH` and `BABL_PATH` itself ("GEGL operation missing: gegl:alien-map" without them).
* **Plug-ins in `wrap_bins:` by pattern.** Each C plug-in is `plug-ins/<name>/<name>`, started by GIMP by path, not through `PATH`, so `auto_wrap_bins` does not reach it; started directly, each one failed with "libgimp-3.0.so.0: cannot open shared object file" and GIMP logged `gimp_wire_read(): unexpected EOF`. `usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/*/*` and `.../extensions/*/*` wrap all 130+ of them. GIMP registers the first executable named `<name>` or `<name>.<ext>` in a plug-in folder, which could be the `<name>.bin` backup, so backups have no execute bit. Python and Script-Fu plug-ins are scripts and start `python3` and `gimp-script-fu-interpreter-3.0` through `PATH`, which are wrapped already.

Known harmless: `Application icon missing: /usr/share/icons/hicolor/...` lines. GIMP takes its window icon from its compiled-in `/usr` prefix; the desktop uses the AppImage's own icon.

### H. An App That Finds Its Files From Its Own Path (`Krita-resolute.yml`)
`verified_yml/resolute_on_trixy/Krita-resolute.yml` runs Krita 6.0.1 (Qt6, KF6, Python plug-ins via PyQt6) from Ubuntu 26.04 on trixie. Krita works out its install prefix as `<directory of its executable>/../`. Under `bundle_libc` that executable (`/proc/self/exe`) is the bundled `ld-linux`, by default the one in `usr/lib/x86_64-linux-gnu`, so the prefix was `usr/lib/`. The `--draft` output needed these additions:
* **`loader_in_bin: true`** (since v1.0.43). Up to v1.0.42 the recipe needed `KRITA_PLUGIN_PATH` in `env:` (without it Krita found none of its 169 plugins and crashed at startup in `KoSvgTextShape::collectPaths`) and symlinks `usr/lib/share -> ../share` ("You don't have any resource bundles enabled") and `usr/share/krita-python-libs -> ../lib/x86_64-linux-gnu/krita-python-libs` ("Cannot set Python paths"). With the loader copy in `usr/bin` the prefix is `usr/` and none of these are needed; the symlinks also made Krita read its action files twice (the "Duplicated action name" lines).
* **`usr/lib/mlt-7 -> x86_64-linux-gnu/mlt-7` in `script:`.** Inside an AppImage Krita sets `MLT_REPOSITORY` to `$APPDIR/usr/lib/mlt-7`, whatever its executable.
* **Packages the Ubuntu package does not depend on:** `qml6-module-qtquick-controls`, `-layouts`, `-shapes` and `-window` (the Text Properties docker failed with 'module "QtQuick.Controls" plugin "qtquickcontrols2plugin" not found'), `python3-pyqt6` and `qml6-module-qtmultimedia` (Recommends), and `libheif-plugin-aomenc`, `-x265`, `-libde265` (HEIF and AVIF export failed without encoders).
* **An upstream Scripter fix.** Scripter's editor sets `_documentChanged` but reads `_documentModified`, so Run on a script not yet edited failed with `AttributeError`. A same-line `sed` renames it.

Known harmless: QML "Binding loop detected" warnings from Krita itself.

### I. An App That Starts Helpers by Full Path (`Obs-studio-resolute.yml`)
`verified_yml/resolute_on_trixy/Obs-studio-resolute.yml` runs OBS Studio 32.1.0 (Qt6, Python and Lua scripting) from Ubuntu 26.04 on trixie. The v1.0.37 `--draft` output needed these additions; since v1.0.39 `--draft` produces all three itself:
* **`obs-plugins`.** `--draft` lists it only as a skipped Recommend, but it holds the PipeWire (Wayland) screen capture, ALSA, JACK, DeckLink and VLC source plugins.
* **`binpatch_files:` for `libobs.so.30` and `obs-plugins/obs-ffmpeg.so`.** libobs looks for its plugins and their data under the compiled-in `/usr/lib/x86_64-linux-gnu/obs-plugins` and `/usr/share/obs`, and `obs-ffmpeg` starts `obs-ffmpeg-mux` by its `/usr` path.
* **`wrap_bins:` for `usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg/obs-ffmpeg-mux`.** `auto_wrap_bins` only looks in the `bin` directories, so this helper started with the host loader and MKV recording failed with "libobs.so.30: cannot open shared object file". Hybrid MP4 recording is muxed inside OBS and worked without it.

Host-side features: VAAPI encoding uses the host's VA driver; NVENC needs the NVIDIA driver; the VLC source needs the host's `libvlc`; the virtual camera needs `v4l2loopback-dkms` (OBS loads it with `pkexec modprobe`). Ubuntu's package has no browser source.

Known harmless: "Failed to load 'en-US' text" for the DeckLink modules and "A DeckLink iterator could not be created" without DeckLink hardware.

### J. An App With Python Extensions (`Inkscape-resolute.yml`)
`verified_yml/resolute_on_trixy/Inkscape-resolute.yml` runs Inkscape 1.4.3 (GTK3, Python extensions) from Ubuntu 26.04 on trixie. The v1.0.39 `--draft` output needed these additions; since v1.0.40 `--draft` produces the first two itself, and the third is in every AppRun:
* **Python modules.** The extensions import `lxml`, `numpy`, `scour`, `cssselect` and `platformdirs`, which `inkscape` only recommends.
* **`libgpg-error0` kept.** Resolute's libgcrypt needs a newer libgpg-error than trixie has, so Inkscape did not start. Since v1.0.48 the build's host check bundles it by itself (`libgcrypt20 needs libgpg-error0 (>= 1.56), host has 1.51-4`), and since v1.0.49 the recipe no longer lists it.
* **A higher open-file limit.** The XML editor's GtkSourceView keeps about 700 files open; with a 1024 limit Inkscape crashed with "Too many open files" while loading icons.

Added by hand:
* **`env: INKSCAPE_COMMAND: "$HERE/AppRun"`.** Extensions that convert text to paths (HPGL, plotter, DXF) run `inkscape` again through `inkex`. The raw `usr/bin/inkscape` needs AppRun's loader and environment and failed with "libgiomm-2.4.so.1: cannot open shared object file".
* **`python3-gi` and `gir1.2-gtk-3.0`** for `inkex.gui`, which some extension dialogs use.
* **`wrap_bins:`** `gio-launch-desktop` and `dconf-service`, which the build report flags.

Known harmless: `CMSSystem::load_profiles` lines about duplicate or invalid ICC profiles in the host's `/usr/share/color/icc`, and on the command line "Failed to wrap object of type 'PangoFT2FontMap'".

### K. An App That Embeds Python (`Blender-resolute.yml`)
`verified_yml/resolute_on_trixy/Blender-resolute.yml` runs Blender 5.0.1 from Ubuntu 26.04 on trixie (333 MB). Since v1.0.41 `--draft` adds the Python modules Blender's scripts import (`python3-numpy`, `-requests`, `-urllib3`; `-openimageio` and `-zstandard` as commented suggestions) and no longer adds ROCm's `libamdhip64-7`. Every AppDir with a wrapped Python now also keeps `usr/bin/python3.<minor>`, which Blender needs to set `sys.executable`.

Added by hand:
* **`loader_in_bin: true`** (since v1.0.43). Blender's embedded Python ignores `PYTHONHOME` and `PYTHONPATH` and looks for its home next to Blender's own executable. Under `bundle_libc` that was the bundled ld-linux in `usr/lib/x86_64-linux-gnu`, so it stopped with "No module named 'encodings'" and up to v1.0.42 the recipe set `env: BLENDER_SYSTEM_PYTHON: "$HERE/usr"`. With the loader copy in `usr/bin` the home is `usr/`; Debian's `site.py` then adds `usr/lib/python3/dist-packages`.
* **`env: BLENDER_SYSTEM_RESOURCES: "$HERE/usr/lib/blender"`**, so the scripts and data paths are absolute (binpatched, they are `././lib/blender`, relative to the working directory).
* **`python3-openimageio` and `python3-zstandard`** (UV Layout PNG export, compressed `.blend` files).
* **Two `script:` fixes for bugs in Ubuntu's package.** Under Python 3.14 (PEP 649) `bpy_extras.io_utils.orientation_helper` replaced each class's annotations with an empty dict, so the FBX and BVH operators lost every option but the axes ("'ExportFBX' object has no attribute 'use_space_transform'"). FBX import of files with lights set `light.cycles.cast_shadow`, which Blender 5.0 no longer has. Both are one-line `sed` edits checked with `grep -q`.
* **`wrap_bins:`** `gio-launch-desktop`, which the build report flags.

Host side: OpenGL/Vulkan drivers and `libjack.so.0` come from the host. Ubuntu ships no CUDA, OptiX or HIP kernels, so Cycles renders on the CPU only. Known harmless: "Draco mesh compression is not available" on glTF export, and "CUEW/HIPEW initialization failed" warnings.

### L. An App That Needs Absolute Data Paths (`Emacs.yml`, v1.1.4)
`verified_yml/trixy_on_trixy/Emacs.yml` runs GNU Emacs 30.1 (GTK3) from trixie, native (about 130 MB). The plain `--draft emacs-gtk` relocates `usr/bin/emacs-gtk`, and the build works, but Emacs then knows its Lisp dir only as `././/share/emacs/30.1/lisp`: Emacs adds the subdirectories of a Lisp dir only when its name is absolute, so most packages could not load ("Cannot open load file: No such file or directory, message"). The recipe drops `binpatch_files:` and uses Emacs' own variables instead:
* **`env:`** `EMACSLOADPATH`, `EMACSDATA`, `EMACSDOC` and `EMACSPATH` with `$HERE` paths to the bundled `share/emacs/30.1/{site-lisp,lisp,etc}` and `libexec/emacs/30.1/x86_64-linux-gnu`.
* **The dump file:** unrelocated, Emacs looks for its `.pdmp` next to its executable; `script:` links `usr/bin/emacs-gtk.pdmp` to the fingerprinted `emacs-<hash>.pdmp` in `usr/libexec`.
* **Native compilation:** packages without a bundled `.eln` file are compiled at run time by libgccjit, which links against `crti.o` (`libc6-dev`) and `crtbeginS.o` (`libgcc-14-dev`). A `site-start.el` turns this off (`native-comp-jit-compilation`) when the host lacks those files; the packages then load byte-compiled.
* `startup_wm_class: Emacs`. Since v1.1.4 the build picks `emacs.desktop` itself (it took `emacs-mail.desktop` before, the mail composer).
Checked in a `debian:trixie` container: the start screen, `message` and `org` load, and an Org file exports to HTML in `--batch` mode.

### M. An App Whose Launcher Builds Its Own Paths (`Octave.yml`, v1.1.5)
`verified_yml/trixy_on_trixy/Octave.yml` runs GNU Octave 9.4 (Qt6 GUI and CLI) from trixie, native. `usr/bin/octave` starts the GUI as its install prefix `/usr` plus `libexec/octave/9.4.0/exec/.../octave-gui`, so the plain draft's AppImage stopped with "failed to exec octave-gui". Octave reads the prefix from `OCTAVE_HOME`, so the recipe sets `OCTAVE_HOME: "$HERE/usr"` and drops the draft's `binpatch_files:` (with them AppRun changes into `usr/`, and Octave's working dir, where `save` writes, was inside the AppImage). Its libraries `liboctinterp`/`liboctgui` live in `usr/lib/<triplet>/octave/9.4.0`, which since v1.1.5 is a detected private library dir. `octave-cli` needs `libGLU.so.1`, bundled since v1.1.5. `startup_wm_class: octave-gui`. `libqt6sql6-sqlite` is in `packages:` because the documentation viewer (Qt Help) reads its `.qhc` index through SQLite; without it Octave said "Could not setup the data required for the documentation viewer" (since v1.1.5 `--draft` adds the driver for apps that use `libqt6help6`). `help` runs the bundled `makeinfo`, a Perl script that needs the host's full Perl (`Encode`). Checked in a `debian:trixie` container: the GUI's welcome window, and in the CLI `inv(magic(3))`, `which sin`, `save` to the current dir.

### N. A Python App With a Data Path in Its Code (`Catfish.yml`, v1.1.5)
`verified_yml/trixy_on_trixy/Catfish.yml` runs Catfish 4.20 (GTK3 file search) from trixie. Catfish sets its data dir in `catfish_lib/defs.py` (`"/usr/share/catfish"`) and joins it to the module's own dir; before v1.1.8 the draft did not relocate Python modules, so the plain draft stopped at start (`project_path_not_found`). The recipe's one `script:` line `sed`s it to `../../../../share/catfish`; since v1.1.8 a plain draft writes an equivalent `script:` by itself. Checked: the smoke test's window "Catfish" matches `org.xfce.Catfish.desktop`.

### O. An LV2 Effects Host From Forky (`Easyeffects-forky.yml`, v1.1.5)
`verified_yml/forky_on_trixy/Easyeffects-forky.yml` runs EasyEffects 8.3 (Qt6/Kirigami) from forky on trixie (`bundle_libc: true`, about 260 MB). It is the plain `pydeb2ai --draft easyeffects --dist forky --host trixie` output plus `startup_wm_class: easyeffects`. The draft adds the LV2 plugin packages EasyEffects only recommends (`lsp-plugins-lv2`, `calf-plugins`, `mda-lv2`, `zam-plugins`), and AppRun sets `LV2_PATH` to the bundled plugins. EasyEffects needs a running PipeWire on the host; without one it quits at start ("Could not create PipeWire context"), as in the build's smoke test.

### P. A Plain Draft With Nothing Added (`Darktable-resolute.yml`, v1.0.54)
`verified_yml/resolute_on_trixy/Darktable-resolute.yml` runs darktable 5.4.1 (GTK3, Lua, OpenCL) from Ubuntu 26.04 on trixie (about 190 MB). It is the plain `pydeb2ai --draft darktable --dist resolute --host trixie` output with nothing added by hand: `loader_in_bin: true` (libdarktable looks up its own executable to find its data), `binpatch_files:` for `libdarktable.so` and `darktable-rs-identify`, and the automatic helper wrapping for `darktable-cli` and the other tools. Up to v1.0.53 the draft also listed the geotagging module, whose only `/usr` strings are the host's `zone.tab` paths; patched, its time zone list came up empty, so since v1.0.54 `--draft` leaves time zone paths alone. darktable finds the bundled lensfun lens database by itself (it falls back to `<datadir>/../lensfun` when `/usr/share/lensfun` is missing). OpenCL GPU drivers (ICDs under `/etc/OpenCL/vendors`) come from the host.

### Q. A Plain Draft for a Video Editor (`Shotcut-resolute.yml`, v1.0.62)
`verified_yml/resolute_on_trixy/Shotcut-resolute.yml` runs Shotcut 26.01.30 (Qt6/QML, MLT 7) from Ubuntu 26.04 on trixie (about 250 MB). It is the plain `pydeb2ai --draft shotcut --dist resolute --host trixie` output with nothing added by hand (v1.0.62). The draft adds `loader_in_bin: true` (Shotcut runs `melt-7` and `ffmpeg` from its own directory), `binpatch_files:` for `usr/bin/shotcut`, the Qt SQLite driver for Shotcut's thumbnail database, and `ffmpeg`, which Shotcut needs for Convert, Reverse, screen capture and subtitles but does not depend on. The build wraps `melt-7`, `ffmpeg` and `ffprobe` and sets the MLT and frei0r variables itself. MLT's FFmpeg module (`libmltavformat.so`) also links `libjack.so.0`, which the host provides (`libjack-jackd2-0` or `pipewire-jack`): on a host without it Shotcut opens no media files, and since v1.0.62 the smoke test says so with a WARNING.

---

### R. Apps That Find Their Own Files (`Lmms.yml`, `Neovim.yml`, v1.1.6)
`verified_yml/trixy_on_trixy/Lmms.yml` (LMMS 1.2.2, Qt5) and `Neovim.yml` (Neovim 0.10.4) are plain v1.1.6 drafts (LMMS plus `startup_wm_class: lmms`). Neither relocates anything, so AppRun stays in the caller's folder: LMMS finds its data from its own path and its instrument and effect plugins through `LMMS_PLUGIN_DIR`, which the draft sets; Neovim finds `$VIM`/`$VIMRUNTIME`, its syntax files and tree-sitter parsers from its own path. Neovim's package has no `.desktop` file, so the build writes one with `Terminal=true`. Checked in a `debian:trixie` container: `lmms -r demo.mmpz -o song.wav` renders all instruments into `./song.wav`; `nvim notes.txt` opens and writes `./notes.txt`.

## 11. Debugging, Logging & Troubleshooting


### Build Report Lines (v1.0.42)
* **Python modules not bundled.** When the AppDir has a Python, the build scans the app's own `.py` files (not the Python library dirs) and checks each imported module against the bundled `usr/lib/python3.X`, `lib-dynload` and `usr/lib/python3/dist-packages`. A module imported at the top of a file that a `python3-*` package in the APT index provides is a WARNING naming that package (`add to packages: python3-pyparsing (pyparsing, imported by usr/share/inkscape/extensions/hpgl_parser.py)`). Optional imports (inside a function or `try:`) and modules no package provides (Inkscape's `scribus`) are INFO lines. Modules an app builds into its own executable (Blender's `bl_math`, `mathutils`) are recognised from the program's strings and left out.
* **Symlinks out of the AppImage.** Links with an absolute target resolve on the host at run time; they are listed as one INFO line (`usr/lib/ssl/certs -> /etc/ssl/certs` is intended). Since v1.1.1 a bundled `libcrypto` always gets these `usr/lib/ssl` links (`certs`, `cert.pem`, `openssl.cnf`, `private`), as Debian's `openssl` package makes them: after `binpatch` OpenSSL looks for the CA store there, and without them every HTTPS site was "not valid" (Links2). `usr/lib/python3.X/sitecustomize.py`, which Debian/Ubuntu link to `/etc/python3.X/sitecustomize.py` (Ubuntu's crash-report hook), is removed during the build, because the host has no such file or one for another Python.
* **Compiled-in `/usr` paths (v1.0.59).** Every bundled ELF file is searched for `/usr/lib/...`, `/usr/libexec/...` and `/usr/share/...` strings naming a directory the AppDir also has. Such a file reads the host's copy at run time, never the bundled one. Directories that no AppRun variable covers are reported as INFO lines, split by what the building host has: those it lacks are listed one per line with the files naming them (the feature finds nothing there, e.g. `/usr/lib/x86_64-linux-gnu/graphviz: libgvc.so.7.0.6` for GIMP in a minimal container), the rest share one line (`the host's copy is used: /usr/share/locale, ...`). Directories AppRun, `qt.conf`, `XDG_DATA_DIRS` or the host already handle (GStreamer, gdk-pixbuf, typelibs, GIO modules, icons, MIME, time zones, systemd/udev) are left out, and files fixed by `binpatch_files:` no longer match. `binpatch_files:` or an `env:` variable can point a listed file at the bundle. This replaces the planned `/usr/share/locale` report. Since v1.0.60 the search also reads UTF-16 strings, which is how Qt's `QStringLiteral` stores paths (`libqca-qt6`'s `/usr/lib/<triplet>/qca-qt6`, KF6 Purpose's helper dir), and `/usr/lib/<triplet>/libexec` is left out when only KDE Frameworks files name it (see KDE helpers in [Automatic Shims](#7-automatic-shims--appdir-polish)). The named-helper search of `auto_wrap_bins` reads UTF-16 names too.
* **`gst-ptp-helper`** is reported as an INFO line, not a WARNING: GStreamer only starts it for PTP network clocks.
* **Inspect the build log:** Every run creates `./pydeb2ai-<recipe>-<timestamp>.log` with full `DEBUG` output, including the exact recipe, every resolved/cached `.deb`, every pruned library, and full Python tracebacks on failure.
* **Read the build reports (v1.0.35):** after library pruning the build logs
  * `Host must provide N excluded libraries: libOpenGL.so.0 (libopengl0), ...`: libraries bundled files need that `data/excludelist`, `data/excludedeblist` or the recipe's `exclude:` leave to the host, with the likely package. Check these are installed on the target system (the package name is derived from the soname, e.g. `libjack.so.0` is listed as `libjack0`, while Debian desktops usually have `libjack-jackd2-0`);
  * `WARNING Needed but neither bundled nor left to the host by the exclude lists`: a real gap; each entry names the first file that needs the library. Since v1.0.47 libraries that only optional plugins need (libcaca's OpenGL plugin needing `libGLU.so.1` and `libglut.so.3`) are an INFO line, `Not bundled, needed only by optional plugins`;
  * `Largest bundled packages (.deb size)`: the ten biggest `.deb`s, to spot candidates for `exclude:` (Kdenlive's 38 MB `breeze-wallpaper`).
  * (v1.0.39, `bundle_libc` only) `WARNING N program(s) outside the bin dirs are named in bundled binaries but would start with the host's loader and glibc`: programs another bundled file names (so it probably starts them by path) that no `wrap_bins:` entry covers. Without a wrapper they fail on the host (OBS's `obs-ffmpeg-mux`: "libobs.so.30: cannot open shared object file"). Add the app's own ones to `wrap_bins:`. Library tools such as glib's `gio-launch-desktop` and libv4l's `ov511-decomp` also show up here. Programs nothing names (udev tools, `glib-compile-schemas`) are listed at `INFO` level. Since v1.0.47 `auto_wrap_bins` wraps the named ones, so this WARNING only appears with `auto_wrap_bins: false`.
* **Warning recap (v1.0.47):** the closing summary repeats every WARNING of the run, shortened to one line each (`Warnings  : 2 (shortened here; ...)`), or says `Warnings  : none`. A failed build recaps the warnings logged before the error.
* **`SHA256 of N downloaded or cached .deb(s) matches the APT index` (v1.0.47):** every `.deb` from an APT index was checked. Since v1.0.65 the indexes are checked too, against the suite's signed `InRelease` (see [Signed APT Indexes](#signed-apt-indexes-v1065)), so together with the `Signed indexes: InRelease signature OK` line this also guards against a tampered mirror. For a source line logged as `Signed indexes: not verified, ...` it still guards only against corrupt, truncated or swapped files.
* **`binpatch_files:` log lines (v1.0.39)** name the `/usr` paths each file contained, e.g. `relocated /usr -> ././ in usr/lib/x86_64-linux-gnu/libobs.so.30 (/usr/share/obs, /usr/local/share, /usr/lib/x86_64-linux-gnu)`.
* **Trace runtime launches (`bundle_libc`):**
  ```sh
  APPIMAGE_DEBUG_LOG=/tmp/run.log ./out/MyApp.AppImage
  cat /tmp/run.log
  ```
* **Inspect the built AppImage without mounting FUSE:**
  ```sh
  ./out/MyApp.AppImage --appimage-extract
  ls -la squashfs-root/
  ```
* **Common errors:**
  * *`Unknown top-level key 'exclude' (did you mean to indent 'exclude:' under 'ingredients:'?)`*: Indent `exclude:` two spaces under `ingredients:`.
  * *`Recipe script failed with exit code 127`*: Do not wrap single-line `script:` commands in outer YAML quotes (`- '...'`); `script:` lines are executed as raw bash.
  * *`N APT source(s) unreachable, stopping so no package comes from the wrong archive`* (v1.0.46): no `Packages` index could be read for any component of the listed `sources:`/`ppas:` line, so the build (and `--draft`) stops instead of quietly taking the package from the other sources, e.g. the main archive's older version instead of the PPA's (gThumb 3.12 instead of 4). Each line shows the reason (`HTTP Error 404`, `403 Forbidden`, a proxy or DNS error). Check the network or proxy, the PPA's `owner/name` spelling and that the PPA publishes for the recipe's `dist` (Launchpad's `+packages` page), or comment the line out to build without it. A line where only some components are missing (e.g. a repo without `non-free`) logs a WARNING and the build goes on; a published but empty index (a fresh `-security` pocket) is fine.
  * *`.../InRelease: the signature is BAD`* or *`SHA256 ... differs from the signed InRelease`* (v1.0.65): the mirror or a proxy served files the archive did not sign. Try again later or with another mirror; `--no-verify-release` only to confirm that this is the cause (see [Signed APT Indexes](#signed-apt-indexes-v1065)).
  * *`Signed indexes: not verified, no key for its signature on this host ...`* (INFO): the build goes on unverified for that line. For Ubuntu sources on Debian install `ubuntu-keyring`; for a PPA, put its key in `/etc/apt/keyrings` and add `[signed-by=...]` to its `sources:` line.
  * *`No space left on device`*: old `.deb` versions in `./<app>/`, unpacked AppDirs and the shared cache add up over many builds; see [Where pydeb2ai Keeps Files](#where-pydeb2ai-keeps-files-and-when-to-clean-up).
  * *`Unresolved package (virtual or missing from repo)`*: Verify the exact Debian package name for your target suite (e.g. `qt6-svg-plugins` instead of `qtsvg6-plugins` in Debian Forky).
  * *Missing shared library at runtime*: Check whether it was stripped by `data/excludelist` (add to `include_libs:`) or lives in a nested subdirectory deeper than 1 level under `usr/lib/<multiarch>/` (append that path to `LIB_PATH` or `LD_LIBRARY_PATH`).
  * *Proprietary launcher resets `LD_LIBRARY_PATH` (e.g. `ZoomLauncher`)*: If a wrapper binary overwrites `LD_LIBRARY_PATH` to its own directory (`usr/bin/`), symlink the remaining non-blacklisted libraries in `post_script:` (after library pruning) rather than moving them in `script:`:
    ```yaml
    post_script:
      - |
        for f in usr/lib/x86_64-linux-gnu/*.so*; do
          base="$(basename "$f")"
          [ -e "usr/bin/$base" ] || ln -s "../lib/x86_64-linux-gnu/$base" "usr/bin/$base"
        done
    ```
  * *FUSE unavailable (Docker/container)*: `pydeb2ai` automatically sets `APPIMAGE_EXTRACT_AND_RUN=1` when `/dev/fuse` is absent or Docker is detected.

---

## 12. Running the Test Suite

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

GitHub runs the same suite on Python 3.9 and 3.13 for every pull request and every push to `main` (`.github/workflows/tests.yml`); tests that need a tool the runner lacks skip themselves.

All tests use Python's built-in `unittest` module and verify:
* YAML parsing, inline comments, multiline block scalars, flow lists, double-quoted escapes, `env:` key validation, schema validation, and `output:` key parsing (`tests/test_recipe.py`)
* Debian Policy §5.6.12 version comparison (`tests/test_debver.py`)
* APT index parsing, virtual `Provides`, `excludedeblist` overrides, `--dry-run` local `.deb` indexing, real `dpkg-deb` integration, GitHub release asset selection, and PPA source expansion, stopping on an unreachable PPA or source line (v1.0.46, also end to end in `tests/test_pipeline.py`), plus offline `Packages.xz` -> `.gz` -> plain fallback (including corrupt downloads) and component/flat-repository URL expansion (`tests/test_apt.py`)
* POSIX `/bin/sh` syntax validation (`sh -n`) for all `AppRun` templates, environment exports, private library directory detection, and runtime execution of AppRun/shims against a fake `ld-linux` (no empty `LD_LIBRARY_PATH` entries, `loaders.cache` rewriting and cleanup) (`tests/test_apprun.py`)
* `.desktop` normalization, library blacklisting, `.DirIcon` selection, exact hicolor icon size matching, ELF `GLIBC_2.x` scanning, permission normalization, `python3`/`QtWebEngineProcess`/`wrap_bins:` shims, the `ar`+`tar` extraction fallback, stale-artifact handling during packaging, runtime execution of the glycin `bwrap` shim, icon preference order, relocatable `loaders.cache` generation, `-o` output/`.zsync` naming, uruntime update-info embedding and tool-failure reporting (`tests/test_appdir.py`)
* setuid/setgid bits cleared during permission normalization (`tests/test_appdir.py`); Sonnet plugins in `--draft` (`tests/test_drafter.py`)
* Every verified recipe excludes `mesa-libgallium`, `libegl-mesa0` and `libglx-mesa0`, in its own `exclude:` or, for plain v1.0.54 drafts, through `data/excludedeblist` (`tests/test_recipe.py`)
* `verified_yml/trixy_on_trixy/` and `verified_yml/forky_on_forky/` hold the same 28 apps as native recipes for their own suite, and the forky SMPlayer recipe filters the mpv option forky dropped (v1.0.50, `tests/test_recipe.py`); a native AppDir with bundled typelibs gets the generated AppRun that sets `GI_TYPELIB_PATH` (v1.0.50, `tests/test_apprun.py`)
* No verified `bundle_libc` recipe lists the libstdc++/Pango/Fontconfig/HarfBuzz/Wayland/libgpg-error overrides the host check covers (v1.0.49, replacing the v1.0.45 libgpg-error pairing test, `tests/test_recipe.py`)
* The host check: versioned relation parsing, dpkg status reading (multiarch, `Provides`), bundling too-old or missing host packages with their dependencies, skipped pins, drivers and glibc left to the host, needless `include_debs:`; ELF `.dynsym`/symbol-version reading, keeping libraries whose host copy is missing or lacks a version node or symbol, host-only libraries, symbol-version gaps of host libraries, `.deb` member listing, the `host_check:` key and `--no-host-check` (v1.0.48, `tests/test_v1048.py`; the compiled-library tests need `gcc`); `--draft` without hand-written ABI overrides (`tests/test_drafter.py`)
* `Exec=env NAME=VALUE prog` launchers and loader-alias safety (`tests/test_apprun.py`); `--draft` `dlopen()` library detection and the dwz debug-link exclusion (`tests/test_drafter.py`)
* `--draft` without Qt6 plugin/QML/WebEngine paths (v1.0.59), the KDE platform theme, Qt image formats and commented-out Recommends; `Recommends:` parsing (`tests/test_drafter.py`)
* ELF `PT_INTERP`/`DT_NEEDED` reading, the host-library and package-size reports, automatic helper wrapping, symlinked `wrap_bins:` entries and MLT/frei0r/LADSPA defaults (`tests/test_report.py`); `wrap_bins:` glob patterns and non-executable backups (`tests/test_appdir.py`); the `auto_wrap_bins` key (`tests/test_recipe.py`); the verified Krita recipe's plugin path and prefix symlinks and the OBS Studio recipe's binpatched libobs and wrapped `obs-ffmpeg-mux` and the Inkscape recipe's `INKSCAPE_COMMAND` and the Blender recipe's Python home and 3.14 fixes (`tests/test_recipe.py`); `--draft` Python Recommends and `libgpg-error0`, imported Python modules and the ROCm HIP skip (`tests/test_drafter.py`); the AppRun open-file limit (`tests/test_apprun.py`); the versioned Python link and the `sitecustomize.py` link removal (`tests/test_appdir.py`); the Python module and outside-link reports and the quieter `gst-ptp-helper` (`tests/test_report.py`); auto-wrapping named helpers, `.deb` SHA256 checks, the warning recap and optional-plugin libraries (`tests/test_v1047.py`); AppRun hiding a host venv (`tests/test_apprun.py`); `loader_in_bin:` copying the loader to `usr/bin` and AppRun, `wrap_bins:` shims and the glycin `bwrap` shim preferring it, and the Krita and Blender recipes using it (`tests/test_apprun.py`, `tests/test_recipe.py`); `--draft` adding `loader_in_bin:` for apps that look up their own executable (`tests/test_drafter.py`)
* Bundled GStreamer defaults and `gst-plugin-scanner` wrapping (`tests/test_appdir.py`); `--draft` `usr/libexec` helpers and GStreamer playback plugins (`tests/test_drafter.py`)
* `Source:` parsing, the app's sibling packages, helpers outside the bin dirs and their globs, `binpatch_files:` never globbing the shared library dirs, same-source Recommends, QML import mapping and the `libvlc5` skip (`tests/test_drafter.py`); the unwrapped-helper report and `binpatch_files:` path logging (`tests/test_report.py`)
* `--draft` leaving the host's `zoneinfo` paths out of `binpatch_files:`, and the plain-draft darktable recipe (v1.0.54, `tests/test_drafter.py`, `tests/test_recipe.py`)
* The Qt6 `qt.conf` in `usr/bin` and next to the real loader (not the `lib64` symlink), its keys pointing into the bundle only for bundled directories, the Qt6 and plugin/data-dir AppRun defaults (`MAGIC` only with a bundled libmagic), the Qt5 `qt.conf` unchanged, and the compiled-in `/usr` path report with its `env:` coverage and host split (v1.0.59, `tests/test_v1059.py`)
* Several recipes in one run (directories expanded and sorted, duplicates once, one `run_build` per recipe, the summary table with size, warnings and smoke result, exit code, `--log`/`-o` refused) and `--lint` (errors, include-list no-ops, host-check notes, keys that need `bundle_libc`, `script:` lines with a declarative key, `env:` compared with a previous build's AppDir, no lint warning in any verified recipe); signed indexes with real `gpg` keys checked by `sqv` and `gpgv` (good, tampered, missing key, unsigned, armored keys, expired `Valid-Until`), a `Packages` file that differs from the signed list, flat repos and `signed-by=` (v1.0.65, `tests/test_v1065.py`, `tests/test_v1065_release.py`)
* The bundle manifest (contents, sorted packages, local and other `.deb`s, pins) written into the AppDir by the offline pipeline, read back from an AppDir, a `.json` file and an AppImage's `--appimage-extract`; `--outdated` comparing versions (newer, pinned, gone, unchecked), reading each set of source lines once, its log lines and exit code; the shared `.deb` cache (a second app takes the first one's `.deb`s, a damaged shared copy is replaced, an app's existing cache fills it, `None` turns it off, pruning by age) and the new options (v1.0.64, `tests/test_v1064.py`)
* The smoke test's window check against a real `Xvfb` (an `xterm` with its own class: window, `WM_CLASS`, screenshot), the PNG writer, the window/`.desktop` matching rules and their log lines, `startup_wm_class:` writing `StartupWMClass=` into `[Desktop Entry]` only, the `Icon=` report, and the pinned AppImage runtime with `PYDEB2AI_RUNTIME_FILE` (v1.0.63, `tests/test_v1063.py`)
* `--draft` adding the Qt SQLite driver (server drivers as suggestions) and `ffmpeg`/`mediainfo` when the app runs them from its own directory, the smoke test's WARNING for libraries left to the host that the machine lacks, and the plain-draft Shotcut recipe (v1.0.62, `tests/test_v1062.py`)
* `bundle_libc` AppRun dropping the host's `LD_PRELOAD` unless `PYDEB2AI_KEEP_LD_PRELOAD=1` (a recipe's `LD_PRELOAD` still applies, the host's value is saved for host programs), the debug log listing the sorted environment, and no verified recipe repeating the Qt6 paths the build sets while Qt5 and Zoom's own Qt paths stay (v1.0.61, `tests/test_v1061.py`)
* The bundled `kioexec` linked into `usr/bin` and the loader directory, never over an existing file; UTF-16 strings in the compiled-in path report and the named-helper search; the KDE Frameworks `libexec` line left out (v1.0.60, `tests/test_v1060.py`)
* The smoke test counts the libraries that host plugins and modules need (fcitx5's and ibus's GTK input-method modules) as expected, while the modules stay on their INFO line and host glibc under `bundle_libc` stays a problem (v1.0.58, `tests/test_v1058.py`)
* Exclude-list sections: parsing (headers, comments, entries before a header), `read_list_file` skipping headers, built-in defaults for a missing section, every shipped entry in exactly one section, the rule sections matching the defaults, and the glibc/host-only sets the code uses (v1.0.57, `tests/test_v1057.py`)
* Parallel downloads: resolving only queues the `.deb`s, all of them are downloaded with at most `--jobs` running at once and in resolution order for the build, cached files are skipped, a SHA256 mismatch or a persistent network error stops the queue and leaves no partial file, network errors are retried, `--dry-run` downloads nothing, the indexes read in parallel give the same result as one by one, an unreachable source still stops the build, and the `--jobs` option (v1.0.56, `tests/test_v1056.py`)
* Every module, class and function under `src/pydeb2ai/` has a docstring, so the commented source stays documented (v1.0.51, `tests/test_v1051.py`)
* The exclude lists have no duplicate or malformed entries and none of the package names that no longer exist in trixie, forky or resolute; the GLES dispatchers are host-only; `bundle_libc` keeps every glibc library; split source families (exact pins, siblings of packages the check bundled) and the upstream-version comparison (v1.0.53, `tests/test_v1053.py`)
* The smoke test after each build: loader errors and softer lines in the app's output, host libraries split by soname into expected ones (drivers and what they need, NSS, the exclude lists) and gaps, plug-in dirs as INFO, the private environment, the `smoke_test:` key, `--no-smoke-test` and the skip reasons, and real runs under `Xvfb` (still running, early quit with a loader error, a signal, the throw-away `HOME`, a helper that left the session) and the VLC recipes bundling `libv4l-0t64` (v1.0.55, `tests/test_v1055.py`); the pipeline passes the packaged AppImage to it (`tests/test_pipeline.py`)
* Host programs the app opens get the host's environment back: the AppRun save snippet in every generated mode, `host-run`, the `xdg-open` and `gio-launch-desktop` helpers run against a small AppDir, `PYDEB2AI_KEEP_ENV`, a second AppRun keeping the first saved values, the `restore_host_env:` key; pinned tool downloads with SHA256 checks of cached and downloaded files (v1.0.52, `tests/test_v1052.py`)
* The version number agrees in `src/pydeb2ai/__init__.py`, this manual, `ai_log.md` and `CHANGELOG.md` (v1.1.0, `tests/test_v110.py`)
* An XPM-only icon becomes `.DirIcon`, a missing icon is a WARNING, a bundled libcrypto gets `usr/lib/ssl` links to the host's `/etc/ssl`, a failing `appimagetool`/`uruntime` shows only its last 6 output lines as errors (all in the debug log) and names the cause in the `FAILED` line, and the Links2 recipe (v1.1.1, `tests/test_v111.py`, `tests/test_appdir.py`)
* Packages without a `.desktop` file: `update-alternatives` links from `postinst` (priority, `--slave`, variables skipped, existing files kept), the terminal launcher and placeholder icon, the placeholder for a missing icon, numbered repack markers in versions (`6.0.2+dfsg1` is `6.0.2`), `--draft`'s list of `.desktop` files, and the Gnuplot, Genius and Gnome-genius recipes (v1.1.2, `tests/test_v112.py`)
* The seven trixie apps of v1.1.3: `Exec=` clean-up (quoted program, `sh -c` wrappers), `usr/games` on the native AppRun's `PATH`, absolute links to bundled files, `root_launcher:` and its `--draft` detection, the automatic `binpatch_files`, libepoxy's GL libraries in the host report, NVIDIA driver libraries left to the host, and the seven recipes (`tests/test_v113.py`)
* The v1.1.4 lessons from Emacs, Wine, ImageMagick and Ptyxis: libtool module files kept with `installed=no`, the main `.desktop` file chosen by the app's name, `Categories=` added when missing, bare `/usr/libexec` and helper scripts under `usr/lib` in `--draft`, and the Emacs recipe (`tests/test_v114.py`)
* The v1.1.5 lessons from EasyEffects, Octave and Catfish: `LV2_PATH`, LV2 dirs never relocated automatically, `libglu1-mesa` bundled, versioned private library dirs, `--draft` adding LV2 plugin Recommends and the Qt SQLite driver for Qt Help, and the Octave and Catfish recipes (`tests/test_v115.py`)
* The v1.1.6 lessons from LMMS, Xiphos, Claws Mail and Neovim: the native AppRun for every native AppDir, native `loaders.cache` from the bundled query tool, host commands left unrelocated, self-locating apps in `--draft`, the terminal-program smoke test line, and the LMMS and Neovim recipes (`tests/test_v116.py`)
* The v1.1.7 lessons from 30 random trixie apps: absolute and missing `Icon=` repaired, a Qt5 app with Qt6 in its tree, `PERL5LIB` and the bundled perl for Perl scripts, the app's Perl modules relocated, engine plugins in `--draft`, bundled programs named by `/usr/bin` path relocated automatically, vifm (`tests/test_v117.py`)
* The v1.1.12 lessons from 30 hard resolute apps on trixie: the Guile and `MATPLOTLIBRC` AppRun blocks, matplotlib's data dir and R's home relocated, libpeas plugin loaders, typelib packages and UTF-16 Qt SQL names in `--draft`, Python constants under `usr/lib` (`tests/test_v1112.py`)
* The v1.1.13 lessons from 30 hard forky apps on trixie: `#!` launchers with a host interpreter, `Implements=`, `gapplication launch` and gjs `imports.package.init`, and the D-Bus daemon note in `--draft` (`tests/test_v1113.py`)
* The v1.1.18 lessons from the first try of v1.1.17 on a fourth set of 90 new apps: raw strings, bare `/usr/share` and split `os.path.join` in Python, Python launchers left to the literal rewrite, linked and `Exec=` shell launchers, Tcl-in-sh scripts, `usr/games/share`, `$APPDIR`-aware programs (`tests/test_v1118.py`)
* The v1.1.19 lessons from the first try of v1.1.18 on a fifth set of 90 new apps: versioned `.desktop` names, undefined actions, shell launcher chains and the bundled Java link, the app's own `/etc`, library plugins, bundled D-Bus services, Endless Sky's data (`tests/test_v1119.py`)
* The v1.1.20 lessons from the first try of v1.1.19 on a sixth set of 90 new apps: triple-quoted Python paths, `env` shebangs for bundled Python scripts, Perl's `$^X` under `bundle_libc`, `/` in the app name (`tests/test_v1120.py`)
* The v1.1.22 fixes from the seventh set of 90 new apps: `.desktop` `Type=`/`DBusActivatable=`, real `*.bin` programs, Java-only AppImages, SDL base paths, `Exec=` arguments, qtchooser and the Qt5 prefix, UTF-32 strings, data dirs games change into and the config files they read (`tests/test_v1122.py`)
* The v1.1.25 fixes from the first try of v1.1.24 on 270 new apps: own `/etc` files in shell scripts, Tcl script paths and config values, Python format paths, Debian library names in drafts, JNA's native library, bare tool names after a folder change, `dpkg-architecture` calls, `.desktop` categories and unlisted actions, GNUstep loader copies (`tests/test_v1125.py`)
* The v1.1.23 fixes from the first try of v1.1.22 on 270 new apps: `.desktop` repairs, shell scripts anywhere under `usr/`, Tcl scripts run by sh, `/etc/alternatives/java`, Python launchers in `usr/games`, bare `/usr` prefixes, UTF-32 drafts, doc dirs programs name, own locale and font files in Python, the AppDir `share` link, OGRE config files (`tests/test_v1123.py`)
* The v1.1.21 lessons from AMC, GNOME Notes and the apps still failing after v1.1.20: Perl data paths and the doc dirs they name, the `sensible-browser` fallback, window classes for GTK 4 and SDL apps, `$APPDIR`-aware games, `/etc` file links (`tests/test_v1121.py`)
* The v1.1.17 lessons from the first try of v1.1.16 on a third set of 90 new apps: `wrap_bins` patterns, `realpath` in Python paths, Tcl `pkgIndex.tcl`, ctypes host libraries, `sh -c` Exec lines, recommends of packages without Depends, UTF-16 binpatch (`tests/test_v1117.py`)
* The v1.1.16 lessons from the first try of v1.1.15 on 90 new apps: JNI dirs, `/etc/xdg`, aspell and Tesseract data, Tcl modules, Perl diagnostics, `usr/bin/share` under `loader_in_bin`, `prefix=/usr` launchers, `gweather-locations` (`tests/test_v1116.py`)
* The v1.1.15 lessons from 90 fresh apps on trixie: Java runtime, jar manifests and executable jars, Python `/usr` paths and `find_library`, GStreamer for gi apps, `.desktop` repairs, linked doc files, `TCLLIBPATH`, static programs, Qt5 SVG, the QtWebEngine data dir and `--clean-deb-cache` (`tests/test_v1115.py`)
* The v1.1.14 lessons from 30 random resolute and forky apps on trixie: the Java runtime and java-wrappers, Qt5 `qt.conf` next to the loader, gjs modules without `#!`, `.desktop` booleans, sibling program paths in `--draft`, OpenMW's config and the DTK style plugin (`tests/test_v1114.py`)
* The v1.1.11 leftovers: the `[session]` exclude section, `/usr/local` and polkit agent paths kept by the binpatch, the polkit draft warning, portable AppImage file names (`tests/test_v1111.py`)
* The v1.1.10 lessons from 30 more hard Anylinux apps: the main package's `.desktop` file first (Extension Manager), `Qml2Imports` for Qt5 next to Qt6 (KTouch), Python constants in pruned doc files skipped (Hatari), error-dialog and QML-error smoke warnings, `startup_wm_class` from the `Exec=` program (`tests/test_v1110.py`)
* The v1.1.9 lessons from 30 fresh random trixie apps: shell scripts relocated through `${_pydeb2ai_usr}` and the stable `PYDEB2AI_USR` link (Fritzing), `GNUSTEP_CONFIG_FILE` (TextEdit.app), `--draft` warnings for `/etc` config and `/var/games` (Srain, Slash'EM) (`tests/test_v119.py`)
* The whole build pipeline end to end, offline (`tests/test_pipeline.py`): a synthetic `.deb` built with `dpkg-deb` goes through `cli.main()` with only the final packaging tool mocked, checking step order and the finished AppDir (AppRun, `prune_docs`, `binpatch_files`, `wrap_bins`, `script:`/`post_script:`), clean rebuilds, `--dry-run`, failing scripts and invalid recipes
