# Changelog

User-facing release notes. The detailed, release-by-release engineering log
(what changed, why, and how it was checked) is [`ai_log.md`](ai_log.md).

## 1.1.25 (2026-12-31)

Fixes from the first try of v1.1.24 on 270 new apps (three sets of 90, with Ubuntu 26.10 "stonking" in place of resolute).

### Fixed
* GNUstep apps find their own bundle and are named after themselves instead of the bundled loader (Gomoku, SimpleAgenda, the GNUstep examples): the build puts a copy of the loader, named after the app, inside each `.app` folder.
* Shell and Tcl scripts find the app's own `/etc` files and its `/usr` data inside the AppImage (GNUmed, OpenRefine, Magic's toolbar, pfm's config and translations).
* Libraries in a folder that a program names by absolute RUNPATH are found (MusE's modules), drafts find runtime libraries whose Debian package name differs from the library's (MeshLab: libmuparser2v5, libqhull-r8.0), and Java apps that use Debian's JNA work on hosts without it (Xperia Flashtool).
* Programs that start a bundled tool after changing folder find it (VYM's zip and unzip).
* Python format strings such as `"/usr/share/icons/%s"` are relocated when the folder is bundled (Inkcut).
* Drafts keep programs that name their own doc folder (xyscan), and Simutrans gets its data folder. A bundled `dpkg-architecture` called by a launcher is replaced by its answer (GEOTRANS).
* `.desktop` files with unregistered categories (kgames) or action groups that `Actions=` doesn't list (McStas) pass validation.

## 1.1.24 (2026-12-31)

Fixes and docs for the release after v1.1.23.

### Fixed
* Files a program creates from a relative name no longer land inside the AppImage when its AppRun changes into `usr/`: the file after `-o`, `--output`, `--outfile`, `--output-file` or `-f name.ext` is kept in your folder.
* gnuplot and HTMLDOC drafts use the programs' own variables instead of relocation, as the verified recipes do: `set output "x.png"` in gnuplot and `htmldoc -f a.pdf a.html` write to your folder again (trixie and forky drafts).

### Added
* `data/extras`: optional packages, excludes and variables that `--draft` adds for known apps, taken from the finished recipes (Brasero's burning tools, Dia's shapes, Font Manager's online catalog, GhostWriter's export tools, Kdenlive's effects, Sigil's dictionary, Xsane's OCR, ...). Same commented text format as the exclude lists.
* 12 Ubuntu 26.10 "stonking" recipes in `verified_yml/stonking_on_trixy/`, copies of the 12 resolute recipes (Audacity, Blender, darktable, Foliate, GIMP, gThumb, Inkscape, Kate, Kdenlive, Krita, OBS Studio, Shotcut). OBS Studio was checked on a trixie desktop (recording with VAAPI); the other 11 were tested in a trixie sandbox only and are not yet verified. Kate, OBS Studio, GIMP and Inkscape name their patched files with a wildcard instead of an exact version, and Shotcut sets `SHOTCUT_WATCHDOG=1`.
* `tested-apps.md`: the 1,116 apps tried with plain drafts during development, with each app's distro and latest result. They are not verified recipes.
* A reading guide to the modules at the top of `src/pydeb2ai/__init__.py`, and comments in the X11 client and the signature check.

### Docs
* README, manual, beginner guide and the engineering log checked against the code: the upstream `AppRun` binary (unused since v1.1.6) and GIMP's draft caveat (fixed since v1.1.23) were still described as current.

## 1.1.23 (2026-12-31)

Fixes from the first try of v1.1.22 on 270 new apps (three sets of 90).

### Fixed
* More `.desktop` files pass validation: action groups with `Terminal=` (Aladin), a single-quoted `Exec=` (Cycle), `pkexec env ...` in `Exec=` (KSystemLog), a localized key without its base key (Glob2), no `Type=` (TetraProc), a relative `Icon=` path (Lomiri Radio).
* Shell launchers anywhere in the AppImage find its programs and data (Nexuiz, WordNet, Display Dhammapada), and Java launchers that look at `/etc/alternatives/java` find the bundled runtime (JFractionLab).
* Python game launchers in `usr/games` keep working after the game changes folder (pyRacerz, SolarWolf), and Python finds the app's own translations and font files (Loook, pyRacerz).
* Programs that build their data path from a bare `/usr` find their data (GtkCrypto, Powermanga), and so do programs with wide-string paths (Einstein) and with their own path stored as code (Glob2).
* `prune_docs` keeps a doc folder the program checks for (massXpert 3).
* Drafts add a Doom engine's free game data (Chocolate Doom) and keep the Qt version a Python app's package uses (Krop).
* Programs in `usr/lib/<app>/` under `loader_in_bin` find their data (Notepadqq), and OGRE games load their plugins and resources (Funguloids).

## 1.1.22 (2026-12-30)

Fixes from the seventh set of 90 new apps (first try of v1.1.21).

### Fixed
* `.desktop` files with `Type=application` or a misplaced `DBusActivatable=` no longer stop the build (GearHead 2, MystiQ).
* Programs whose real name ends in `.bin` run with the bundled libraries (Kodi: "libbluray.so.3: cannot open shared object file").
* Kodi drafts set `KODI_BIN_HOME`, so Kodi finds `kodi-xrandr` and its SSE4 library ("kodi-xrandr: not found").
* AppImages with only scripts, jars and data build, and drafts add a Java runtime when the app's launchers need one (PixelMed).
* SDL games that find their data next to their own program get `loader_in_bin` (Blupimania, Planet Blupi: "Game not correctly installed").
* `.desktop` `Exec=` arguments naming `/usr` files point into the AppImage (Drascula).
* Apps started through `qmlscene` find Qt and their QML modules (2FA Manager).
* `/usr` paths stored as wide (UTF-32) strings are relocated (QuteMol: "Failed to load image").
* Games that change into their data dir find it again (Asylum), and config files a relocated program reads have their `/usr` paths relocated (projectM: "Playlist File Error").

## 1.1.21 (2026-12-30)

Lessons from Auto Multiple Choice and GNOME Notes on Simone's trixie machine, and from the apps of the sixth set of 90 that still failed after v1.1.20.

### Fixed
* Perl apps find their own data dirs in the AppImage, and `prune_docs` keeps the help pages their code opens (Auto Multiple Choice: "File not found" for its help).
* Help and web links open `$BROWSER`, else the desktop's default browser, when the AppImage bundles Debian's `sensible-browser` and the host has no `x-www-browser` (Auto Multiple Choice).
* Programs that read `$APPDIR` themselves are no longer relocated, and Debian's `usr/share/games` data is linked where they look (X-Moto: "Package xmoto.bin not found", Mana: crash at start).
* Links to the app's own `/etc` files point into the AppImage (Filius: NullPointerException at start).
* Drafts add the GObject typelibs that Perl code asks for, also in the app's data packages (Auto Multiple Choice: "Please install libnotify" at every start).

### Changed
* Drafts of GTK 4 apps set `startup_wm_class:` to the app ID, so docks keep the icon (GNOME Notes: `org.gnome.Notes`, not `bijiben`).
* SDL games under `bundle_libc` get a window class for docks instead of `ld-linux-x86-64.so.2` (FreedroidRPG and about 20 other games).

## 1.1.20 (2026-12-30)

Lessons from the first try of v1.1.19 on a sixth set of 90 new apps (30 hard resolute, 30 hard forky, 30 random) built from plain drafts on Debian trixie.

### Fixed
* Python apps whose paths are written in triple quotes find their modules (IDJC).
* Python scripts that another bundled program starts by its path use the AppImage's Python (system-config-printer: "Failed to import encodings module").
* Perl apps that re-run perl for their parts start under `bundle_libc` (Auto Multiple Choice: "invalid ELF header").
* Apps with a `/` in their name build (HelpMan).

## 1.1.19 (2026-12-29)

Lessons from the first try of v1.1.18 on a fifth set of 90 new apps (30 hard resolute, 30 hard forky, 30 random) built from plain drafts on Debian trixie.

### Fixed
* The draft picks the app's own `.desktop` file when its name has a version number (KMail started KTNEF).
* A `.desktop` file that lists an action without its section builds (Kylin Burner).
* Shell launchers that run other bundled launchers, and launchers that run `/usr/bin/java`, use the AppImage's programs (DavMail).
* Libraries that name bundled plugin folders find them under `bundle_libc` too (Image Analyzer).
* Programs find their own config folder in `/etc` when only the AppImage has it (Amphetamine).
* Apps whose libraries recommend their own plugins get them (Kontact's empty summary page).
* Apps that need bundled D-Bus services start them (GNOME Notes with evolution-data-server, GNOME Terminal with its own server).
* Endless Sky finds its data.

## 1.1.18 (2026-12-29)

Lessons from the first try of v1.1.17 on a fourth set of 90 new apps (30 hard resolute, 30 hard forky, 30 random) built from plain drafts on Debian trixie.

### Fixed
* Python apps find their data in more cases: raw strings (eric), a bare `/usr/share` data root (Hamster), a path built from `"/", "usr", "share"` (Bookletimposer), and launcher scripts in `usr/bin` (Video Downloader).
* Shell launchers that a `usr/bin` link or a `.desktop` file points to outside the bin folders find the AppImage's Python and data (Kupfer, Fracatux).
* Tcl scripts that restart themselves with `wish` start (tkrev).
* Games that change into their own folder find their data (Lugaru), and games that know about AppImages themselves are left as they are (FreedroidRPG).

## 1.1.17 (2026-12-29)

Lessons from the first try of v1.1.16 on a third set of 90 new apps (30 hard resolute, 30 hard forky, 30 random) built from plain drafts on Debian trixie.

### Fixed
* A `wrap_bins:` pattern over a program's directory no longer wraps the shared libraries in it (KLayout: "invalid ELF header").
* Python apps started through a link find their data (Ghextris).
* Tcl/Tk apps load Tk from the AppImage (Scid: "couldn't load file /usr/lib/.../libtk8.6.so").
* Qt apps whose paths are stored as UTF-16 find their bundled files (Lomiri Clock, Lomiri Music).
* A `.desktop` file whose `Exec=` runs `sh -c '...'` with variable assignments builds (Netgen).
* Packages that depend on nothing and get their program from what they recommend build (FreeDM).

### Added
* The build report names excluded libraries that Python modules open with ctypes among those the host must provide (SC Controller: `libusb-1.0-0`).

## 1.1.16 (2026-12-28)

Lessons from the first try of v1.1.15 on 90 new apps (30 hard resolute, 30 hard forky, 30 random) built from plain drafts on Debian trixie.

### Fixed
* Java apps find their bundled JNI libraries (Jameica: "Could not load SWT library").
* Tcl 8.6 apps find Tcl's own modules such as msgcat (SAOImage DS9).
* Apps find bundled data that libraries look for at compiled-in paths: aspell dictionaries (Lios), Tesseract's language data (Paperwork) and config in /etc/xdg (Luakit).
* aspell's dictionary word lists, which Debian builds at install time, are built during the build.
* Perl apps that `use diagnostics` start (Shutter).
* Apps under `loader_in_bin` that open their relocated data from their own program directory find it, and helpers they start from that directory run (Hedgewars' game engine).
* Shell launchers that build their paths from `prefix=/usr` are relocated (Coot).

### Added
* `--draft` adds `gweather-locations` for apps using libgweather 4, and AppRun also finds the database where trixie keeps it, `usr/lib/<triplet>/libgweather-4/Locations.bin` (PicPlanner), and notes zeitgeist among the D-Bus daemons that only the host can start (GNOME Activity Journal).

## 1.1.15 (2026-12-28)

Lessons from 90 fresh apps (30 hard Ubuntu resolute, 30 hard Debian forky, 30 random) built from plain drafts on Debian trixie.

### Fixed
* Java apps: java-wrappers pick the bundled Java runtime (JabRef, PLM), jar `Class-Path` entries that name `/usr/share/java` point inside the AppImage, and an executable `.jar` linked from `usr/bin` gets a launcher that runs it with `java -jar` (TerrainTool).
* Python apps find their data when a bundled module other than the app's own names a `/usr/share` or `/usr/lib` path (Gaupol, ASCII Draw, Mugshot), and a Python launcher that checks for `/usr/bin` no longer gets binpatched (Flowblade).
* Python `ctypes.util.find_library` finds the bundled libraries (Cine, Iotas).
* Python apps that use GStreamer only through GObject introspection get its playback plugins (Cozy, GNOME Music).
* Desktop files: only one main `.desktop` file is placed in the AppDir root (Calibre), an empty `Icon=` is dropped and unregistered `OnlyShowIn`/`NotShowIn` values are removed (Lomiri Gallery, Vimb).
* `prune_docs` keeps documentation files other files link to (Veusz examples), and dangling links to `/usr/share/common-licenses` get the host's file (PyChess).
* Tcl/Tk apps find their bundled Tcl packages through `TCLLIBPATH` (WaveSurfer).
* A statically linked program no longer gets `bundle_libc` (GearHead).
* Qt5 apps get the Qt SVG plugin, and QtWebEngine finds its bundled resources (OpenShot).

### Added
* `--clean-deb-cache` empties the shared `.deb` cache: it shows the cache's size and how much deleting frees, asks `[y/N]`, and deletes only its `.deb` files. `-y`/`--yes` skips the question.

### Docs
* README and manual give one `sudo apt install ...` command for every package pydeb2ai uses on trixie. The smoke test's `dbus-run-session` is in `dbus-daemon` (the docs said `dbus-bin`).

## 1.1.14 (2026-12-28)

Lessons from 30 random Ubuntu resolute and Debian forky apps built from plain drafts on Debian trixie.

### Fixed
* Java apps find the bundled Java runtime: `java` is linked into `usr/bin` (Jaxe), and Debian's java-wrappers look inside the AppImage (BaseX).
* Qt5 apps under `bundle_libc` load their bundled QML modules (Lomiri Audio Recorder showed an empty window).
* gjs apps whose entry module has no `#!` line load from the AppImage (GNOME Extensions).
* Desktop files with `StartupNotify=True` or other wrong-case booleans pass the desktop check (SPIM's build failed).
* Programs that start a helper of their own package by its full path find it (xvier).
* OpenMW and OpenMW-CS read their bundled /etc/openmw config.

### Added
* `--draft` adds the Deepin style plugin (dde-qt6integration) for DTK apps (Deepin Log Viewer crashed at start).

### Changed
* The smoke test writes the app's output to `<app>/smoke-test-<app>.log` instead of `smoke-test-output.log`.

## 1.1.13 (2026-12-28)

Lessons from 30 hard Debian forky apps built from plain drafts on Debian trixie.

### Fixed
* `#!/bin/sh` launchers start under `bundle_libc` (GPU-Viewer stopped with "invalid ELF header").
* Desktop files with `Implements=` pass the desktop check: the repair no longer adds a `;` there (Nextcloud's build failed).
* Apps whose `.desktop` file runs `gapplication launch` start from the AppImage, and gjs launchers load their resources from it (GNOME Maps).
* A bundled libgweather finds its location database inside the AppImage (GNOME Maps crashed when it looked up a place).

### Added
* `--draft` notes D-Bus daemons the app needs from the host, such as Evolution Data Server (GNOME Contacts).

## 1.1.12 (2026-12-27)

Lessons from 30 hard Ubuntu 26.04 (resolute) apps built from plain drafts on Debian trixie.

### Fixed
* Guile apps start: AppRun points Guile at its bundled modules (GnuCash aborted after
  its splash screen on a host without Guile).
* A bundled matplotlib finds its data and `matplotlibrc` inside the AppImage (Pitivi,
  Graphs: "Could not find matplotlibrc file").
* A bundled R finds its home inside the AppImage, so RKWard's R backend starts.
* libpeas finds its bundled plugin loaders (Liferea's Python plugins).

### Added
* `--draft` adds the GObject typelib packages the app asks for but its dependencies do
  not bring (Graphs needs `gir1.2-adw-1`, which Ubuntu's package forgets).
* `--draft` rewrites data paths in Python modules under `usr/lib/` too (Pitivi's
  `configure.py`).
* `--draft` sees Qt SQL driver names stored as UTF-16 and adds the driver (Kaidan).

## 1.1.11 (2026-12-27)

Small leftovers from the second hard-app round.

### Fixed
* The desktop session (`gnome-shell`, `gnome-session`) is left to the host: GNOME's
  Extension Manager went from 274 MB to 143 MB and works as before.
* `binpatch` keeps `/usr/local/...` and the paths of the host's polkit agents, which
  no AppImage has (Riseup VPN looked for them inside the AppImage).
* AppImage file names keep only portable characters: `MAME_Arcade_Emulator-...`
  instead of `MAME™_Arcade_Emulator-...`.

### Added
* `--draft` warns when the app's package installs polkit actions: its privileged
  helper only works when the host has the Debian package installed (Riseup VPN, KDE
  Partition Manager).

## 1.1.10 (2026-12-27)

Lessons from 30 more hard apps from the Anylinux-AppImages list, built from plain
drafts. With v1.1.9, 29 of the 30 built and 25 of the 29 that could be tested worked.
Hatari, KTouch and Extension Manager now work from a plain draft; Riseup VPN needs a
root helper installed on the host and cannot work as an AppImage.

### Fixed
* The build prefers the `.desktop` files of the recipe's first package. Extension
  Manager's bundle (it depends on gnome-shell) started GNOME Settings, whose shorter
  `org.gnome.Settings.desktop` won the ranking.
* A Qt5 app whose libraries pull in Qt6 finds its Qt5 QML modules: the Qt6 `qt.conf`
  now has `Qml2Imports`. KTouch showed only "has encountered a runtime error".
* `--draft` no longer writes a Python path rewrite for files under `usr/share/doc`,
  which `prune_docs: true` removes first. Hatari's draft failed to build.

### Added
* The smoke test warns when a window's title reads like an error and when the app
  prints a QML error, and notes a message-box-sized window. Before, an error dialog
  counted as the main window.
* `--draft` writes `startup_wm_class:` (the `Exec=` program's name) when the `.desktop`
  file has no `StartupWMClass=` and is named otherwise, which removes the most common
  smoke-test warning ("no window matches").

## 1.1.9 (2026-12-27)

Lessons from 30 fresh random trixie apps that pydeb2ai had never seen, built from
plain drafts. With v1.1.8, 29 of the 30 built (the last one has no program in
Debian) and 23 of the 27 that could be tested worked. Fritzing and TextEdit.app now
work; Srain and Slash'EM get a draft warning that says why they fail.

### Fixed
* Shell launcher scripts with `/usr` paths (`binpatch_files:` or `binpatch: true`) now
  find their files in the AppImage through a variable set from a stable link in
  `~/.cache/pydeb2ai/stable/`, instead of a `././` path that only works in AppRun's
  folder. Fritzing's launcher made broken links to its parts library and the app
  said "Unable to find parts git repository".
* GNUstep apps get `GNUSTEP_CONFIG_FILE`, a copy of the bundled `GNUstep.conf` that
  points into the AppImage. TextEdit.app stopped with "Unable to find backend back"
  on hosts without GNUstep.

### Added
* `--draft` warns when the app reads a config file its package ships in `/etc`
  (Srain's `/etc/srain/builtin.cfg`) or keeps state in `/var/games` (Slash'EM). The
  AppImage cannot redirect either, so such apps fail on hosts without the Debian
  package.

## 1.1.8 (2026-12-25)

Lessons from 30 difficult apps of the Anylinux-AppImages list (Python, GStreamer,
WebKit and Gecko, KDE and QML, plugins, launcher scripts), built from plain drafts
in trixie. With v1.1.7 all 30 built and 23 of the 29 that could be tested worked;
with v1.1.8 all 29 open their main window (the same apps, so this figure flatters;
Secrets needs the host's `libusb-1.0-0`, and KDE Connect still lacks its background
service).

### Fixed
* Native drafts of apps that use GStreamer without depending on a plugin package now
  bring the playback plugins. A bundled GStreamer never sees the system's plugins, so
  Lollypop quit at start.
* `--draft` relocates data paths written in the app's own Python modules (Secrets'
  `const.py`, Catfish's `defs.py`) and in launcher scripts outside `usr/bin` (Luanti's
  `usr/games/luanti` runs `/usr/libexec/luanti/luanti`).
* KDE Qt Quick apps get the `org.kde.desktop` style module that the KDE theme asks
  for. Haruna showed no window.
* qmmp finds its plugins (`QMMP_PLUGINS`); it quit with "no user interface found".
* The build no longer picks a `.desktop` file whose program the AppImage lacks. KDE
  Connect got its System Settings page.
* The smoke test warns when a GUI app quits by itself after a Python error or
  without showing a window, even with exit code 0. Lollypop and Secrets were only
  INFO lines.
* A mirror that is half-way through a sync no longer stops the build: an index
  that doesn't match the signed `InRelease` is fetched once more by its hash, as APT
  does.

## 1.1.7 (2026-12-24)

Lessons from 30 trixie apps picked at random and built from plain drafts. With v1.1.6,
24 built and 18 of the 28 that could be tested worked; with v1.1.7 all 30 build and 26
of the 28 work (the same apps, so this figure flatters).

### Fixed
* Apps whose `.desktop` file gives `Icon=` as an absolute path, or has no `Icon=` at
  all, no longer stop the build (6 of the 30). The icon is copied to where
  appimagetool looks for it, or a placeholder is written.
* A Qt5 app that gets Qt6 through one of its libraries is drafted as Qt5, and the
  build lists both plugin folders. k4dirstat stopped with "Could not find the Qt
  platform plugin xcb".
* Perl apps use the bundled Perl and its modules (`PERL5LIB`), and `--draft`
  relocates paths in the app's own Perl modules. Frozen Bubble now starts.
* `--draft` adds the plugins of an engine the app depends on when the app only
  recommends them (lxmusic's XMMS2 output plugin), and the build relocates bundled
  programs that other programs start by their `/usr/bin` path (`xmms2d`). lxmusic
  now starts.
* vifm opens in your folder, not inside the AppImage (`VIFM_APPDIR_ROOT`).

## 1.1.6 (2026-12-24)

Lessons from four more apps on the Anylinux-AppImages list (LMMS, Xiphos, Claws Mail,
Neovim), tried trixie on trixie from plain drafts.

### Fixed
* Native AppImages without `env:` or relocation ran the app inside the AppImage's
  `usr/` folder: `nvim notes.txt` opened an empty file there. Every native AppImage
  now gets pydeb2ai's own launcher, which keeps your folder.
* Native AppImages used the system's image loaders, so SVG icons were missing on a
  system without `librsvg2-common` (Xiphos). They now bring their own loader list.
* Relocation no longer rewrites commands the AppImage doesn't bundle (Claws Mail's
  "local sendmail" became `././/sbin/sendmail`).
* `--draft` doesn't relocate apps that find their own files, and sets their
  variables instead: Neovim, LMMS (`LMMS_PLUGIN_DIR`), GNU Octave (`OCTAVE_HOME`).
  LMMS' `-o song.wav` landed inside the AppImage before.
* The smoke test no longer warns that a terminal program (`Terminal=true`) shows
  no window.

### Added
* LMMS 1.2.2 and Neovim 0.10.4 recipes (`verified_yml/trixy_on_trixy/`, 99 verified
  recipes).

## 1.1.5 (2026-12-24)

Lessons from the next apps on the Anylinux-AppImages list (EasyEffects, GNU
Octave, Catfish, Kid3), tried trixie on trixie from plain drafts.

### Fixed
* EasyEffects opened with no effects: they are all LV2 plugins, which it only
  recommends. `--draft` now adds the recommended LV2 plugin packages of an app
  that uses lilv, and AppRun sets `LV2_PATH` to the bundled `usr/lib/lv2`.
* With the plugins bundled, EasyEffects crashed at start ("attempt to map
  invalid URI"): the automatic relocation of v1.1.3 had rewritten lilv's
  plugin path. LV2 dirs are now never relocated automatically, like driver dirs.
* GNU Octave's command line failed on hosts without `libGLU.so.1`: the package
  `libglu1-mesa` was left to the host, although GLU is a utility library on top
  of libGL, not a driver. It is now bundled.
* Libraries in a versioned private dir (Octave's
  `usr/lib/<triplet>/octave/9.4.0`) are now on the AppImage's library path, so
  Octave needs no relocation (which also made AppRun change into `usr/` and
  `save` write inside the AppImage).
* Octave's documentation viewer said "Maybe the Qt SQlite module is missing?":
  Qt Help keeps its index in SQLite. `--draft` now adds the Qt SQLite driver
  for apps that use Qt Help.

### Added
* GNU Octave 9.4 and Catfish 4.20 recipes (`verified_yml/trixy_on_trixy/`,
  96 verified recipes at that point). Octave sets `OCTAVE_HOME`; Catfish fixes the data path
  in its Python module with one `script:` line.
* EasyEffects 8.3 from forky on trixie (`verified_yml/forky_on_trixy/Easyeffects-forky.yml`,
  97 verified recipes): the plain draft plus the window class.

## 1.1.4 (2026-12-24)

Lessons from four apps on the Anylinux-AppImages list (Emacs, Wine, ImageMagick,
Ptyxis), tried trixie on trixie from plain drafts.

### Fixed
* ImageMagick could read no image format at all ("no decode delegate for this
  image format"): the build deleted every `*.la` file, and ImageMagick loads its
  format modules through them. `.la` files outside the library dirs are now
  kept, and set up so the bundled module is opened, not the host's.
* When the app's packages have several `.desktop` files and none is at the
  AppDir root, the one named after the app is used (`emacs.desktop` for
  `emacs-gtk`). Before, the first by name won, and the Emacs AppImage opened the
  mail composer. Entries hidden from menus (`NoDisplay=true`) come last.
* A `.desktop` file without `Categories=` (Wine's) no longer stops the build:
  the build adds `Categories=Utility;` and says so with a WARNING.
* `--draft` now relocates programs that build a helper's path from a bare
  `/usr/libexec` (Ptyxis stopped at start with "Failed to spawn ptyxis-agent"),
  or that name `/usr/libexec/<helper>` for a helper the package ships, and the
  app's helper scripts under `usr/lib` (Wine's `wineserver`).

### Added
* Emacs 30.1 recipe (`verified_yml/trixy_on_trixy/Emacs.yml`, 94 verified
  recipes): Emacs' own path variables instead of relocation, so all its
  packages load; native compilation is turned off on hosts without the C
  toolchain files it needs.

## 1.1.3 (2026-12-24)

### Fixed
* `.desktop` files whose program is quoted (GSmartControl's
  `Exec="/usr/bin/gsmartcontrol-root"`) no longer stop the build with "contains
  a quote which is not closed".
* `Exec=sh -c "wesnoth-1.18 >/dev/null 2>&1"` is now `Exec=wesnoth-1.18`:
  Wesnoth quit at once with exit code 127.
* Programs in `usr/games` (Wesnoth) are found by native recipes' AppRun.
* Absolute links to files the AppImage has (Wesnoth's fonts) now point inside
  the AppImage instead of at the host.
* GParted and GSmartControl ran the host's program through `pkexec` (or
  nothing, where the app is not installed). The new `root_launcher:` key starts
  the bundled program as root: `pkexec` runs the AppImage itself as root.
  `--draft` writes the key for such apps.
* `--draft` no longer bundles NVIDIA's driver libraries (`libcuda1`,
  `libnvidia-encode1`, HandBrake): they must match the host's driver, so they
  are now in both exclude lists.
* `--draft` writes `binpatch_files:` for native recipes too, instead of
  `binpatch: true`. The whole-tree patch broke Stellarium's time zones and hung
  it on its splash screen, and made HandBrake's default "Save As" folder the
  AppImage's read-only `usr/`. Files that only name translations or docs are no
  longer relocated, and `usr/sbin`, `usr/games` and `usr/libexec` programs are
  checked as well.
* GTK 4 apps (HandBrake) abort without the host's `libgles2`; the build report's
  "Host must provide" line now names it.

### Added
* The build relocates, by itself, bundled libraries that read a bundled data
  dir the host lacks (Stellarium's `libindiclient` and `/usr/share/indi`), when
  the recipe already uses `binpatch_files:` (`auto_binpatch_files: false` turns
  it off).
* Seven trixie recipes from plain drafts (93 verified recipes): GParted,
  GSmartControl, HandBrake, SimpleScreenRecorder, Stellarium, Tux Paint and
  Wesnoth. SimpleScreenRecorder needs the host's `libjack`.

## 1.1.2 (2026-12-24)

### Fixed
* Command-line programs without a `.desktop` file (gnuplot, genius) no longer stop
  the build with "No .desktop file found in AppDir": the build writes a
  launcher with `Terminal=true` and a generic placeholder icon.
* Commands that Debian makes with `update-alternatives` are now in the
  AppImage: gnuplot's `usr/bin/gnuplot` (a link to `gnuplot-qt`) and its
  help file link were missing, because package scripts never run in an
  AppDir. The build now reads them from the packages.
* A `.desktop` file whose icon is missing gets the placeholder icon (with a
  warning) instead of stopping in `appimagetool`.
* Version numbers with a numbered repack marker: gnuplot `6.0.2+dfsg1` was
  named `6.0.21`, now `6.0.2` (Shotcut's `26.1.30+ds` is now `26.1.30`).

### Added
* `verified_yml/trixy_on_trixy/Gnome-genius.yml`: the same tool in a GTK 3
  window.
* `verified_yml/trixy_on_trixy/Genius.yml`: the Genius Mathematics Tool
  on the command line. `load file.gel` at its prompt needs a full path.
* `verified_yml/trixy_on_trixy/Gnuplot.yml` (86 verified recipes), with
  the Qt, wxWidgets and X11 plot windows working. It uses gnuplot's own
  path variables instead of `binpatch`, so file names typed at the gnuplot
  prompt stay relative to your own directory.
* `--draft` notes when a package has no `.desktop` file, and warns that
  `binpatch` makes such a program work in the AppImage's `usr/`.

## 1.1.1 (2026-12-23)

### Fixed
* Apps whose only icon is an XPM (Links2's `usr/share/pixmaps/links2.xpm`)
  no longer stop the build in `appimagetool` with "links2{.png,.svg,.xpm}
  defined in desktop file but not found": the XPM becomes the AppImage icon
  (as a PNG when ImageMagick is installed). An icon that is missing
  altogether is now a warning before packaging.
* HTTPS in apps with a bundled OpenSSL: Links2 said "doesn't have a valid
  certificate" for every site, because the bundle had no `usr/lib/ssl`
  (only Debian's `openssl` package makes it). The build now links it to the
  system's `/etc/ssl` whenever OpenSSL is bundled.
* A failing `appimagetool` or `uruntime` shows its last 6 output lines
  instead of all of them (they are all in the debug log), and the `FAILED`
  line says why. The Links2 failure had shown 153 "warnings" with the cause
  hidden among them.

### Added
* `verified_yml/trixy_on_trixy/Links2.yml` (83 verified recipes).

## 1.1.0 (2026-12-23)

The first tagged release of `pydeb2ai`. Versions 1.0.1 to 1.0.65 were
development snapshots shared as ZIP files; 1.1.0 collects all of them, plus
two small fixes that the first run of the tests on GitHub found.

### What pydeb2ai does
`pydeb2ai` turns Debian and Ubuntu packages, described by a short YAML
recipe, into portable Type 2 AppImages. It is a Python rewrite of
`pkg2appimage` that runs on the Python 3.9+ standard library alone and
still reads `pkg2appimage` recipes.

### Highlights
* **Newer apps on an older system:** `bundle_libc: true` ships the app's own
  glibc and loader, so Ubuntu 26.04 and Debian forky builds of GIMP, Krita,
  Kdenlive, Blender, Inkscape, OBS Studio, Audacity, Shotcut, darktable and
  more run on Debian 13 trixie.
* **Host check:** the build compares what the bundle needs with what the
  building machine has, and bundles libraries the host has too old or lacks,
  so cross-release recipes need no hand-written override lists.
* **`--draft PKG`:** writes a starting recipe from a package name: toolkit,
  plug-ins, helper programs, `dlopen()` libraries, Qt and Python details.
* **Smoke test after every build:** starts the app on a private Xvfb display,
  reports loader errors, host libraries the bundle relies on, whether a window
  appeared and whether its class matches the `.desktop` file, and saves a
  screenshot.
* **Verified downloads:** signed `InRelease` files checked with the host's
  `sqv` or `gpgv`, every `Packages` index and `.deb` checked by SHA256, and
  `appimagetool`, the AppImage runtime and `uruntime` pinned by SHA256.
* **Bundle manifest and `--outdated`:** each AppImage records its recipe and
  every bundled package; `pydeb2ai --outdated out/` lists the AppImages that
  have package updates.
* **Faster batches:** parallel downloads, a `.deb` cache shared by all
  recipes, several recipes per run with a summary table, and `--lint` to
  check recipes without building.
* **82 verified recipes** in `verified_yml/`: native trixie and forky apps,
  forky-on-trixie, and Ubuntu 26.04 (resolute) on trixie.

### Documentation
* [`README.md`](README.md): features and quick start.
* [`manual.md`](manual.md): the full user guide and recipe reference.
* [`appimage-basics.md`](appimage-basics.md): a beginner's guide to how
  AppImages work and why `pydeb2ai` does what it does.
* [`examples/example.yml`](examples/example.yml): a commented recipe template.

### New in 1.1.0
* GitHub runs the test suite on every pull request, on Python 3.9 and 3.13.
* A test keeps the version number the same in the code, `manual.md`,
  `ai_log.md` and this file.
* AppRun picks the bundled loader's real file before a symlink to it. Which
  one it found first depended on the file system, so a `usr/bin` or `lib64`
  link could win on one machine and not on another.
* The smoke test no longer reports an early quit when the launcher starts a
  daemon with `setsid` and exits at once: it looks again for half a second
  before calling it a quit.

### Requirements
* Debian 13 trixie (tested) or newer, x86_64; Python 3.9 or newer.
* `dpkg-deb` (or `ar` + `tar` + `zstd`) and `desktop-file-validate`.
* Optional: `xvfb` and `dbus` for the smoke test, `sqv` or `gpgv` for the
  signature check (both present on a normal Debian install).

### Known limits
* The trixie QGIS, Pdfbooklet, Weasis and Zoom recipes have not been rebuilt
  on a real trixie host since 1.0.50; the last three need your own `.deb`.
* Graphics drivers, JACK and PipeWire client libraries always come from the
  host. Ubuntu sources are only signature-checked when `ubuntu-keyring` is
  installed.
