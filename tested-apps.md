# Apps tested so far (not verified)

This is the list of every Debian and Ubuntu app that pydeb2ai's plain `--draft` has been tried on
during development (December 2026), with the latest known result. None of these has a finished
recipe in `verified_yml/`, so none is *verified*: a result here means it was seen in a test
container, not that the app was used for real work. The few marked "checked by the maintainer
on trixie" were also started from a plain draft on a real Debian trixie desktop.

Use it to see whether an app you want is known to work as a plain draft, or what stopped it.
To turn one into a verified recipe: draft it, build it, use it for a while on your own machine,
then add the recipe to `verified_yml/` (see the manual).

## How the apps were tested

- Every app was a plain `pydeb2ai --draft PKG --dist trixie|resolute|forky`, built with no hand
  edits in a clean Debian trixie container. The finished AppImage was started for about 25 s on a
  bare trixie desktop (Xvfb + openbox, only the packages the build report says the host must
  provide), and a screenshot was taken.
- Apps that showed no usable window were also installed with apt on their own distro (Ubuntu
  resolute or Debian forky) and started the same way, to tell distro bugs from pydeb2ai bugs.
- After most rounds, fixes went into pydeb2ai and the same apps were built again. The result
  below is the latest one recorded: the rerun's when there was one, otherwise the first try's.
- *Distro* is where the packages come from. The host was always trixie.

## What the results mean

| Result | Meaning |
|---|---|
| works | The AppImage built and showed the app's main window (or, for a terminal program, ran). |
| works, with a flaw / works, limited | It starts, with the problem named in the notes. |
| broken | pydeb2ai's AppImage fails although the app works on its own distro. The notes give the cause when it was found. |
| not counted | The app fails the same way on its own distro (a distro bug), so it says nothing about pydeb2ai. |
| not tested | The test desktop can't judge it: it needs sound, JACK, a device, root, the system bus, game data, or is a tray-only or terminal app. |

Where a round recorded a group result but not each app's, the notes say so instead of guessing.

## Summary

1116 apps: 126 from trixie, 495 from resolute, 495 from forky.

| Result | Apps |
|---|---|
| works | 897 |
| works, with a flaw | 4 |
| works, limited | 1 |
| broken | 32 |
| not counted | 105 |
| not tested | 77 |

Checked by the maintainer on a real trixie desktop: 17 (auto-multiple-choice, cozy, deepin-log-viewer, fritzing, gnome-maps, gnucash, gpu-viewer, hedgewars, jabref, jaxe, klayout, lios, nexuiz, notepadqq, pitivi, scid, xmoto).

## Test rounds

| Round | Date | pydeb2ai | Apps |
|---|---|---|---|
| 00 Anylinux four-app rounds | 2026-12-24 | v1.1.3-v1.1.5 | 6: trixie apps from the Anylinux-AppImages list, four at a time |
| 01 Random 30 | 2026-12-24 | v1.1.6 | 30: 30 random trixie apps |
| 02 Random 30 (2) | 2026-12-27 | v1.1.8 | 30: 30 fresh random trixie apps |
| 03 Hard Anylinux 30 | 2026-12-24 | v1.1.7 | 30: 30 hard apps from the Anylinux-AppImages list |
| 04 Hard Anylinux 30 (2) | 2026-12-27 | v1.1.9 | 30: 30 more hard Anylinux apps |
| 05 Hard resolute 30 | 2026-12-27 | v1.1.11 | 30: 30 hard Ubuntu resolute apps |
| 06 Hard forky 30 | 2026-12-28 | v1.1.12 | 30: 30 hard Debian forky apps |
| 07 Random 30 (resolute + forky) | 2026-12-28 | v1.1.13 | 30: 15 random resolute + 15 random forky |
| 08 First try 90 (1) | 2026-12-28 | v1.1.14 | 90: 30 hard resolute, 30 hard forky, 30 random |
| 09 First try 90 (2) | 2026-12-28 | v1.1.15 | 90: same split |
| 10 First try 90 (3) | 2026-12-29 | v1.1.16 | 90: same split |
| 11 First try 90 (4) | 2026-12-29 | v1.1.17 | 90: same split |
| 12 First try 90 (5) | 2026-12-29 | v1.1.18 | 90: same split |
| 13 First try 90 (6) | 2026-12-29 | v1.1.19 | 90: same split |
| 14 First try 90 (7) | 2026-12-30 | v1.1.21 | 90: same split |
| 15 First try 270, set 1 | 2026-12-30 | v1.1.22 | 90: same split |
| 16 First try 270, set 2 | 2026-12-30 | v1.1.22 | 90: same split |
| 17 First try 270, set 3 | 2026-12-30 | v1.1.22 | 90: same split |

## Debian trixie

| App (package) | Result | Notes | Round |
|---|---|---|---|
| 0ad | works | v1.1.6 first try | 01 |
| a7xpg | works | v1.1.6 first try | 01 |
| amarok | works | v1.1.9 first try | 04 |
| aoflagger | works | v1.1.6 first try | 01 |
| audacious | works | v1.1.7 first try | 03 |
| bibletime | works | v1.1.7 first try | 03 |
| bossa | works | v1.1.8 first try | 02 |
| cdogs-sdl | works | v1.1.8 first try | 02 |
| clapper | works | v1.1.7 first try | 03 |
| claws-mail | works | v1.1.5 first try; sendmail relocation fixed in v1.1.6; plugins are separate packages the draft doesn't add | 00 |
| clementine | works | v1.1.9 first try | 04 |
| connectagram | works | v1.1.8 first try | 02 |
| copyq | works | v1.1.9 first try | 04 |
| cpu-x | works | v1.1.8 first try | 02 |
| dolphin-emu | works | v1.1.7 first try | 03 |
| dosbox-x | works | v1.1.9 first try | 04 |
| easytag | works | v1.1.6 first try | 01 |
| epiphany-browser | works | v1.1.7 first try | 03 |
| firefox-esr | works | v1.1.7 first try | 03 |
| five-or-more | works | v1.1.6 first try | 01 |
| flamp | works | v1.1.6 first try | 01 |
| fracplanet | works | v1.1.8 first try | 02 |
| freeciv-client-sdl | works | v1.1.8 first try | 02 |
| frescobaldi | works | v1.1.6 first try | 01 |
| fritzing | works | fixed in v1.1.9; checked by the maintainer on trixie 2026-12-27 | 02 |
| frozen-bubble | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| gdmap | works | v1.1.8 first try | 02 |
| gimagereader | works, with a flaw | no OCR languages, same as the Debian package | 03 |
| gnome-breakout | works | v1.1.6 first try | 01 |
| gnome-calculator | works | v1.1.8 first try | 02 |
| gnome-shell-extension-manager | works | fixed in v1.1.10 (first try v1.1.9 failed) | 04 |
| gnome-system-monitor | works | v1.1.9 first try | 04 |
| gnome-tetravex | works | v1.1.6 first try | 01 |
| gnome-text-editor | works | v1.1.9 first try | 04 |
| gnome-video-trimmer | works | v1.1.6 first try | 01 |
| gnote | works | v1.1.8 first try | 02 |
| gnurobbo | works | v1.1.6 first try | 01 |
| godot3 | works | v1.1.9 first try | 04 |
| goldendict-ng | works | v1.1.7 first try | 03 |
| gpodder | works | v1.1.7 first try | 03 |
| gwenview | works | v1.1.9 first try | 04 |
| haruna | works | fixed in v1.1.8 (first try v1.1.7 broken) | 03 |
| hatari | works | fixed in v1.1.10 (first try v1.1.9 failed) | 04 |
| htop | works | v1.1.8 first try | 02 |
| imagemagick | works | fixed in v1.1.4 (first try v1.1.3 read no image format); the command-line tools can't be reached from the AppImage | 00 |
| itinerary | works | v1.1.8 first try | 02 |
| k4dirstat | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| kaffeine | works | v1.1.9 first try | 04 |
| kblackbox | works | v1.1.8 first try | 02 |
| kdeconnect | works, limited | fixed .desktop pick in v1.1.8; its kdeconnectd daemon still can't start by D-Bus activation | 03 |
| keepassxc-full | works | v1.1.9 first try | 04 |
| kicad | works | v1.1.7 first try | 03 |
| kid3 | works | v1.1.4 first try | 00 |
| kstars | works, with a flaw | INDI drivers not found (indi-bin is only a Recommends) | 03 |
| ktorrent | works | v1.1.9 first try | 04 |
| ktouch | works | fixed in v1.1.10 (first try v1.1.9 failed) | 04 |
| librecad | works | v1.1.9 first try | 04 |
| littlewizard | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| lollypop | works | fixed in v1.1.8 (first try v1.1.7 broken) | 03 |
| luanti | works | fixed in v1.1.8 (first try v1.1.7 broken) | 03 |
| lxmusic | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| mame | not tested | no ROMs; the Debian package also segfaults in the headless test | 04 |
| marble-maps | works | v1.1.8 first try | 02 |
| mgba-qt | works | v1.1.9 first try | 04 |
| mixxx | works | v1.1.9 first try | 04 |
| monsterz | not counted | crashes in Debian trixie itself (numpy OverflowError) | 01 |
| mousai | works | v1.1.9 first try | 04 |
| mpv | works | v1.1.7 first try | 03 |
| mtpaint | works | v1.1.8 first try | 02 |
| musescore | works | v1.1.6 first try | 01 |
| neochat | works | v1.1.9 first try | 04 |
| occt-draw | not counted | empty in Debian (link to a file no package ships) | 02 |
| opencpn | works | v1.1.6 first try | 01 |
| openscad | works | v1.1.7 first try | 03 |
| partitionmanager | works | v1.1.9 first try | 04 |
| pekka-kana-2 | not counted | the Debian package segfaults the same way | 02 |
| prusa-slicer | works | v1.1.9 first try | 04 |
| pstoedit-gui | works | v1.1.8 first try | 02 |
| ptyxis | works, with a flaw | fixed in v1.1.4 (first try v1.1.3 crashed); the shell inside inherits the AppImage's environment | 00 |
| puddletag | works | v1.1.7 first try | 03 |
| qelectrotech | works | v1.1.9 first try | 04 |
| qmidinet | not tested | needs a running JACK server / ALSA sequencer | 01 |
| qmmp | works | fixed in v1.1.8 (first try v1.1.7 broken) | 03 |
| qtcreator | works | v1.1.7 first try | 03 |
| qterminal | works | v1.1.7 first try | 03 |
| qviaggiatreno | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| retroarch | works | v1.1.9 first try | 04 |
| riseup-vpn | broken | needs its bitmask-root helper and polkit rules on the host; not an AppImage candidate (v1.1.11 adds a polkit warning) | 04 |
| rosegarden | works | v1.1.6 first try | 01 |
| rrootage | works | v1.1.8 first try | 02 |
| sayonara | works | v1.1.9 first try | 04 |
| scummvm | works | v1.1.9 first try | 04 |
| secrets | works | fixed in v1.1.8 (first try v1.1.7 broken) | 03 |
| senpai | works | v1.1.6 first try | 01 |
| shotwell | works | v1.1.7 first try | 03 |
| slashem-sdl | broken | needs its /var/games state dir; v1.1.9 only added a draft warning | 02 |
| solaar | works | v1.1.7 first try | 03 |
| srain | broken | reads its builtin.cfg from the host's /etc; v1.1.9 only added a draft warning | 02 |
| starvoyager | works | v1.1.8 first try | 02 |
| stopmotion | works | v1.1.8 first try | 02 |
| strawberry | works | v1.1.7 first try | 03 |
| supertuxkart | works | v1.1.7 first try | 03 |
| survex-aven | works | v1.1.6 first try | 01 |
| syncthing-gtk | works | v1.1.9 first try | 04 |
| textedit.app | works | fixed in v1.1.9 (GNUstep config) | 02 |
| thunderbird | works | v1.1.7 first try | 03 |
| tokodon | works | v1.1.9 first try | 04 |
| ulcc | works | v1.1.6 first try | 01 |
| vifm | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| vite | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| vitetris | works | v1.1.8 first try | 02 |
| vokoscreen-ng | works | v1.1.9 first try | 04 |
| webcamoid | not counted | the Debian package fails with the same QML error | 03 |
| wine | broken | v1.1.4 builds it, but Debian's Wine is not relocatable (wineserver: failed to load l_intl.nls); 32-bit programs need wine32:i386 | 00 |
| wiredpanda | works | v1.1.8 first try | 02 |
| xastir | broken | v1.1.7: exits "Could not read Language file" (relocated data path) | 01 |
| xiphos | works | v1.1.5 first try; bundled SVG loaders since v1.1.6 | 00 |
| xournalpp | works | v1.1.7 first try | 03 |
| xskat | works | v1.1.6 first try | 01 |
| xsoldier | works | v1.1.8 first try | 02 |
| xtel | not tested | needs its xteld server/modem | 02 |
| xvile | works | v1.1.8 first try | 02 |
| yapet | works | fixed in v1.1.7 (first try v1.1.6 failed) | 01 |
| yudit | works | v1.1.8 first try | 02 |
| zathura | works | v1.1.7 first try | 03 |
| zita-dc1 | not tested | needs a running JACK server | 01 |

## Ubuntu resolute (26.04)

| App (package) | Result | Notes | Round |
|---|---|---|---|
| a2d | not tested | opens a web page, no browser | 17 |
| accerciser | not tested | needs the desktop's accessibility bus | 10 |
| accountwizard | not tested | needs a KDE host | 13 |
| affiche.app | works | v1.1.21 first try | 14 |
| aghermann | works, with a flaw | opened the AppImage's usr folder as its experiment directory (AppRun starts it in usr/) | 15 |
| alacarte | works | v1.1.17 first try | 11 |
| allure | works | v1.1.19 first try | 13 |
| alsa-scarlett-gui | works | v1.1.22 first try | 15 |
| alsa-tools-gui | not tested | needs an HDSP card | 14 |
| altos | not counted | double free on resolute too | 15 |
| amberol | works | v1.1.11 first try | 05 |
| android-file-transfer | not tested | needs USB | 15 |
| angelfish | works | v1.1.11 first try | 05 |
| antimicro | works | v1.1.21 first try | 14 |
| antimony | works | v1.1.21 first try | 14 |
| anymeal | works | v1.1.15 first try | 09 |
| apostrophe | not counted | no chardet on Ubuntu too | 08 |
| aranym | not counted | no EmuTOS ROM, same on resolute | 16 |
| ardentryst | not counted | same crash screen on resolute | 16 |
| arianna | works | v1.1.11 first try | 05 |
| armagetronad | not counted | segfault on resolute too | 17 |
| asc | broken | PhysFS ignores the relocated search path | 11 |
| ascii-draw | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| astroid | works | v1.1.17 first try | 11 |
| asylum | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| atomix | works | v1.1.18 first try | 12 |
| autokey-gtk | works | v1.1.16 first try | 10 |
| autorenamer | not counted | python3-gi missing on resolute | 11 |
| avogadro | works | v1.1.16 first try | 10 |
| ayatana-webmail | not tested | tray only | 12 |
| ballerburg | works | v1.1.15 first try | 09 |
| ballz | works | v1.1.16 first try | 10 |
| bambam | works | v1.1.22 first try | 16 |
| baobab | works | v1.1.16 first try | 10 |
| bcnc | works | v1.1.22 first try | 15 |
| bespokesynth | works | v1.1.22 first try | 15 |
| bibledit | works | v1.1.18 first try | 12 |
| biglybt | not counted | broken on Ubuntu too | 09 |
| bino | works | v1.1.15 first try | 09 |
| black-box | works | v1.1.19 first try | 13 |
| blanket | works | v1.1.19 first try | 13 |
| blobby | works | v1.1.18 first try | 12 |
| blobwars | works | v1.1.22 first try | 17 |
| blocks-of-the-undead | works | v1.1.22 first try | 15 |
| blupimania | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| bomber | works | v1.1.21 first try | 14 |
| bomberclone | works | v1.1.22 first try | 17 |
| boswars | works | v1.1.18 first try | 12 |
| btanks | works | v1.1.15 first try | 09 |
| calibre | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| calligra | not counted | QML modules missing on resolute | 11 |
| cambalache | works | v1.1.11 first try | 05 |
| camitk-actionstatemachine | works | v1.1.13 first try | 07 |
| caneda | works | v1.1.22 first try | 16 |
| cantata | works | v1.1.22 first try | 15 |
| carburetor | works | v1.1.18 first try | 12 |
| cashbox | works | v1.1.14 first try | 08 |
| castle-model-viewer | works | v1.1.19 first try | 13 |
| cataclysm-dda-sdl | not counted | same JSON error screen on resolute | 17 |
| caveexpress | works | v1.1.18 first try | 12 |
| cb2bib | works | v1.1.22 first try | 17 |
| cecilia | not counted | TypeError without an audio host, same on resolute | 17 |
| celluloid | works | v1.1.11 first try | 05 |
| chocolate-doom | works | fixed in v1.1.23 (first try v1.1.22 broken) | 15 |
| codfis | works | v1.1.22 first try | 15 |
| confclerk | works | v1.1.18 first try | 12 |
| controku | not counted | Ubuntu's package misses a Python module | 12 |
| coot | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| cozy | works | fixed in v1.1.15 (first try v1.1.14 broken); checked by the maintainer on trixie 2026-12-28 | 08 |
| criticalmass | not counted | exits with no window on resolute too | 17 |
| critterding | broken | binpatched font path, font not bundled there (fix not picked) | 10 |
| crow-translate | works | v1.1.14 first try | 08 |
| crrcsim | works | v1.1.21 first try | 14 |
| cura | works | v1.1.14 first try | 08 |
| cyclograph-qt5 | not counted | PyQt float error on Ubuntu too | 10 |
| d-spy | works | v1.1.18 first try | 12 |
| deepin-movie | not counted | segfaults on resolute too | 16 |
| diffuse | works | v1.1.17 first try | 11 |
| digikam | works | v1.1.14 first try | 08 |
| din | not tested | needs JACK | 12 |
| dino-im | works | v1.1.11 first try | 05 |
| displaycal | not counted | refuses Python 3.14 on Ubuntu too | 10 |
| domino-chain | works | v1.1.19 first try | 13 |
| dopewars | broken | needs /var/games/dopewars.sco, which only the package's postinst creates | 15 |
| drascula | not counted | since v1.1.22 shows the same drascula.dat version error as on Ubuntu | 14 |
| dreamchess | broken | changes to ~/.dreamchess, then its relative data path fails (not fixed in v1.1.21) | 13 |
| eartag | works | v1.1.14 first try | 08 |
| ebumeter | works | v1.1.13 first try | 07 |
| eiciel | works | v1.1.21 first try | 14 |
| einstein | works | fixed in v1.1.23 (first try v1.1.22 broken) | 17 |
| elisa | not counted | segfaults on Ubuntu too | 08 |
| endeavour | works | v1.1.15 first try | 09 |
| eric | works | fixed in v1.1.18; works on trixie although resolute's own package fails | 11 |
| euler | not counted | .desktop has no Exec= on resolute too | 17 |
| evince | works | v1.1.17 first try | 11 |
| exaile | works | v1.1.14 first try | 08 |
| excellent-bifurcation | works | v1.1.14 first try | 08 |
| f3d | works | v1.1.14 first try | 08 |
| falkon | works | v1.1.11 first try | 05 |
| fastqc | works | v1.1.17 first try | 11 |
| faustworks | works | v1.1.19 first try | 13 |
| ffado-mixer-qt4 | works | v1.1.22 first try; no FireWire device, same on its own distro | 16 |
| file-roller | works | v1.1.16 first try | 10 |
| filler | works | v1.1.16 first try | 10 |
| fityk | works | v1.1.22 first try | 15 |
| flent | works | v1.1.22 first try | 16 |
| flrig | not counted | broken on its own distro too | 10 |
| fluidsynth-dssi | not tested | needs JACK | 13 |
| font-downloader | works | v1.1.14 first try | 08 |
| fraqtive | works | v1.1.22 first try | 17 |
| freeciv-client-gtk3 | works | v1.1.19 first try | 13 |
| freeciv-client-gtk4 | works | v1.1.15 first try | 09 |
| freeciv-client-qt | works | v1.1.17 first try | 11 |
| freecol | works | v1.1.17 first try | 11 |
| freedroid | works | v1.1.21 first try | 14 |
| freedroidrpg | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| freeplane | works | v1.1.18 first try; its own bug-report dialog also shows on resolute | 12 |
| fretboard | works | v1.1.16 first try | 10 |
| frogr | works | v1.1.22 first try | 17 |
| garlic | works | v1.1.22 first try | 17 |
| gaupol | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| gcdemu | not tested | needs the CDEmu daemon | 12 |
| gearhead2-sdl | broken | builds since v1.1.22, then a FreePascal float error at start | 14 |
| geary | works | v1.1.13 first try | 07 |
| geophar | works | v1.1.22 first try | 15 |
| ghex | works | v1.1.16 first try | 10 |
| ghostty | works | v1.1.11 first try | 05 |
| giara | works | v1.1.16 first try | 10 |
| gitg | works | v1.1.13 first try | 07 |
| gjots2 | not counted | no distutils on resolute | 17 |
| gl-117 | works | v1.1.22 first try | 16 |
| gmastermind.app | works | v1.1.15 first try | 09 |
| gmsh | works | v1.1.22 first try | 15 |
| gnome-2048 | works | v1.1.18 first try | 12 |
| gnome-activity-journal | broken | needs the host's zeitgeist daemon (the draft says so) | 09 |
| gnome-authenticator | works | v1.1.14 first try; needs the desktop's keyring | 08 |
| gnome-boxes | works | v1.1.22 first try | 16 |
| gnome-builder | works | v1.1.11 first try | 05 |
| gnome-calendar | works | v1.1.14 first try | 08 |
| gnome-calls | works | v1.1.15 first try | 09 |
| gnome-characters | works | v1.1.15 first try | 09 |
| gnome-chess | works | v1.1.17 first try | 11 |
| gnome-feeds | works | v1.1.15 first try | 09 |
| gnome-font-viewer | works | v1.1.16 first try | 10 |
| gnome-music | works | fixed in v1.1.15 (first try v1.1.14 broken); needs the host's localsearch | 08 |
| gnome-nibbles | works | v1.1.16 first try | 10 |
| gnome-snapshot | works | v1.1.11 first try | 05 |
| gnome-sudoku | works | v1.1.18 first try | 12 |
| gnome-terminal | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| gnome-tour | works | v1.1.18 first try | 12 |
| gnome-weather | works | v1.1.17 first try | 11 |
| gnomint | works | v1.1.17 first try | 11 |
| gnubiff | works | v1.1.22 first try; preferences first, same on its own distro | 16 |
| gnucash | works | fixed in v1.1.12; checked by the maintainer on trixie 2026-12-28 | 05 |
| gnumeric | works | v1.1.15 first try | 09 |
| gnusim8085 | works | v1.1.15 first try | 09 |
| goodvibes | works | v1.1.16 first try | 10 |
| gpsbabel-gui | works | v1.1.21 first try | 14 |
| gpscorrelate-gui | works | v1.1.22 first try | 15 |
| gpxviewer | works | v1.1.17 first try | 11 |
| gradebook | works | v1.1.17 first try | 11 |
| graphs | works | fixed in v1.1.12 (first try v1.1.11 broken) | 05 |
| grig | works | v1.1.17 first try | 11 |
| gscan2pdf | works | v1.1.21 first try | 14 |
| gtetrinet | works | v1.1.17 first try | 11 |
| gtg | works | v1.1.14 first try; same "Fatal internal error" as on its own distro | 08 |
| gtk-meshtastic-client | works | v1.1.18 first try | 12 |
| gunroar | not counted | segfaults on resolute too | 16 |
| gvb | not counted | Gtk typelib not found on resolute too | 15 |
| gworldclock | works | v1.1.21 first try | 14 |
| hamster-time-tracker | broken | loads its UI since v1.1.18 but needs its org.gnome.Hamster D-Bus service | 11 |
| hannah | not tested | no sound device | 16 |
| hasciicam | not tested | needs a camera (same on its own distro in this test desktop) | 09 |
| hedgewars | works | fixed in v1.1.16 (first try v1.1.15 broken); checked by the maintainer on trixie 2026-12-28 | 09 |
| hplip-gui | not tested | needs the system bus | 14 |
| hugin | works | v1.1.22 first try | 16 |
| hydrapaper | works | v1.1.14 first try; needs an existing ~/.config | 08 |
| hyperrogue | works | v1.1.19 first try | 13 |
| icebreaker | not counted | segfaults on resolute | 15 |
| idjc | works | fixed in v1.1.20 (first try v1.1.19 broken) | 13 |
| igv | works | v1.1.21 first try | 14 |
| input-remapper-gtk | not counted | Ubuntu's package misses a Python module | 12 |
| invesalius | works | v1.1.17 first try | 11 |
| iotas | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| ironseed | works | v1.1.15 first try | 09 |
| jabref | works | fixed in v1.1.15 (first try v1.1.14 broken); checked by the maintainer on trixie 2026-12-28 | 08 |
| jack-mixer | not tested | JACK | 10 |
| jacktrip-gui | works | v1.1.16 first try | 10 |
| jalview | works | v1.1.22 first try; web service notice over the main window, same on its own distro | 16 |
| jameica | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| javamorph | works | v1.1.22 first try | 17 |
| jclic | works | v1.1.22 first try | 15 |
| jemboss | not counted | same Java float parse error | 16 |
| jftp | works | v1.1.17 first try | 11 |
| jigzo | works | v1.1.22 first try | 17 |
| jmeter | not counted | same Java module error | 16 |
| jmeters | not tested | needs a JACK server | 17 |
| jmol | works | v1.1.22 first try | 16 |
| js8call | works | v1.1.13 first try | 07 |
| jumpnbump | works | v1.1.15 first try | 09 |
| k3b | works | v1.1.17 first try | 11 |
| kaidan | works | fixed in v1.1.12 (first try v1.1.11 broken) | 05 |
| kalgebra | works | v1.1.16 first try | 10 |
| kalgebramobile | works | v1.1.15 first try | 09 |
| kamoso | works | v1.1.11 first try | 05 |
| kanagram | works | v1.1.19 first try | 13 |
| kasts | works | v1.1.14 first try | 08 |
| kbackup | works | v1.1.13 first try | 07 |
| kblocks | works | v1.1.22 first try | 16 |
| kbreakout | works | v1.1.16 first try | 10 |
| kchmviewer | works | v1.1.22 first try | 15 |
| kclock | works | v1.1.19 first try | 13 |
| kde-spectacle | works | v1.1.11 first try | 05 |
| kdebugsettings | works | v1.1.17 first try | 11 |
| keditbookmarks | works | v1.1.21 first try | 14 |
| ketm | works | v1.1.22 first try | 17 |
| keurocalc | works | v1.1.22 first try | 16 |
| keysmith | works | v1.1.19 first try | 13 |
| kfourinline | works | v1.1.22 first try | 16 |
| kgeotag | works | v1.1.22 first try | 16 |
| khangman | works | v1.1.18 first try | 12 |
| kig | works | v1.1.15 first try | 09 |
| kildclient | works | v1.1.22 first try | 16 |
| kile | works | v1.1.14 first try | 08 |
| kiten | works | v1.1.21 first try | 14 |
| klayout | works | fixed in v1.1.17 (first try v1.1.16 broken); checked by the maintainer on trixie 2026-12-29 | 10 |
| klickety | works | v1.1.18 first try | 12 |
| kmousetool | works | v1.1.21 first try | 14 |
| kmplot | works | v1.1.22 first try | 16 |
| kmymoney | works | v1.1.11 first try | 05 |
| knetwalk | works | v1.1.17 first try | 11 |
| knowthelist | works | v1.1.22 first try | 16 |
| kodi | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| kolf | works | v1.1.22 first try | 17 |
| kongress | works | v1.1.16 first try | 10 |
| konqueror | works | v1.1.13 first try | 07 |
| konsole | works | v1.1.21 first try | 14 |
| kontrast | not counted | org.kde.config missing on its own distro | 11 |
| kooha | works | v1.1.11 first try | 05 |
| korganizer | works | v1.1.16 first try | 10 |
| kraft | works | v1.1.15 first try | 09 |
| krank | not tested | needs sound | 13 |
| krdc | works | v1.1.18 first try | 12 |
| krename | works | v1.1.18 first try | 12 |
| krfb | works | v1.1.17 first try | 11 |
| krop | works | fixed in v1.1.23 (first try v1.1.22 broken) | 15 |
| krusader | works | v1.1.21 first try | 14 |
| kshutdown | works | v1.1.22 first try | 15 |
| ksystemlog | works | fixed in v1.1.23 (first try v1.1.22: build failed) | 16 |
| ktechlab | works | v1.1.14 first try | 08 |
| ktimetracker | works | v1.1.22 first try | 15 |
| kup-backup | not tested | a System Settings module (same on its own distro in this test desktop) | 09 |
| kvirc | works | v1.1.11 first try | 05 |
| kwalletmanager | works | v1.1.22 first try | 16 |
| kwave | works | v1.1.22 first try | 15 |
| kweather | not counted | org.kde.config QML missing on resolute too | 13 |
| kwordquiz | not counted | QML modules missing on resolute | 11 |
| kylin-burner | works | fixed in v1.1.19 (first try: build failed on Actions=) | 12 |
| laby | works | v1.1.15 first try | 09 |
| laserboy | not counted | "necessary directory is missing", same on resolute | 16 |
| lazpaint-qt5 | works | v1.1.21 first try | 14 |
| liferea | works | first try v1.1.11 ran without its Python plugins; libpeas fix in v1.1.12 | 05 |
| lightsoff | works | v1.1.19 first try | 13 |
| limesuite | works | v1.1.22 first try | 15 |
| linux-show-player | works | v1.1.22 first try | 16 |
| lomiri-docviewer-app | not counted | same empty window on resolute | 17 |
| lomiri-teleports-app | works | v1.1.16 first try | 10 |
| loupe | works | v1.1.11 first try | 05 |
| love | works | v1.1.16 first try | 10 |
| ltrsift | works | v1.1.22 first try | 17 |
| luakit | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| luminance-hdr | works | v1.1.21 first try | 14 |
| luola | works | v1.1.22 first try | 17 |
| lure-of-the-temptress | not counted | engine/data version mismatch, same on resolute | 14 |
| lybniz | works | v1.1.18 first try | 12 |
| mailnag | not tested | a daemon, no window | 13 |
| mantis-xray | works | v1.1.22 first try | 17 |
| manuskript | works | v1.1.17 first try | 11 |
| marble-behaim | works | v1.1.14 first try | 08 |
| marknote | works | v1.1.16 first try | 10 |
| massxpert3 | works | fixed in v1.1.23 (first try v1.1.22 broken) | 17 |
| mauve-aligner | not counted | readlink error in its launcher on resolute too | 11 |
| mcu8051ide | not counted | same img::png error | 16 |
| meld | works | v1.1.18 first try | 12 |
| merkuro | not counted | missing kirigami-addons QML module on Ubuntu too | 10 |
| metadata-cleaner | works | v1.1.18 first try | 12 |
| meterbridge | not tested | needs JACK | 15 |
| mikutter | not counted | same failure on resolute | 15 |
| minigalaxy | works | v1.1.14 first try | 08 |
| minuet | not counted | QML modules missing on resolute | 11 |
| mirage | works | v1.1.16 first try | 10 |
| mirrormagic | works | v1.1.22 first try | 15 |
| mkchromecast | not tested | tray only (same on its own distro in this test desktop) | 09 |
| mkvtoolnix-gui | works | v1.1.16 first try | 10 |
| mnemosyne | works | v1.1.16 first try | 10 |
| mobile-atlas-creator | works | v1.1.22 first try | 17 |
| mousam | works | v1.1.14 first try | 08 |
| mousepad | works | v1.1.22 first try | 17 |
| mplayer | not tested | nogui .desktop, prints help | 17 |
| mugshot | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| mustang-plug | works | v1.1.22 first try | 17 |
| mystiq | works | fixed in v1.1.22 (first try: build failed) | 14 |
| naev | works | v1.1.17 first try | 11 |
| nestopia | works | v1.1.22 first try | 16 |
| nethack-qt | not counted | segfault on resolute (ours stops at "Unable to open SYSCF_FILE") | 17 |
| netpanzer | works | v1.1.16 first try | 10 |
| neverball | works | v1.1.22 first try | 17 |
| nheko | works | v1.1.11 first try | 05 |
| nikwi | works | v1.1.19 first try | 13 |
| njam | works | v1.1.18 first try | 12 |
| noiz2sa | works | v1.1.22 first try | 17 |
| notepadqq | works | fixed in v1.1.23 (first try v1.1.22 broken); checked by the maintainer on trixie 2026-12-31 | 17 |
| nsxiv | not tested | needs a file argument | 11 |
| nted | works | v1.1.18 first try | 12 |
| nucleus | not counted | PyGObject TypeError on Ubuntu too | 08 |
| nuntius | not counted | no window on resolute either | 16 |
| obfuscate | works | v1.1.15 first try | 09 |
| ocrfeeder | not counted | Ubuntu's package misses python3-gi-cairo | 12 |
| omegat | works | v1.1.22 first try | 15 |
| onboard | works | v1.1.16 first try | 10 |
| onedriver | works | v1.1.21 first try | 14 |
| onioncircuits | works | v1.1.16 first try | 10 |
| openmotor | works | v1.1.21 first try | 14 |
| openmsx-debugger | works | v1.1.22 first try | 17 |
| openshot-qt | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| opticalraytracer | works | v1.1.22 first try | 15 |
| osmose-emulator | not counted | segfaults on its own distro | 11 |
| pampi | not counted | No module named 'utils' on resolute too | 13 |
| pangzero | works | v1.1.19 first try | 13 |
| paperboy | works | v1.1.15 first try | 09 |
| papers | works | v1.1.11 first try | 05 |
| paperwork-gtk | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| paprefs | works | v1.1.22 first try | 15 |
| parolottero | broken | still broken on v1.1.15: no languages (language packs are commented Recommends) | 08 |
| parsec47 | works | v1.1.15 first try | 09 |
| pasaffe | works | v1.1.19 first try | 13 |
| passes-gtk | works | v1.1.15 first try | 09 |
| patchance | not counted | resolute lacks qtpy; JACK | 14 |
| pathogen | works | v1.1.19 first try | 13 |
| pcb-rnd-lib-gui | not counted | fails the same way on its own distro | 12 |
| pcsx2 | works | v1.1.21 first try | 14 |
| performous | not tested | needs sound (same on its own distro in this test desktop) | 09 |
| perlprimer | works | v1.1.22 first try | 15 |
| persalys | works | v1.1.22 first try | 15 |
| peruse | works | v1.1.19 first try | 13 |
| photocollage | works | v1.1.18 first try | 12 |
| photofilmstrip | not counted | Pango typelib missing on resolute too | 13 |
| picmi | works | v1.1.18 first try | 12 |
| picplanner | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| pikopixel.app | broken | still broken on v1.1.15: GNUstep under the bundled loader (helpers read /proc/self/cmdline) | 08 |
| pim-sieve-editor | works | v1.1.14 first try | 08 |
| pinball | works | v1.1.22 first try | 16 |
| piper | works | v1.1.18 first try; window up, its ratbagd service missing | 12 |
| pithos | works | v1.1.15 first try; needs the desktop's keyring | 09 |
| pitivi | works | fixed in v1.1.12; checked by the maintainer on trixie 2026-12-28 | 05 |
| pixelmed-webstart-apps | works | fixed in v1.1.22 (first try: build failed) | 14 |
| planets | works | v1.1.21 first try | 14 |
| plasma-camera | works | v1.1.14 first try | 08 |
| plasma-systemmonitor | broken | its ksystemstats daemon is started by D-Bus from the AppImage, which the host's D-Bus never sees (no fix picked) | 05 |
| plm | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| polari | works | v1.1.16 first try | 10 |
| policycoreutils-gui | not tested | needs the system bus | 14 |
| portfolio-filemanager | works | v1.1.19 first try | 13 |
| primrose | works | v1.1.19 first try | 13 |
| proton-vpn-gtk-app | not tested | needs /run/user | 11 |
| psi | works | v1.1.19 first try | 13 |
| psk31lx | not tested | could not be tested here | 07 |
| pt2-clone | not tested | needs a sound device | 14 |
| puzzle-jigsaw | works | v1.1.21 first try | 14 |
| pycode-browser | works | v1.1.15 first try | 09 |
| pyhoca-gui | not counted | broken on Ubuntu too | 09 |
| pymol | works | v1.1.22 first try | 15 |
| pympress | works | v1.1.19 first try | 13 |
| pysiogame | works | v1.1.19 first try | 13 |
| python3-napari | works | v1.1.19 first try | 13 |
| python3-navarp | works | v1.1.21 first try | 14 |
| pytrainer | not counted | Ubuntu's package misses python3-gi-cairo | 12 |
| qiv | not tested | needs file arguments | 15 |
| qjoypad | not tested | tray only | 16 |
| qmlkonsole | works | v1.1.17 first try | 11 |
| qtel | works | v1.1.22 first try | 15 |
| qtox | works | v1.1.21 first try | 14 |
| qttinysa | works | v1.1.22 first try | 17 |
| quakespasm | not tested | no game data | 16 |
| quassel | works | v1.1.19 first try | 13 |
| quickroute-gps | not counted | Mono error on its own distro | 11 |
| qutebrowser | works | v1.1.14 first try | 08 |
| qxgedit | works | v1.1.22 first try | 16 |
| railway-gtk | works | v1.1.16 first try | 10 |
| rasmol | works | v1.1.22 first try | 17 |
| rednotebook | works | v1.1.14 first try | 08 |
| regina-normal | works | v1.1.18 first try | 12 |
| remmina | works | v1.1.22 first try | 16 |
| repetier-host | not counted | broken on its own distro too | 07 |
| reportbug-gtk | works | v1.1.18 first try | 12 |
| resources | works | v1.1.11 first try | 05 |
| revelation | works | v1.1.19 first try | 13 |
| rkward | works | fixed in v1.1.12 (first try v1.1.11 broken) | 05 |
| robocut | works | v1.1.16 first try | 10 |
| rocs | works | v1.1.13 first try | 07 |
| rssguard | works | v1.1.16 first try | 10 |
| sachesi | works | v1.1.21 first try | 14 |
| satellite-gtk | works | v1.1.15 first try | 09 |
| scorched3d | works | v1.1.15 first try | 09 |
| screenkey | not tested | overlay only | 10 |
| seafile-gui | works | v1.1.13 first try | 07 |
| seascope | works | v1.1.22 first try | 15 |
| sfxr-qt | not tested | audio | 10 |
| sgt-launcher | works | v1.1.17 first try | 11 |
| shortwave | works | v1.1.11 first try | 05 |
| showfoto | works | v1.1.14 first try | 08 |
| showtime | works | v1.1.14 first try | 08 |
| shutter | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| silverjuke | works | v1.1.22 first try | 16 |
| skanpage | works | v1.1.19 first try | 13 |
| skrooge | works | v1.1.11 first try | 05 |
| snek | not counted | broken on its own distro too | 10 |
| solarwolf | works | fixed in v1.1.23 (first try v1.1.22 broken) | 16 |
| solfege | works | v1.1.19 first try | 13 |
| songwrite | works | v1.1.21 first try | 14 |
| sopwith | works | v1.1.21 first try | 14 |
| sound-juicer | works | v1.1.21 first try | 14 |
| spacearyarya | not counted | fails the same way on its own distro | 12 |
| spacebar | works | v1.1.19 first try | 13 |
| spout | works | v1.1.19 first try | 13 |
| ssh-studio | works | v1.1.15 first try | 09 |
| stimfit | broken | its embedded Python shell fails ("Couldn't initialize python shell"), not traced | 15 |
| streamdeck-ui | not counted | no PySide6, same on resolute | 16 |
| structure-synth | works | v1.1.22 first try | 15 |
| subdownloader | works | v1.1.22 first try | 17 |
| subtitlecomposer | works | v1.1.16 first try | 10 |
| sudoku | not tested | a terminal app | 17 |
| sunflow | works | v1.1.18 first try | 12 |
| supertransball2 | not counted | no window on resolute either | 17 |
| sweethome3d | works | v1.1.22 first try | 17 |
| sweethome3d-furniture-editor | works | v1.1.19 first try | 13 |
| system-config-printer | works | fixed in v1.1.20 (first try v1.1.19 broken) | 13 |
| taisei | not counted | same "no matching GLX visual" | 16 |
| tecla | works | v1.1.17 first try | 11 |
| teeworlds | works | v1.1.22 first try | 17 |
| tellico | works | v1.1.11 first try | 05 |
| tennix | broken | "Cannot open archive: tennix.tnx", not traced (fix not picked) | 10 |
| texmaker | works | v1.1.11 first try | 05 |
| texstudio | works | v1.1.22 first try | 17 |
| texworks | works | v1.1.22 first try | 17 |
| tilix | not counted | crashes on resolute too | 13 |
| timeshift | not tested | needs polkit | 12 |
| tkgate | works | v1.1.21 first try | 14 |
| tkremind | works | v1.1.17 first try | 11 |
| tkrev | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| torbrowser-launcher | works | fixed in v1.1.18 (first try v1.1.17 broken); needs the host's gnupg | 11 |
| trackballs | not tested | no GLX visual on Xvfb, same on resolute | 12 |
| transmission-gtk | works | v1.1.17 first try | 11 |
| triplane | works | v1.1.22 first try | 17 |
| tumiki-fighters | works | v1.1.22 first try | 15 |
| tuna | not counted | --gui broken on resolute | 14 |
| turntable | works | v1.1.15 first try; needs the desktop's keyring | 09 |
| tuxmath | works | v1.1.21 first try | 14 |
| tworld | works | v1.1.22 first try | 17 |
| typecatcher | works | v1.1.15 first try | 09 |
| umps3 | works | v1.1.19 first try | 13 |
| unihedron-device-manager | not counted | libGLU.so.1 missing on resolute too | 17 |
| v-sim | works | v1.1.13 first try | 07 |
| video-downloader | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| viruskiller | works | v1.1.18 first try | 12 |
| voctomix-gui | not counted | broken on Ubuntu too | 09 |
| vor | works | v1.1.13 first try | 07 |
| wadc | works | v1.1.16 first try | 10 |
| wasistlos | works | v1.1.18 first try; window up, its service or network missing | 12 |
| wavesurfer | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| wike | works | v1.1.14 first try | 08 |
| wordgrinder-x11 | not counted | buffer overflow on resolute too | 15 |
| wordnet-gui | works | fixed in v1.1.23 (first try v1.1.22 broken) | 15 |
| wsjtx | works | v1.1.22 first try | 16 |
| xbill | works | v1.1.22 first try | 15 |
| xblast-tnt | works | v1.1.13 first try | 07 |
| xdx | works | v1.1.22 first try | 16 |
| xevil | not counted | broken on its own distro too | 10 |
| xfig | works | v1.1.17 first try | 11 |
| ximtool | works | v1.1.18 first try | 12 |
| xjadeo | works | v1.1.14 first try | 08 |
| xmoto | works | fixed in v1.1.21 (first try v1.1.19 broken); checked by the maintainer on trixie 2026-12-30 | 13 |
| xpdf | works | v1.1.22 first try | 15 |
| xsok | works | v1.1.19 first try | 13 |
| xsol | works | v1.1.14 first try | 08 |
| xvier | works | fixed in v1.1.14 (first try v1.1.13 broken) | 07 |
| xye | works | v1.1.22 first try; level file picker first, same on its own distro | 16 |
| xzgv | works | v1.1.22 first try | 16 |
| yade | not tested | an IPython terminal app | 15 |
| yakuake | not counted | segfault on resolute too | 15 |
| yuzu | works | v1.1.19 first try | 13 |
| zanshin | not counted | fails the same way on its own distro | 12 |
| zatacka | not tested | no sound device | 16 |
| zegrapher | works | v1.1.14 first try | 08 |
| zita-mu1 | not tested | needs JACK (same on its own distro in this test desktop) | 09 |

## Debian forky (testing)

| App (package) | Result | Notes | Round |
|---|---|---|---|
| actiona | works | v1.1.22 first try | 16 |
| aethersdr | works | v1.1.22 first try | 16 |
| akregator | works | v1.1.14 first try | 08 |
| aladin | works | fixed in v1.1.23 (first try v1.1.22: build failed) | 15 |
| alligator | works | v1.1.14 first try | 08 |
| amphetamine | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| angrydd | works | v1.1.22 first try | 15 |
| antigravitaattori | not tested | needs sound | 14 |
| arduino | works | v1.1.22 first try | 15 |
| argos | works | v1.1.17 first try | 11 |
| ark | works | v1.1.19 first try | 13 |
| artemis | works | v1.1.22 first try | 16 |
| artikulate | works | v1.1.14 first try | 08 |
| asciijump | not tested | a terminal app | 15 |
| atom4 | not counted | can't load its title font on its own distro | 11 |
| auto-multiple-choice | works | fixed in v1.1.20 (first try v1.1.19 broken); checked by the maintainer on trixie 2026-12-30 (v1.1.21) | 13 |
| avahi-discover | not tested | system bus | 10 |
| ballview | works | v1.1.22 first try | 16 |
| bambootracker | works | v1.1.22 first try; welcome + no-audio error first, same on its own distro | 16 |
| barrage | works | v1.1.19 first try | 13 |
| basex | works | fixed in v1.1.14 (first try v1.1.13 broken) | 07 |
| bastet | not tested | terminal app (same on its own distro in this test desktop) | 09 |
| batmon.app | broken | GNUstep under the bundled loader | 11 |
| bazaar | works | v1.1.15 first try | 09 |
| beneath-a-steel-sky | works | v1.1.18 first try | 12 |
| bijiben | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| biniax2 | works | v1.1.21 first try | 14 |
| blackbox-terminal | not counted | no window on forky either | 13 |
| blinken | works | v1.1.16 first try | 10 |
| bloboats | broken | reads //etc/bloboats.dirs (empty prefix) (fix not picked) | 10 |
| blockattack | works | v1.1.22 first try | 17 |
| blockout2 | works | v1.1.21 first try | 14 |
| bobby | works | v1.1.14 first try | 08 |
| bookletimposer | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| bookworm | works | v1.1.16 first try | 10 |
| boulder-game | works | v1.1.21 first try | 14 |
| bouncy | works | v1.1.22 first try | 16 |
| bovo | works | v1.1.13 first try | 07 |
| brutalchess | works | v1.1.22 first try | 17 |
| bubbros | not tested | opens a web page, no browser | 17 |
| butt | works | v1.1.13 first try | 07 |
| bzflag-client | works | v1.1.21 first try | 14 |
| calindori | works | v1.1.15 first try | 09 |
| cantor | works | v1.1.14 first try | 08 |
| cardpeek | works | v1.1.21 first try | 14 |
| carmetal | works | v1.1.22 first try | 16 |
| cavepacker | works | v1.1.17 first try | 11 |
| chatty | works | v1.1.15 first try | 09 |
| chemcanvas | works | v1.1.22 first try | 17 |
| chromium-bsu | works | v1.1.22 first try | 16 |
| chromono | works | v1.1.21 first try | 14 |
| cine | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| ckb-next | works | v1.1.18 first try; window up, its daemon missing | 12 |
| clawsker | not counted | no Claws Mail resource file, same on forky | 15 |
| clockenstein-calendar | works | v1.1.19 first try | 13 |
| clockenstein-clocks | works | v1.1.17 first try | 11 |
| clustalx | works | v1.1.17 first try | 11 |
| confy | works | v1.1.17 first try | 11 |
| corectrl | not tested | needs /sys/class/drm (same on its own distro in this test desktop) | 09 |
| crawl-tiles | works | v1.1.19 first try | 13 |
| crimson | works | v1.1.22 first try | 17 |
| ctsim | works | v1.1.21 first try | 14 |
| cubicsdr | works | v1.1.21 first try | 14 |
| cuyo | works | v1.1.22 first try | 16 |
| cycle | works | fixed in v1.1.23 (first try v1.1.22: build failed) | 15 |
| cyclograph-gtk3 | works | v1.1.15 first try | 09 |
| danmaq | works | v1.1.22 first try | 16 |
| davmail | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| ddnet | works | v1.1.17 first try | 11 |
| deepin-album | works | v1.1.19 first try | 13 |
| deepin-image-viewer | works | v1.1.21 first try | 14 |
| deepin-log-viewer | works | fixed in v1.1.14 (first try v1.1.13 broken); checked by the maintainer on trixie 2026-12-28 | 07 |
| deepin-music | not counted | fails on forky | 11 |
| deepin-screen-recorder | not counted | takes a screenshot and exits, same on forky | 14 |
| deja-dup | works | v1.1.18 first try | 12 |
| deluge-gtk | works | v1.1.16 first try | 10 |
| devede | not counted | its .desktop names a program that doesn't exist | 11 |
| dhcpig | not tested | pkexec in Exec | 16 |
| digger | works | v1.1.18 first try | 12 |
| dillo | works | v1.1.15 first try | 09 |
| ding | works | v1.1.21 first try | 14 |
| display-dhammapada | works | fixed in v1.1.23 (first try v1.1.22 broken) | 16 |
| dolphin | works | v1.1.21 first try | 14 |
| dosbox | works | v1.1.15 first try | 09 |
| dossizola | works | v1.1.16 first try | 10 |
| dragonplayer | works | v1.1.16 first try | 10 |
| drawing | works | v1.1.19 first try | 13 |
| drawy | works | v1.1.21 first try | 14 |
| drum-machine | not tested | pygame needs a sound device (same on forky) | 08 |
| dxf2gcode | works | v1.1.22 first try | 15 |
| edgar | works | v1.1.13 first try | 07 |
| eekboek-gui | works | v1.1.15 first try | 09 |
| eiskaltdcpp-qt | works | v1.1.18 first try | 12 |
| electrum | works | v1.1.17 first try | 11 |
| endless-sky | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| entangle | works | v1.1.18 first try | 12 |
| eog | works | v1.1.22 first try | 15 |
| errands | works | v1.1.19 first try | 13 |
| eyes17 | works | reaches its first dialog on trixie, while forky's own package fails | 15 |
| far2l-wx | works | v1.1.14 first try | 08 |
| fceux | works | v1.1.17 first try | 11 |
| feathernotes | works | v1.1.16 first try | 10 |
| fgallery | not counted | broken on forky too | 09 |
| filelight | works | v1.1.16 first try | 10 |
| filius | works | fixed in v1.1.21 (first try v1.1.19 broken) | 13 |
| fillets-ng | works | v1.1.18 first try | 12 |
| flatseal | works | v1.1.15 first try | 09 |
| flowblade | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| fmit | works | v1.1.22 first try | 16 |
| focus-timer | works | v1.1.14 first try | 08 |
| formiko | works | v1.1.14 first try | 08 |
| forwords | works | v1.1.22 first try | 15 |
| fotocx | works | v1.1.12 first try | 06 |
| fracatux | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| fragments | works | v1.1.18 first try | 12 |
| freecloud | works | v1.1.22 first try | 17 |
| freedink-engine | works | v1.1.21 first try | 14 |
| freedm | works | fixed in v1.1.17 (first try: build failed); with dsda-doom | 10 |
| freegish | works | v1.1.21 first try | 14 |
| freeorion | works | v1.1.19 first try | 13 |
| fs-uae-arcade | not counted | broken on its own distro too | 07 |
| funguloids | works | fixed in v1.1.23 (first try v1.1.22 broken) | 16 |
| fuse-emulator-gtk | works | v1.1.21 first try | 14 |
| gajim | works | v1.1.14 first try | 08 |
| galois | works | v1.1.19 first try | 13 |
| galvani | works | v1.1.18 first try | 12 |
| gamazons | works | v1.1.21 first try | 14 |
| gameconqueror | not tested | needs polkit (same on its own distro in this test desktop) | 09 |
| ganyremote | works | v1.1.16 first try | 10 |
| gaphor | works | v1.1.14 first try | 08 |
| gapless | works | v1.1.12 first try | 06 |
| gausssum | not counted | NameError on forky too | 15 |
| gddccontrol | not tested | needs the system bus + DDC hardware | 17 |
| gearhead | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| gemdropx | works | v1.1.22 first try | 15 |
| ghextris | works | fixed in v1.1.17 (first try v1.1.16 broken) | 10 |
| ghkl | works | v1.1.22 first try | 17 |
| glabels-qt | works | v1.1.22 first try | 15 |
| glob2 | works | fixed in v1.1.23 (first try v1.1.22: build failed) | 17 |
| glogg | works | v1.1.22 first try | 17 |
| glogic | works | v1.1.17 first try | 11 |
| gmidimonitor | not tested | needs the ALSA sequencer | 17 |
| gmult | works | v1.1.16 first try | 10 |
| gnome-clocks | works | v1.1.15 first try | 09 |
| gnome-console | works | v1.1.17 first try | 11 |
| gnome-contacts | broken | needs the Evolution Data Server D-Bus daemon on the host (a GNOME desktop has it; the bare test host doesn't) | 06 |
| gnome-decoder | works | v1.1.12 first try | 06 |
| gnome-dosage | works | v1.1.19 first try | 13 |
| gnome-extensions-app | works | fixed in v1.1.14 (first try v1.1.13 broken) | 07 |
| gnome-firmware | works | v1.1.18 first try; window after about 20 s | 12 |
| gnome-keysign | works | v1.1.13 first try | 07 |
| gnome-logs | works | v1.1.16 first try | 10 |
| gnome-mahjongg | works | v1.1.18 first try | 12 |
| gnome-maps | works | fixed in v1.1.13 (+ libgweather path); checked by the maintainer on trixie 2026-12-28 | 06 |
| gnome-mastermind | works | v1.1.22 first try | 15 |
| gnome-metronome | works | v1.1.14 first try | 08 |
| gnome-mines | works | v1.1.19 first try | 13 |
| gnome-network-displays | works | v1.1.15 first try | 09 |
| gnome-podcasts | works | v1.1.12 first try | 06 |
| gnome-power-manager | not counted | segfaults on forky | 14 |
| gnome-robots | works | v1.1.15 first try | 09 |
| gnome-screenshot | works | v1.1.21 first try | 14 |
| gnome-software | not tested | needs the system bus | 11 |
| gnome-sound-recorder | works | v1.1.14 first try | 08 |
| gnome-tweaks | works | v1.1.17 first try | 11 |
| gnome-usage | works | v1.1.16 first try | 10 |
| goverlay | works | v1.1.13 first try | 07 |
| gpsd-clients | works | v1.1.16 first try | 10 |
| gpsprune | works | v1.1.22 first try | 17 |
| gpu-viewer | works | fixed in v1.1.13; checked by the maintainer on trixie 2026-12-28 | 06 |
| gradia | works | v1.1.16 first try | 10 |
| gramps | works | v1.1.14 first try | 08 |
| grass-core | not counted | same error on forky | 14 |
| groovy | not counted | broken on forky too | 09 |
| gsequencer | works | v1.1.16 first try | 10 |
| gst-pipeline-studio | works | v1.1.12 first try | 06 |
| gtkcrypto | works | fixed in v1.1.23 (first try v1.1.22 broken) | 16 |
| gtranscribe | works | v1.1.15 first try | 09 |
| gtranslator | works | v1.1.12 first try | 06 |
| gtty | works | v1.1.19 first try | 13 |
| guymager | not tested | needs root through pkexec | 10 |
| gwakeonlan | works | v1.1.19 first try | 13 |
| gwyddion | works | v1.1.15 first try | 09 |
| gxtuner | not tested | JACK | 10 |
| helpman | works | fixed in v1.1.20 (first try: build failed on a / in Name=) | 13 |
| helvum | works | v1.1.15 first try | 09 |
| hivelytracker | not tested | needs sound | 11 |
| hotspot | works | v1.1.22 first try | 17 |
| httraqt | works | v1.1.22 first try | 15 |
| iagno | works | v1.1.12 first try | 06 |
| idle | works | v1.1.22 first try | 15 |
| image-analyzer | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| imagination | works | v1.1.17 first try | 11 |
| impression | works | v1.1.12 first try | 06 |
| ipscan | works | v1.1.22 first try | 16 |
| isoimagewriter | works | v1.1.22 first try | 17 |
| jalv | works | v1.1.18 first try | 12 |
| jamin | not tested | needs a JACK server | 17 |
| jamulus | works | v1.1.17 first try | 11 |
| jaxe | works | fixed in v1.1.14 (first try v1.1.13 broken); checked by the maintainer on trixie 2026-12-28 | 07 |
| jedit | works | v1.1.22 first try | 15 |
| jellyfin-desktop | works | v1.1.14 first try | 08 |
| jfractionlab | works | fixed in v1.1.23 (first try v1.1.22 broken) | 15 |
| juk | works | v1.1.22 first try | 17 |
| kalk | works | v1.1.17 first try | 11 |
| kalzium | works | v1.1.14 first try | 08 |
| kapman | works | v1.1.21 first try | 14 |
| kapow | works | v1.1.19 first try | 13 |
| katomic | works | v1.1.22 first try | 16 |
| kazam | not tested | needs PulseAudio (same on its own distro in this test desktop) | 09 |
| kazv | works | v1.1.17 first try | 11 |
| kcharselect | works | v1.1.22 first try | 16 |
| kdepim-themeeditors | works | v1.1.19 first try | 13 |
| kdominate | works | v1.1.22 first try | 15 |
| kfloppy | not counted | mkfs tools missing, same on forky | 15 |
| kget | works | v1.1.22 first try | 17 |
| kimagemapeditor | works | v1.1.17 first try | 11 |
| kinfocenter | works | v1.1.16 first try | 10 |
| klatexformula | works | v1.1.22 first try | 17 |
| klevernotes | works | v1.1.12 first try | 06 |
| klystrack | works | v1.1.22 first try | 17 |
| kmail | works | fixed in v1.1.19 (first try v1.1.18 broken); shows "Unable to start account wizard" (accountwizard is only a Recommends) | 12 |
| kmines | works | v1.1.21 first try | 14 |
| kmix | works | v1.1.19 first try | 13 |
| knights | works | v1.1.22 first try | 15 |
| koko | works | v1.1.17 first try | 11 |
| kollision | works | v1.1.19 first try | 13 |
| konquest | works | v1.1.22 first try | 15 |
| kontact | works | fixed in v1.1.19 (first try v1.1.18 broken) | 12 |
| konversation | works | v1.1.22 first try | 17 |
| kosmindoormap-demo | works | v1.1.18 first try | 12 |
| koules | works | v1.1.14 first try; needs the host's xfonts-base | 08 |
| kpat | works | v1.1.22 first try | 17 |
| kphotoalbum | works | v1.1.14 first try | 08 |
| krecorder | works | v1.1.18 first try | 12 |
| kreversi | works | v1.1.16 first try | 10 |
| kruler | works | v1.1.22 first try | 16 |
| ksnakeduel | works | v1.1.22 first try | 15 |
| ktrip | works | v1.1.18 first try | 12 |
| kubrick | works | v1.1.22 first try | 17 |
| kupfer | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| kylin-aiassistant | not counted | "AI service unavailable" on forky too | 15 |
| labplot | not counted | segfault on forky too | 17 |
| laser | works | v1.1.14 first try | 08 |
| lebiniou | not tested | needs an audio capture device | 17 |
| ledgerhelpers | not tested | needs a ledger file (same on its own distro in this test desktop) | 09 |
| leocad | works | v1.1.21 first try | 14 |
| lifeograph | broken | GLib needs an absolute path that exists only at run time | 13 |
| lightning-matrix | works | v1.1.14 first try | 08 |
| lightyears | works | v1.1.19 first try | 13 |
| lincity-ng | works | v1.1.22 first try | 17 |
| lios | works | fixed in v1.1.16 (first try v1.1.15 broken); checked by the maintainer on trixie 2026-12-28 | 09 |
| live-clone | not tested | needs sudo | 12 |
| lomiri-8192-app | not counted | broken on its own distro too | 07 |
| lomiri-addressbook-app | works | v1.1.22 first try | 16 |
| lomiri-audiorecorder-app | works | fixed in v1.1.14 (first try v1.1.13 broken) | 07 |
| lomiri-calculator-app | works | v1.1.15 first try | 09 |
| lomiri-calendar-app | works | v1.1.19 first try | 13 |
| lomiri-camera-app | broken | its relative QML base URL is doubled | 10 |
| lomiri-chatter-app | works | v1.1.22 first try | 15 |
| lomiri-clock-app | works | fixed in v1.1.17 (first try v1.1.16 broken) | 10 |
| lomiri-filemanager-app | works | v1.1.19 first try | 13 |
| lomiri-flashcards-app | not counted | forky lacks qmlscene | 14 |
| lomiri-gallery-app | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| lomiri-mediaplayer-app | broken | still broken on v1.1.16: finds its QML only when its program is in /usr/bin | 09 |
| lomiri-music-app | works | fixed in v1.1.17 (first try v1.1.16 broken) | 10 |
| lomiri-openstore-app | works | v1.1.15 first try | 09 |
| lomiri-radio-app | works | fixed in v1.1.23 (first try v1.1.22: build failed) | 16 |
| lomiri-terminal-app | not counted | broken on Debian too | 10 |
| lomiri-tfamanager-app | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| lomiri-weather-app | works | v1.1.14 first try | 08 |
| lomiri-wifiscanner-app | works | v1.1.21 first try | 14 |
| loook | works | fixed in v1.1.23 (first try v1.1.22 broken) | 16 |
| lordsawar | works | v1.1.22 first try | 17 |
| luckybackup | works | v1.1.21 first try | 14 |
| luckyluks | not tested | needs sudo | 16 |
| lugaru | works | fixed in v1.1.18 (first try v1.1.17 broken) | 11 |
| magnus | works | v1.1.17 first try | 11 |
| mana | works | fixed in v1.1.21 (first try v1.1.19 broken) | 13 |
| manuals | works | v1.1.12 first try | 06 |
| marble-qt | works | v1.1.22 first try | 17 |
| mazeofgalious | broken | finds its data since v1.1.22 but picks no graphics theme | 14 |
| mbox-importer | works | v1.1.22 first try | 15 |
| mednafen | not tested | needs a ROM argument | 15 |
| mednaffe | works | v1.1.22 first try | 17 |
| megan-ce | works | v1.1.22 first try | 15 |
| meshy | works | v1.1.14 first try | 08 |
| metview | not counted | its launcher needs dpkg-architecture, same on forky | 12 |
| mintstick | not tested | needs polkit/system bus (same on its own distro in this test desktop) | 09 |
| modem-manager-gui | works | v1.1.22 first try | 17 |
| mousetrap | works | v1.1.14 first try | 08 |
| mozo | works | v1.1.16 first try | 10 |
| mtink | works | v1.1.19 first try | 13 |
| mu-cade | works | v1.1.22 first try | 17 |
| musescore3 | works | v1.1.14 first try | 08 |
| mypaint | not counted | AttributeError on forky too | 08 |
| nagstamon | works | v1.1.16 first try | 10 |
| nautilus | works | v1.1.12 first try | 06 |
| nedit | works | v1.1.14 first try | 08 |
| nemo | works | v1.1.22 first try | 16 |
| neobio | works | v1.1.22 first try | 17 |
| netgen | works | fixed in v1.1.17 (first try: build failed) | 10 |
| nextcloud-desktop | works | fixed in v1.1.13 (first try v1.1.12: build failed on Implements=) | 06 |
| nexuiz | works | fixed in v1.1.23 (first try v1.1.22 broken); checked by the maintainer on trixie 2026-12-31 | 15 |
| nfoview | works | v1.1.18 first try | 12 |
| nicotine | works | v1.1.16 first try | 10 |
| nip4 | works | v1.1.12 first try | 06 |
| nocturne | works | v1.1.14 first try | 08 |
| normcap | works | v1.1.15 first try | 09 |
| not1mm | not counted | PyQt6.QtWebSockets missing on forky too | 13 |
| numberstation | not tested | needs the host's Secret Service (keyring) | 11 |
| nvpy | works | v1.1.21 first try | 14 |
| opencubicplayer | broken | its own VFS needs an absolute data path (binpatched ././ path) | 16 |
| opendrop | not counted | no cairo backend on forky | 11 |
| openmsx | works | v1.1.18 first try | 12 |
| openmw-cs | works | fixed in v1.1.14 (first try v1.1.13 broken) | 07 |
| openswitcher | works | v1.1.18 first try; needs the host's libusb-1.0-0 | 12 |
| orbvis | works | v1.1.19 first try | 13 |
| orca | not tested | needs the a11y bus (same on its own distro in this test desktop) | 09 |
| otpclient | works | v1.1.17 first try | 11 |
| paje.app | broken | GNUstep under the bundled loader | 09 |
| palapeli | works | v1.1.21 first try | 14 |
| pan | works | v1.1.18 first try | 12 |
| paper-clip | works | v1.1.12 first try | 06 |
| paraview | works | v1.1.17 first try | 11 |
| parlatype | works | v1.1.12 first try | 06 |
| parley | works | v1.1.18 first try | 12 |
| parole | works | v1.1.16 first try | 10 |
| passage | works | v1.1.16 first try | 10 |
| pathological | not tested | left out of testable; reason not recorded | 14 |
| pdf-presenter-console | works | v1.1.12 first try | 06 |
| pente | works | v1.1.18 first try | 12 |
| pentobi | works | v1.1.17 first try | 11 |
| peony | not counted | segfaults on forky | 11 |
| phlipple | works | v1.1.22 first try | 15 |
| photoqt | works | v1.1.12 first try | 06 |
| phototonic | works | v1.1.19 first try | 13 |
| pidgin | works | v1.1.17 first try | 11 |
| pigment | works | v1.1.19 first try | 13 |
| pim-data-exporter | works | v1.1.19 first try | 13 |
| pipenightdreams | works | v1.1.22 first try | 16 |
| plakativ | not counted | left out of testable; reason not recorded | 13 |
| planetblupi | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| planify | works | v1.1.12 first try | 06 |
| plattenalbum | not counted | Debian's package misses python3-gi | 12 |
| plee-the-bear | works | v1.1.21 first try | 14 |
| poedit | works | v1.1.22 first try | 16 |
| powermanga | works | fixed in v1.1.23 (first try v1.1.22 broken) | 17 |
| powersupply-gtk | works | v1.1.16 first try | 10 |
| privacybrowser | works | v1.1.16 first try | 10 |
| projectcenter.app | broken | still broken on v1.1.15: GNUstep under the bundled loader | 08 |
| projecteur-x11 | not tested | needs /dev/uinput | 14 |
| projectl | not counted | segfault on forky too | 17 |
| projectm-jack | not tested | needs a JACK server | 17 |
| projectm-pulseaudio | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| puredata-gui | works | v1.1.18 first try | 12 |
| pyacidobasic | works | v1.1.22 first try | 15 |
| pychess | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| pyfai | works | v1.1.17 first try | 11 |
| pymca | works | v1.1.18 first try | 12 |
| pyqso | works | v1.1.17 first try | 11 |
| pyracerz | works | fixed in v1.1.23 (first try v1.1.22 broken) | 15 |
| pysatellites | broken | still broken on v1.1.15: xplanet reads its compiled-in /usr/share/xplanet: no Earth image | 08 |
| pysolfc | works | v1.1.22 first try | 16 |
| python3-mecavideo | works | v1.1.22 first try | 17 |
| python3-refnx | works | v1.1.17 first try | 11 |
| pythonprop | works | v1.1.18 first try | 12 |
| qbittorrent | works | v1.1.22 first try | 15 |
| qcomicbook | works | v1.1.22 first try | 17 |
| qflipper | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| qgo | works | v1.1.16 first try | 10 |
| qmapshack | works | v1.1.15 first try | 09 |
| qmidictl | works | v1.1.22 first try | 16 |
| qpdfview | works | v1.1.21 first try | 14 |
| qrca | works | v1.1.19 first try | 13 |
| qstopmotion | works | v1.1.22 first try | 15 |
| qsynth | works | v1.1.15 first try | 09 |
| qtikz | works | v1.1.22 first try | 16 |
| qtqr | works | v1.1.19 first try | 13 |
| qtscrob | works | v1.1.22 first try | 16 |
| quadrapassel | not tested | needs sound | 12 |
| quaternion | works | v1.1.15 first try | 09 |
| quickcal | works | v1.1.19 first try | 13 |
| quisk | works | v1.1.14 first try | 08 |
| quodlibet | works | v1.1.14 first try | 08 |
| qutemol | works | fixed in v1.1.22 (first try v1.1.21 broken) | 14 |
| rapid-photo-downloader | not counted | broken on forky itself (GExiv2 version clash) | 06 |
| rasterview | works | v1.1.22 first try | 15 |
| rayforge | works | v1.1.18 first try | 12 |
| raysession | works | v1.1.22 first try | 17 |
| rclone-browser | works | v1.1.15 first try | 09 |
| refine | works | v1.1.17 first try | 11 |
| renpy | not counted | fails on forky too (missing requests) | 16 |
| retext | works | v1.1.22 first try | 15 |
| revolt | works | v1.1.15 first try | 09 |
| rhythmbox | works | v1.1.22 first try | 17 |
| ricochet | works | v1.1.18 first try | 12 |
| rlvm | works | v1.1.17 first try | 11 |
| rmlint-gui | not counted | GtkSource 4 missing on forky | 11 |
| rockdodger | works | v1.1.15 first try | 09 |
| safeeyes | not tested | system bus | 10 |
| saldo | works | v1.1.19 first try | 13 |
| sameboy | works | v1.1.22 first try | 15 |
| saods9 | works | fixed in v1.1.16 (first try v1.1.15 broken) | 09 |
| savi | not counted | geomview, same on forky | 15 |
| sc-controller | works | fixed in v1.1.17 (first try v1.1.16 broken); needs the host's libusb-1.0-0 | 10 |
| scantpaper | works | v1.1.18 first try; its main window waits behind its own "missing optional tools" dialog, as on forky | 12 |
| schism | not counted | exits 1 on forky too | 17 |
| scid | works | fixed in v1.1.17 (first try v1.1.16 broken); checked by the maintainer on trixie 2026-12-29 | 10 |
| scite | works | v1.1.21 first try | 14 |
| screengrab | works | v1.1.22 first try | 15 |
| sdl-ball | works | v1.1.18 first try | 12 |
| sdrangel | works | v1.1.12 first try | 06 |
| seahorse | works | v1.1.22 first try | 16 |
| secpanel | works | v1.1.18 first try | 12 |
| selektor | broken | still broken on v1.1.15: looks for /usr/bin/tor | 08 |
| setzer | works | v1.1.14 first try | 08 |
| sigviewer | works | v1.1.19 first try | 13 |
| simple-image-reducer | works | v1.1.22 first try | 16 |
| simple-scan | works | v1.1.12 first try | 06 |
| singularity | not counted | needs git, same on forky | 15 |
| skladnik | works | v1.1.21 first try | 14 |
| skycat | broken | `package require Skycat` fails (Tcl package path), not traced | 14 |
| slashtime | not counted | java-gnome fails on forky too | 13 |
| smb4k | works | v1.1.22 first try | 17 |
| snapper-gui | not tested | needs the system bus (same on its own distro in this test desktop) | 09 |
| sonata | works | v1.1.19 first try | 13 |
| sonic-visualiser | works | v1.1.17 first try | 11 |
| soundconverter | works | v1.1.14 first try | 08 |
| spim | works | fixed in v1.1.14 (first try: build failed); needs the host's xfonts-75dpi/100dpi | 07 |
| spnavcfg | works | v1.1.18 first try | 12 |
| springlobby | works | v1.1.16 first try | 10 |
| staden | works | v1.1.22 first try | 16 |
| stegosuite | works | v1.1.18 first try | 12 |
| stremio | works | v1.1.14 first try; same black page as on its own distro (needs network) | 08 |
| sudoku-solver | works | v1.1.16 first try | 10 |
| swayimg | not tested | needs Wayland | 16 |
| swell-foop | works | v1.1.16 first try | 10 |
| syncplay | works | v1.1.13 first try | 07 |
| synthv1 | works | v1.1.16 first try | 10 |
| tanglet | works | v1.1.16 first try | 10 |
| tatan | not counted | segfault on forky too | 15 |
| telegram-desktop | works | v1.1.12 first try | 06 |
| terminator | works | v1.1.15 first try | 09 |
| terraintool | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| tetraproc | not tested | builds since v1.1.23 (first try: build failed on a missing Type=); needs a JACK server | 17 |
| tgif | works | v1.1.22 first try | 16 |
| therion | works | v1.1.22 first try | 16 |
| ticketbooth | works | v1.1.19 first try | 13 |
| tipp10 | works | v1.1.22 first try | 15 |
| titanion | works | v1.1.15 first try | 09 |
| toppler | works | v1.1.14 first try | 08 |
| tortoisehg | works | v1.1.22 first try | 16 |
| torus-trooper | works | v1.1.19 first try | 13 |
| trimage | works | v1.1.22 first try | 16 |
| triplea | works | v1.1.22 first try | 17 |
| trustedqsl | works | v1.1.22 first try; help + notice first, same on its own distro | 16 |
| tryton-client | works | v1.1.15 first try | 09 |
| tulip | not counted | broken on forky itself (Debian build bug) | 06 |
| tunnelx | works | v1.1.22 first try | 17 |
| tuxfootball | works | v1.1.22 first try | 17 |
| tuxpuck | works | v1.1.21 first try | 14 |
| tuxtype | broken | needs /var/games/tuxtype | 14 |
| twclock | broken | exits after "open /dev/rtc failed", not traced (fix not picked) | 10 |
| twinvoicerecalc | works | v1.1.22 first try | 15 |
| ufoai | works | v1.1.22 first try | 15 |
| ultrastardx | works | v1.1.19 first try | 13 |
| utox | works | v1.1.22 first try | 16 |
| valentina | works | v1.1.18 first try | 12 |
| variety | works | v1.1.19 first try | 13 |
| vectoroids | works | v1.1.19 first try | 13 |
| veusz | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| vimb | works | fixed in v1.1.15 (first try v1.1.14 broken) | 08 |
| visolate | not counted | Java3D, same on forky | 12 |
| visualvm | not counted | Java error on forky | 14 |
| vitables | works | v1.1.21 first try | 14 |
| vkquake | not tested | needs game data (same error on forky) | 10 |
| vonsh | not tested | needs an ALSA device | 17 |
| vvmplayer | works | v1.1.15 first try | 09 |
| warp | works | v1.1.12 first try | 06 |
| wizznic | not tested | no sound device | 16 |
| wordbook | works | v1.1.18 first try | 12 |
| workrave | works | v1.1.12 first try | 06 |
| wpa-cute | works | v1.1.15 first try | 09 |
| xbuffy | works | v1.1.22 first try | 15 |
| xdot | works | v1.1.17 first try | 11 |
| xfburn | not counted | "No burners" dialog only, same on forky | 16 |
| xpat2 | works | v1.1.17 first try | 11 |
| xtds | works | v1.1.17 first try | 11 |
| xwpe | works | v1.1.15 first try | 09 |
| yabause-qt | works | v1.1.22 first try | 16 |
| yelp | works | v1.1.12 first try | 06 |
| yubikey-manager-qt | works | v1.1.15 first try | 09 |
| zenmap | works | v1.1.15 first try | 09 |
| zoitechat | works | v1.1.12 first try | 06 |
