# AppImage Packaging: The Basic Concepts

This guide explains the ideas behind AppImages, and the problems `pydeb2ai` solves when it turns Debian and Ubuntu packages into one. It is written for readers who use Linux but have never looked at how programs are started, how they find their libraries, or why a program built for one distribution often fails on another.

Each chapter builds on the previous ones, so it is best read in order. Words in **bold** are defined where they first appear and again in the [glossary](#19-glossary) at the end. Where an idea maps to a `pydeb2ai` recipe key or build step, a short "In pydeb2ai" note says so; the details are in [`manual.md`](manual.md).

## Contents

1. [The problem AppImages solve](#1-the-problem-appimages-solve)
2. [What an AppImage is](#2-what-an-appimage-is)
3. [Disk images and mounting](#3-disk-images-and-mounting)
4. [FUSE: mounting without being root](#4-fuse-mounting-without-being-root)
5. [Inside the image: the AppDir](#5-inside-the-image-the-appdir)
6. [ELF: what a Linux program file is](#6-elf-what-a-linux-program-file-is)
7. [Shared libraries and the dynamic loader](#7-shared-libraries-and-the-dynamic-loader)
8. [What to bundle and what to leave to the host](#8-what-to-bundle-and-what-to-leave-to-the-host)
9. [The libc question](#9-the-libc-question)
10. [Bundling glibc: the loader trick and its shims](#10-bundling-glibc-the-loader-trick-and-its-shims)
11. [Hard-coded paths and relocation](#11-hard-coded-paths-and-relocation)
12. [GTK applications](#12-gtk-applications)
13. [Qt applications](#13-qt-applications)
14. [Python: scripts, extensions and embedded interpreters](#14-python-scripts-extensions-and-embedded-interpreters)
15. [Other plug-in systems: GStreamer, MLT and friends](#15-other-plug-in-systems-gstreamer-mlt-and-friends)
16. [Living on the desktop](#16-living-on-the-desktop)
17. [Where the packages come from: `.deb` files, APT and signatures](#17-where-the-packages-come-from-deb-files-apt-and-signatures)
18. [Checking a build: the smoke test](#18-checking-a-build-the-smoke-test)
19. [Glossary](#19-glossary)

---

## 1. The problem AppImages solve

On most Linux distributions, software is installed through a **package manager** (`apt` on Debian and Ubuntu). A package such as `gimp` does not contain everything GIMP needs. It contains GIMP's own files and a list of other packages it **depends** on: the GTK toolkit, image format libraries, and so on. The package manager installs those once, and every program on the system shares them.

Sharing saves disk space and lets a security fix in one library reach every program at once. The price is that every program on the system must agree on the same versions. That leads to three common frustrations:

* **You want a newer version than your distribution ships.** Debian Stable (`trixie`) keeps the versions it was released with for about two years. Installing GIMP from Debian Testing would also pull in newer versions of dozens of shared libraries, which can break other programs, or the whole system.
* **A developer has to build for every distribution.** A `.deb` built for Ubuntu 26.04 depends on Ubuntu 26.04's package names and versions; it will usually refuse to install on Debian, and Fedora uses a different format altogether.
* **You want to try a program without changing your system,** or keep two versions side by side.

An **AppImage** answers all three by carrying, inside a single file, the program together with the libraries and data it needs that the target system might not have. You download the file, mark it executable and run it. Nothing is installed, nothing on the system changes, and deleting the file removes the program.

Other answers exist. Flatpak and Snap also bundle dependencies, but they need their own tool installed on the system (`flatpak`, `snapd`) and share common "runtimes" between apps. Containers (Docker) carry a whole operating system userland. AppImage is the simplest of them: one file, no installation, no root privileges.

> **In pydeb2ai:** the program and its libraries come from Debian or Ubuntu `.deb` packages. A **recipe** (a YAML file) names the app's package and the distribution release to take it from; `pydeb2ai` resolves the dependencies the way `apt` would, downloads the `.deb` files, unpacks them into a folder and turns that folder into an AppImage.

---

## 2. What an AppImage is

An AppImage file is two things glued together:

```
+---------------------------+-------------------------------------------+
|  runtime                  |  filesystem image                         |
|  (a small Linux program)  |  (a compressed copy of a whole folder:    |
|                           |   the app, its libraries, icons, data)    |
+---------------------------+-------------------------------------------+
^ start of file                                                end of file ^
```

* The **runtime** is a small, normal Linux program at the very start of the file. Because the file begins with a program, Linux can run the whole file as if it were that program.
* The **filesystem image** follows immediately after the runtime. It is a complete folder tree (the **AppDir**, chapter 5), compressed into one block of bytes, much like a `.zip` file, but in a format the operating system can open as a folder.

When you run `./MyApp.AppImage`:

1. Linux starts the runtime.
2. The runtime opens its own file, skips past itself to where the filesystem image begins (this position is called the **offset**), and **mounts** the image: it makes the compressed folder appear as an ordinary, read-only folder somewhere under `/tmp` (with the current runtime, a name like `/tmp/.mount_MyAppXXXXXX`). Chapters 3 and 4 explain how.
3. The runtime runs the program called `AppRun` at the top of that folder, passing along your command-line arguments.
4. `AppRun` sets things up and starts the real application.
5. When the application exits, the runtime unmounts the folder and exits too.

This is why AppImages are described as **self-mounting disk images**: the file is a disk image that contains the program that mounts it.

The current format is called **Type 2**. (Type 1 used an ISO 9660 CD-ROM image; it is no longer used.) The [AppImage specification](https://github.com/AppImage/AppImageSpec/blob/master/draft.md) requires a Type 2 AppImage to be a valid ELF program (chapter 6) with a filesystem appended to it, and to carry the bytes `0x41 0x49 0x02` (the letters `AI` followed by the number 2) at offset 8 of the file, a spare spot in the ELF header, so tools can recognise one without running it.

Useful runtime options, available in every Type 2 AppImage:

| Command | What it does |
| :--- | :--- |
| `./MyApp.AppImage --appimage-extract` | Unpacks the image into a `squashfs-root/` folder next to you, so you can look inside. |
| `./MyApp.AppImage --appimage-extract-and-run` | Unpacks to a temporary folder, runs the app from there, deletes the folder afterwards. Works without FUSE (chapter 4). The same happens when `APPIMAGE_EXTRACT_AND_RUN=1` is set. |
| `./MyApp.AppImage --appimage-mount` | Mounts the image, prints where, and waits; you can browse the folder until you press Ctrl+C. |
| `./MyApp.AppImage --appimage-offset` | Prints where the filesystem image begins. |

While the app runs, the runtime also sets a few environment variables (settings passed to programs, chapter 7): `APPIMAGE` is the full path of the `.AppImage` file, `APPDIR` is the folder where it is mounted, `OWD` is the folder you were in when you started it, and `ARGV0` is the name you started it by.

> **In pydeb2ai:** the default backend, `appimagetool`, writes the runtime and a SquashFS image. The optional `--runtime uruntime` (or `--dwarfs`) backend uses a different runtime with a DwarFS image (chapter 3). Both runtimes are downloaded from fixed releases and checked against a SHA256 checksum.

---

## 3. Disk images and mounting

### Files, folders and filesystems

A disk does not know about files and folders; it is just a long row of numbered blocks. A **filesystem** is a set of rules for storing files in those blocks: where each file's bytes are, what its name is, which folder it is in, who may read it. `ext4`, `btrfs` and `FAT32` (on USB sticks) are filesystems.

A **disk image** is a file that holds an entire filesystem, laid out exactly as it would be on a real disk. An `.iso` file for a Linux installer is a disk image.

### Mounting

On Linux all files appear under one tree that begins at `/`. A disk, USB stick or disk image becomes visible by being **mounted**: attached to an existing empty folder (the **mount point**), so that its contents appear inside that folder. When you plug in a USB stick and it shows up under `/media/you/STICK`, the desktop has mounted it there. **Unmounting** detaches it again.

### SquashFS and DwarFS

An AppImage's filesystem image uses a **read-only, compressed** filesystem, because the app never needs to change its own files and compression makes the download small:

* **SquashFS** is the standard format. The Linux kernel can read it, and so can a small library that the AppImage runtime carries. Files are compressed with a method such as zstd or xz; a 600 MB folder often fits in 150-250 MB.
* **DwarFS** is a newer format that also finds files with identical content and stores them once. On large Qt or GTK bundles it is often noticeably smaller, at the cost of needing a runtime that understands it.

Being compressed and read-only also means the app starts by reading only the parts it needs: nothing is unpacked to disk unless you choose `--appimage-extract-and-run`.

---

## 4. FUSE: mounting without being root

Mounting a filesystem normally needs administrator (**root**) rights, because a malicious disk image could otherwise confuse the kernel. An AppImage must work for an ordinary user, so it uses FUSE.

**FUSE** (Filesystem in Userspace) is a feature of the Linux kernel that lets an ordinary program act as a filesystem. It works like this:

1. The program (here, the AppImage runtime) opens the special device `/dev/fuse` and asks a small helper program, `fusermount3` (or the older `fusermount`), to mount a FUSE filesystem on a folder it owns. The helper is installed with special permission to do exactly this one job for ordinary users.
2. From then on, whenever any program reads a file in that folder, the kernel forwards the request to the runtime: "give me bytes 4096 to 8191 of `usr/bin/myapp`".
3. The runtime reads the compressed data from its own file, decompresses it, and hands back the bytes.

So the kernel never has to understand SquashFS itself; the runtime does all the work, with the user's normal permissions.

### FUSE 2, FUSE 3, and "AppImages need libfuse2"

There are two generations of the FUSE user-space library: `libfuse2` (old) and `libfuse3` (current). Older AppImage runtimes were linked to `libfuse2`, and since distributions stopped installing it by default, many people met the error "AppImages require FUSE to run" and were told to install `libfuse2`.

The current runtime ([`AppImage/type2-runtime`](https://github.com/AppImage/type2-runtime), which `pydeb2ai` uses) is statically linked: it carries its own copy of the FUSE 3 code and only needs the `fusermount3` or `fusermount` helper from the system, which desktop distributions install. Its README states that **`libfuse2` is no longer required**.

### When FUSE is not available

Some environments have no FUSE at all: Docker containers (unless started with extra privileges, which the AppImage documentation advises against) and some locked-down company machines. There, run the AppImage with `--appimage-extract-and-run` or set `APPIMAGE_EXTRACT_AND_RUN=1`. The runtime then unpacks the image into a temporary folder, runs the app, and deletes the folder when it ends. Start-up is slower, but nothing else changes. The `uruntime` backend does this fallback automatically.

### FUSE mounts belong to one user

A FUSE mount is private to the user who made it: by default not even **root** can look inside it. That matters for apps that must run as root, such as the partition editor GParted. On a normal install they start through **`pkexec`**, a program that asks for the administrator password and then runs one command as root. Running the app's program from inside the mounted AppImage as root fails, because root cannot enter the user's mount. The way out is to start the AppImage *file* again as root with `--appimage-extract-and-run`, so root unpacks its own copy.

> **In pydeb2ai:** `root_launcher:` names the program that needs root. The `.desktop` file then starts a small launcher that runs `pkexec` on the AppImage itself with `--appimage-extract-and-run`, passing on the display settings the app needs to open a window (v1.1.3). `--draft` adds the key when the app's own launcher script calls `pkexec`.

---

## 5. Inside the image: the AppDir

The folder inside the image is called the **AppDir**. Its layout imitates the standard Linux layout under `/usr`, because programs and libraries built for a distribution expect their files there:

```
MyApp.AppDir/
├── AppRun                 # the program the runtime starts (often a shell script)
├── myapp.desktop          # the launcher description (name, icon, command, categories)
├── myapp.png              # the icon named in the .desktop file
├── .DirIcon               # the icon again (required; ideally a 256x256 PNG), for file managers
└── usr/
    ├── bin/               # programs:       usr/bin/myapp
    ├── lib/               # libraries:      usr/lib/x86_64-linux-gnu/libfoo.so.1
    ├── libexec/           # helper programs the app runs itself
    └── share/             # data: icons, translations, help, themes, schemas
```

The four files at the top are what makes a folder an AppDir:

* **`AppRun`** is the entry point. In the simplest case it is a link to the app's program. In practice it is almost always a small **shell script** (a text file of commands run by `/bin/sh`) that works out where the AppDir is, sets environment variables so the app finds its bundled files instead of the system's, and then starts the app. Most of what follows in this guide ends up as lines in `AppRun`.
* **The `.desktop` file** is the standard Linux description of a launcher: `Name=`, `Exec=` (the command), `Icon=`, `Categories=`, and so on. The AppImage tools read it to name the file and to pick the program to start. Desktop integration tools copy it into your menu (chapter 16).
* **The icon** and **`.DirIcon`** give the AppImage its picture in menus and file managers. The specification requires `AppRun` and `.DirIcon`; it asks for exactly one `.desktop` file, and recommends putting icons under `usr/share/icons/hicolor/` as installed apps do.

> **In pydeb2ai:** each `.deb` is unpacked into `<app>.AppDir`, unwanted files are pruned, `AppRun` is generated as a POSIX `/bin/sh` script (no Python needed at run time), the `.desktop` file is normalised and checked with `desktop-file-validate`, and `appimagetool` packs the folder.

---

## 6. ELF: what a Linux program file is

Programs on Linux are not text; they are machine code for the processor, stored in a file format called **ELF** (Executable and Linkable Format). Almost every "compiled" file on a Linux system is ELF:

* **executables**, the programs you run (`/usr/bin/gimp`);
* **shared libraries**, collections of ready-made functions that many programs use (`/usr/lib/x86_64-linux-gnu/libgtk-3.so.0`); their names end in `.so` ("shared object"), usually followed by a version number;
* **plug-ins and modules**, which are shared libraries a program loads on its own later (a GIMP file-format plug-in, a Qt image-format plug-in, a Python extension module).

You can ask the `file` command what a file is:

```
$ file /usr/bin/gimp
/usr/bin/gimp: ELF 64-bit LSB pie executable, x86-64, dynamically linked,
               interpreter /lib64/ld-linux-x86-64.so.2, ...
```

An ELF file is more than machine code. It starts with a header and carries tables that the system reads before running it. Four of them matter for packaging:

| ELF entry | What it says | Example |
| :--- | :--- | :--- |
| **`PT_INTERP`** (the "interpreter") | Which program must load this one into memory | `/lib64/ld-linux-x86-64.so.2` |
| **`DT_NEEDED`** | The shared libraries this file needs, by name | `libgtk-3.so.0`, `libc.so.6` |
| **`DT_SONAME`** (libraries only) | The name this library answers to | `libgtk-3.so.0` |
| **`DT_RUNPATH` / `DT_RPATH`** | Extra folders to search for the needed libraries | `$ORIGIN/../lib` |

You can see them with `readelf -d file` (the dynamic section) and `readelf -l file` (the interpreter).

A **static** executable has all its library code copied inside and needs nothing else; it has no `PT_INTERP`. Most programs are **dynamically linked**: they contain only their own code and name the libraries they need. That is what makes sharing libraries possible, and what makes moving a program to another system hard.

Shell scripts (files beginning with `#!/bin/sh`), Python scripts (`#!/usr/bin/python3`) and other text programs are not ELF. The `#!` line, called a **shebang**, tells the kernel which interpreter program to run the script with.

---

## 7. Shared libraries and the dynamic loader

### Who connects a program to its libraries

When you start a dynamically linked program, the kernel does not load its libraries. It reads the program's `PT_INTERP` entry and starts that program instead: the **dynamic loader** (also called the dynamic linker), `ld-linux-x86-64.so.2` on 64-bit PCs. The loader:

1. reads the program's `DT_NEEDED` list;
2. searches for each library by name, then for the libraries those need, and so on;
3. loads them all into memory and connects every function call in the program to the right address in the right library (**symbol resolution**; a **symbol** is a named function or variable that a library offers);
4. finally jumps to the program's start.

If a library cannot be found, the program never starts:

```
myapp: error while loading shared libraries: libfoo.so.1: cannot open shared object file: No such file or directory
```

If a library is found but lacks a function the program uses:

```
myapp: symbol lookup error: myapp: undefined symbol: foo_new_feature
```

### Where the loader looks

For each needed name, the loader searches, in order:

1. the folders in the file's `DT_RPATH` (old style, rarely used now, and ignored when the file also has a `DT_RUNPATH`);
2. the folders in the environment variable **`LD_LIBRARY_PATH`**;
3. the folders in the file's `DT_RUNPATH`;
4. the system cache `/etc/ld.so.cache`, built by `ldconfig` from the folders listed in `/etc/ld.so.conf` (on Debian and Ubuntu these include the "multiarch" folders such as `/usr/lib/x86_64-linux-gnu`);
5. the defaults `/lib` and `/usr/lib`.

An **environment variable** is a named setting (`NAME=value`) that each program receives from the program that started it and passes on to the programs it starts. `PATH` (where to look for commands) is the best-known one. Environment variables are the main tool an `AppRun` script has: setting `LD_LIBRARY_PATH="$APPDIR/usr/lib/x86_64-linux-gnu"` before starting the app makes the loader find the bundled libraries before the system's.

`ldd myapp` shows which file the loader would choose for each needed library. (It may run code from the file, so only use it on files you trust.)

The [`ld.so` manual page](https://man7.org/linux/man-pages/man8/ld.so.8.html) describes this search order in full; run `man ld.so` on your own system.

### Libraries loaded later: `dlopen()`

Not every library is named in `DT_NEEDED`. A program can ask for one while it runs, with the function **`dlopen()`**: plug-ins, optional features ("load FFmpeg only if the user imports a video"), GPU drivers. These are invisible to `ldd` and to any tool that only reads `DT_NEEDED`, so a bundle can look complete and still fail when the user opens a certain menu. Finding these gaps is one of the hard parts of packaging.

> **In pydeb2ai:** `--draft` searches the app's files for the names of libraries it may `dlopen()` and adds their packages. After each build, the **smoke test** starts the app on a hidden display and reports libraries it loaded from the building machine that the bundle lacks.

### Versions in library names

A library's file name usually carries a version: `libfoo.so.1.4.2`. The **SONAME** is the shorter `libfoo.so.1`. By convention the number in the SONAME changes only when the library breaks compatibility (removes or changes a function). Version 1.5 of `libfoo.so.1` should still run programs built against 1.4, but not the other way round: a program built against 1.5 may use a function that 1.4 lacks.

That one rule, **newer libraries run older programs, older libraries cannot run newer programs**, explains most of what follows.

---

## 8. What to bundle and what to leave to the host

The system the AppImage runs on is called the **host**. The obvious idea, "bundle every library", does not work, for three reasons:

* **Some libraries are tied to the hardware or to running services.** The OpenGL and Vulkan graphics libraries (Mesa, or the NVIDIA driver) must match the host's kernel driver and graphics card. A bundled Mesa from another release may not know your GPU, and an NVIDIA user's driver library must be the one that matches their kernel module. Audio servers (PipeWire, PulseAudio, JACK) and the X11/Wayland client libraries talk to programs already running on the host, so the host's versions are the safe ones.
* **Some libraries are part of the base system and are best shared.** The C library (chapter 9), the font configuration that tells programs which fonts exist, the system's encryption policy.
* **Size.** Bundling the whole stack can turn a 50 MB app into a 1 GB file.

So packagers keep **exclude lists**: libraries and packages that every target host is assumed to have, and that are therefore left out. The rule of the game is that the app must only rely on host libraries that are **at least as new** as the ones it was built against (chapter 7). The classic advice for AppImage authors follows from that: **build on the oldest system you want to support**, because then every host library is at least as new as the build's.

> **In pydeb2ai:** `data/excludedeblist` lists packages not to download (the base system, the graphics stack), and `data/excludelist` lists library files removed from the AppDir before packing (a safety net for libraries that arrive inside a package the app does need). Because `pydeb2ai` often packs an app from a *newer* release than the host, it also runs a **host check**: it compares the versions and symbols the bundle needs with what the building host has, and bundles an excluded library after all when the host's copy is too old. Every such decision is written to the build log with its reason.

---

## 9. The libc question

### What libc is

Almost every program on Linux, whatever language it was written in, reaches the operating system through one library: the **C library**, or **libc**. Opening a file, allocating memory, starting a thread, looking up a host name: all go through libc. On Debian, Ubuntu, Fedora and most desktop distributions this library is **glibc** (the GNU C Library). Alpine Linux uses a different one, **musl**; programs built against one do not run with the other.

glibc is not a single file. It is a set of tightly coupled pieces that are always released together:

* `ld-linux-x86-64.so.2`, the dynamic loader itself (chapter 7);
* `libc.so.6`, the main library, plus `libm.so.6` (maths), `libpthread`, `libdl`, `librt`, `libresolv`, `libmvec` and others;
* `libnss_*.so` modules that look up users and host names;
* the `gconv` modules that convert between text encodings, and the locale data.

The loader and `libc.so.6` share private internal details that change between releases, so **parts of two glibc versions must never be mixed**: a loader from one release and a `libc.so.6` from another will crash.

### Symbol versions

glibc goes to great lengths to stay backward compatible. Every function carries a **version tag** naming the glibc release that introduced it, or that last changed how it behaves; when behaviour has to change, glibc keeps the old version alongside the new one, so old programs keep working. A program records the tagged version of each function it uses, such as `memcpy@GLIBC_2.14`. A program built on a system with glibc 2.43 does not automatically need 2.43: it needs the newest tag among the functions it actually uses, which can be much older. When it runs, the loader checks that the host's glibc provides every tag. If it does not:

```
myapp: /lib/x86_64-linux-gnu/libc.so.6: version `GLIBC_2.42' not found (required by myapp)
```

This is the most common reason an app from a newer distribution does not run on an older one. Every library on the newer system was built against the newer glibc, so it is not enough to bundle the app's libraries; their glibc requirement comes along with them. The same applies to the C++ runtime `libstdc++.so.6` (tags such as `GLIBCXX_3.4.34`) and to `libgcc_s.so.1`.

### Why glibc is usually not bundled

Traditional AppImages leave glibc to the host, for good reasons:

* The kernel starts a program with the loader **named inside the program** (`/lib64/ld-linux-x86-64.so.2`, an absolute path on the host). Bundling `libc.so.6` alone and pointing `LD_LIBRARY_PATH` at it mixes the host's loader with the bundle's libc: exactly the mix that crashes.
* glibc loads parts of itself from fixed host paths: `gconv` modules, `nss` modules (configured by the host's `/etc/nsswitch.conf`), locale files.
* Any **host** library that ends up loaded into the app (a GPU driver, an input-method module) was built for the host's glibc and expects it.

That is why the usual rule is "build on the oldest distribution you support". `pydeb2ai` cannot always follow it: its job is to run an app taken from Debian Testing or Ubuntu 26.04 on Debian Stable, whose glibc is older. It needs another way.

---

## 10. Bundling glibc: the loader trick and its shims

### Starting a program through a chosen loader

The dynamic loader is itself a program. Instead of letting the kernel pick the loader named inside the app, you can run the loader directly and give it the app as an argument:

```sh
"$APPDIR/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2" \
    --library-path "$APPDIR/usr/lib/x86_64-linux-gnu:..." \
    "$APPDIR/usr/bin/myapp" "$@"
```

Now the *bundled* loader starts, it loads the *bundled* `libc.so.6` and the other bundled libraries from the folders given with `--library-path`, and only then runs the app. The whole process uses one glibc, the bundle's, which is at least as new as everything in the bundle. The host's glibc is never touched, so the `GLIBC_2.42 not found` error cannot happen.

> **In pydeb2ai:** this is `bundle_libc: true` (or `--bundle-libc`). The generated `AppRun` finds the bundled loader and ends with `exec "$LOADER" --library-path "$LIB_PATH" "$TARGET_BIN" ...`. All of glibc is then kept in the bundle, since parts of two releases must not be mixed. The same `AppRun` also points `GCONV_PATH` at the bundled `gconv` modules.

### The catch: everything started later

The trick only covers the one program that `AppRun` starts. Many apps start other programs: Kdenlive runs `melt` and `ffmpeg` to render video, GIMP runs each file-format plug-in as a separate program, Qt WebEngine starts `QtWebEngineProcess` for each web page, Python's `multiprocessing` starts more Pythons. Each of those is started by the kernel in the normal way, with the host's loader and the host's older glibc, and fails with `GLIBC_2.42 not found` or "cannot open shared object file".

The fix is a **shim** (also called a **wrapper**): the real helper program is renamed (for example to `melt.bin`), and a tiny shell script takes its place under the original name:

```sh
#!/bin/sh
# usr/bin/melt: a shim that runs the real melt through the bundled loader
HERE=...                     # work out where the AppDir is
exec "$HERE/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2" \
     --library-path "$LIB_PATH" --argv0 "$0" "$HERE/usr/bin/melt.bin" "$@"
```

The app still runs "melt", and does not notice that the loader trick happens again. The `--argv0 "$0"` option (glibc 2.33 and later) makes the helper see its own usual name.

> **In pydeb2ai:** `wrap_bins:` names helpers to wrap. Since v1.0.35 every dynamically linked program in the AppDir's `bin` folders is wrapped automatically (`auto_wrap_bins:`), and since v1.0.47 also helpers elsewhere whose names appear in bundled files. Special shims exist for `python3`, `QtWebEngineProcess`, GStreamer's `gst-plugin-scanner` and glycin's `bwrap`.

### The catch: "where am I?"

When a program runs through the loader trick, the kernel believes the running program is the loader, not the app. Some apps ask the kernel where their own executable is (by reading `/proc/self/exe`, or through Qt's `applicationDirPath()`) and find their data relative to it: "my files are in `../share/krita`". Run through the trick, they get the loader's folder, `usr/lib/x86_64-linux-gnu/`, and look in the wrong place.

> **In pydeb2ai:** `loader_in_bin: true` puts a real copy of the loader in `usr/bin/`, next to the app, and starts everything through that copy. The app's "own folder" is then `usr/bin/` as it expects. `--draft` adds the key when it sees the app looking up its own executable (Krita, Blender, darktable, Shotcut).

GNUstep apps ask the same question in their own way. A GNUstep program lives inside an **app bundle**, a folder such as `Gomoku.app/` that also holds its images and an `Info-gnustep.plist` naming the app's main class, and GNUstep finds that folder from the program's location. It also names the app and its windows after the program. Run through the trick, the program looks like the loader: the app finds no bundle (Gomoku showed no window, SimpleAgenda stopped with "Bad application class '(null)'") and every window is called `ld-linux-x86-64.so.2`.

> **In pydeb2ai:** since v1.1.25, under `bundle_libc`, each GNUstep `X.app` folder gets its own copy of the loader, named after the app, at `X.app/gnu-gnu-gnu/X`. GNUstep leaves out that `gnu-gnu-gnu` folder (its "library combo" folder) when it looks for the bundle, so it finds `X.app`, and names the app `X`. `AppRun` starts the app's program through that copy, and a `wrap_bins:` shim of the program uses it too (Gomoku, SimpleAgenda, Terminal).

### The catch: host programs the app opens

The environment variables `AppRun` sets are inherited by every program the app starts, including **host** programs: clicking a link opens your web browser, "Show in folder" opens your file manager. Those programs would then load the bundle's Python, encoding modules or plug-ins, built for another glibc, and misbehave.

> **In pydeb2ai:** `AppRun` saves the host's original values before changing them, and the bundled `xdg-open` and `gio-launch-desktop` helpers restore them before starting a host program (v1.0.52). Under `bundle_libc` the host's `LD_PRELOAD` (host libraries forced into every program) is also dropped for the app and restored for host programs.

---

## 11. Hard-coded paths and relocation

When a distribution builds a program, it tells it where it will be installed, normally `/usr`. Many programs keep that path inside their binary: "my plug-ins are in `/usr/lib/x86_64-linux-gnu/gimp/3.0`", "my help is in `/usr/share/help`". Inside an AppImage the files are somewhere like `/tmp/.mount_GimpXYZ/usr/...`, and the program looks on the host instead, where the files may be missing or belong to a different version. A program that works from any folder is called **relocatable**; most distribution builds are not.

There are three ways around it, from cleanest to crudest:

1. **Environment variables.** Most libraries let an environment variable override their built-in path (`GIMP3_PLUGINDIR`, `GSETTINGS_SCHEMA_DIR`, `QT_PLUGIN_PATH`, `PYTHONHOME`...). `AppRun` sets them to the AppDir. This is the preferred way.
2. **Configuration files** read from a location relative to the program, such as Qt's `qt.conf` (chapter 13).
3. **Binary patching.** Replace the text `/usr` in the binary with another string of the same length, `././`, which means "the current folder" twice over. Then make `AppRun` change into `$APPDIR/usr` before starting the app, so `././share/...` lands in the AppDir. It works, but the paths now depend on the current folder, and patching every file blindly would also break glibc's own paths.

Changing folder has a cost that is easy to miss: every *relative* file name now means a file inside the AppImage. `app notes.txt` would open `AppDir/usr/notes.txt`, and a file the program creates (`gnuplot`'s `set output "plot.png"`, `htmldoc -f out.pdf`) would be written into the read-only image, or nowhere. That is why the variables of method 1 are preferred whenever the program has them.

> **In pydeb2ai:** `env:` sets variables, many of which `AppRun` already sets by itself when it sees the matching folder; `binpatch_files:` patches only the listed files and implies `chdir_usr`. Before changing folder, `AppRun` turns relative arguments that name existing files, and (since v1.1.24) the file after an output option such as `-o`, into absolute paths. `--draft` uses an app's own variables instead of patching when it knows them (Neovim, LMMS, Octave, gnuplot, htmldoc). Bundled shell and Tcl scripts are relocated without changing folder: their `/usr` paths point into the AppImage, and since v1.1.25 so do the paths of the app's own `/etc/<name>` files that the AppImage carries (GNUmed's and OpenRefine's launchers, pfm's `/etc/pfm.conf`); shared `/etc` files such as the host's settings stay the host's. After each build, the report lists bundled folders that bundled files only know by their host `/usr` path.

### Paths that should stay the host's

Not every `/usr` or `/etc` path in a program should point into the bundle. Some name things that belong to the machine, not to the app:

* **Time zones** (`/usr/share/zoneinfo`): the bundle carries no time zone database, and the host's is kept up to date. Patching the path away left darktable's time zone list empty and broke Stellarium's time zones.
* **Certificates** (`/etc/ssl/certs`): the list of certificate authorities a program trusts for HTTPS. It is the host's, updated with the system. A bundled OpenSSL library looks for it under its own compiled-in folder, so the bundle needs links from that folder to the host's `/etc/ssl` (Links2 called every HTTPS site "not valid" without them).
* **Keyboard layouts, GPU drivers, the host's fonts and settings.**

A **symbolic link** (symlink) is a small file that only names another path, like a shortcut. A link whose target is an absolute path (`/usr/share/fonts/...`) is followed on whatever machine the AppImage runs on. That is right for the cases above, and wrong when the target is a file the bundle itself carries: the link then finds the host's copy, or nothing.

> **In pydeb2ai:** time zone paths are never relocated, a bundled `libcrypto` always gets the `usr/lib/ssl` links to the host's `/etc/ssl` (v1.1.1), absolute links to files the bundle has are turned into links inside it (v1.1.3), and the build report lists the links that still point out of the AppImage.

---

## 12. GTK applications

**GTK** is the toolkit (the library that draws windows, buttons and menus) behind GNOME apps, GIMP, Inkscape and many others. GTK and the libraries around it (**GLib**, **GIO**, **GObject**, **gdk-pixbuf**, **Pango**) find many pieces at run time, each through its own mechanism:

| Piece | What it is | How the bundle points GTK at it |
| :--- | :--- | :--- |
| **GSettings schemas** | Descriptions of the app's settings, compiled into `gschemas.compiled`. A missing schema makes GLib abort with "Settings schema 'org.example.app' is not installed". | Compile the bundled schemas; set `GSETTINGS_SCHEMA_DIR`. |
| **gdk-pixbuf loaders** | Plug-ins that read image formats (PNG, SVG, JPEG). The list of them is a cache file with absolute paths. | Generate the cache at build time, rewrite it with the real paths at start-up; set `GDK_PIXBUF_MODULE_FILE`. |
| **glycin loaders** | Newer GNOME image loaders, run as separate programs sandboxed with `bwrap` (bubblewrap). | Under `bundle_libc`, a `bwrap` shim runs them through the bundled loader. |
| **GObject Introspection typelibs** | Files describing a library's functions so that Python or JavaScript (gjs) code can call it (`Gtk-3.0.typelib`). | Set `GI_TYPELIB_PATH`. |
| **GIO modules** | Plug-ins for network files, settings back-ends, proxies. | Bundled ones next to the app; host ones are skipped when they would not fit. |
| **MIME database, icon themes** | Which program opens which file type; the icons GTK draws. | `update-mime-database` at build time; `XDG_DATA_DIRS` includes the AppDir. |
| **Input-method modules** | Typing in Chinese, Japanese and so on (fcitx5, IBus). | Left to the host; they must match the host's input-method service. |

GTK also follows the **desktop theme** from the host's settings, so a bundled GTK app usually looks native. Themes compiled for another GTK version may look slightly off.

> **In pydeb2ai:** the build compiles schemas and the MIME database, generates a relocatable pixbuf cache and sets these variables in `AppRun` automatically when the folders are present. `--draft` recognises GTK apps and adds the right packages.

---

## 13. Qt applications

**Qt** is the toolkit behind KDE apps, Krita, Kdenlive, OBS Studio, Shotcut and many others. Qt relies heavily on **plug-ins**:

* **Platform plug-ins** connect Qt to the display system: `xcb` for X11, `wayland` for Wayland. Without a working one, a Qt app stops with a message like "Could not find the Qt platform plugin" or "no Qt platform plugin could be initialized". Qt refuses plug-ins built for a newer Qt than itself, and platform plug-ins, which use Qt's private internals, in practice need the same Qt version, so the bundle must carry its own. Setting `QT_DEBUG_PLUGINS=1` makes Qt explain which plug-ins it tried and why each failed.
* **Image formats, SQL drivers, the platform theme** (which makes a Qt app follow the KDE or GNOME look), **input-method plug-ins** and more are plug-ins too.
* **QML** is Qt's language for modern user interfaces; QML modules are folders of files and plug-ins the app imports by name.
* **Qt WebEngine** (an embedded Chromium web browser) runs each web page in a separate helper program, `QtWebEngineProcess`, which needs its own resources and translations.

Qt finds all of these from paths built into `libQt6Core`, which point to the host's `/usr`. Two mechanisms override them:

* **[`qt.conf`](https://doc.qt.io/qt-6/qt-conf.html)**: a small settings file Qt reads from the folder of the running executable. It lists where plug-ins, QML modules, translations and helper programs are.
* **Environment variables**: `QT_PLUGIN_PATH`, `QML_IMPORT_PATH`, `QTWEBENGINEPROCESS_PATH`, `QTWEBENGINE_LOCALES_PATH`.

KDE Frameworks add their own helpers (`kioworker` to open remote files, `kioexec` and others) that they look for in fixed folders.

> **In pydeb2ai:** when Qt 6 is bundled, the build writes `qt.conf` everywhere Qt may look for it (next to the app and next to each bundled loader, since under the loader trick Qt's "executable" is the loader) and `AppRun` sets the plug-in and QML paths. `QtWebEngineProcess` gets a shim; `kioexec` is linked where KIO looks first.

---

## 14. Python: scripts, extensions and embedded interpreters

Python appears in AppImages in three shapes:

1. **The app is a Python program** (a script starting with `#!/usr/bin/python3`, such as Pdfarranger). The bundle must contain a Python interpreter and every module the app imports, and the script must be run with the **bundled** interpreter, not the host's (the host may have another Python version, or none of the modules).
2. **The app runs Python scripts as plug-ins** (Inkscape's extensions, GIMP's Python plug-ins). It starts a separate `python3` program, which must again be the bundled one.
3. **The app embeds Python**: the Python interpreter is a library (`libpython3.x.so`) inside the app (Blender). The app chooses where Python's standard library is, often relative to its own executable.

Things to know about Python inside a bundle:

* Python finds its standard library from **`PYTHONHOME`** (or relative to its own executable) and additional modules from **`PYTHONPATH`**. Both must point into the AppDir.
* Many Python modules are not pure Python: **extension modules** (`.so` files, such as numpy's or lxml's) are ELF shared libraries, usually built for one Python version, linked against the glibc of the system that built them, and with their own `DT_NEEDED` lists. They follow every rule in chapters 6-10.
* Python programs often start more Pythons (`multiprocessing`, `subprocess.run([sys.executable, ...])`), using **`sys.executable`**, which must be the bundled interpreter, not the loader or the host's `/usr/bin/python3`.
* A host **virtual environment** ("venv": a private Python setup created with `python3 -m venv`) that is active in the user's terminal puts its own `python3` first in `PATH`; the app must not pick it up.
* Python writes `.pyc` cache files next to the modules; inside a read-only image it cannot, so writing them is switched off.

> **In pydeb2ai:** `AppRun` sets `PYTHONHOME`, `PYTHONPATH` and `PYTHONDONTWRITEBYTECODE`, removes venv `bin` folders from `PATH`, and runs Python scripts through the bundled interpreter. Under `bundle_libc` the bundled `python3` is a shim that runs `python3.bin` through the loader with `--argv0`, so `sys.executable` is correct, and the versioned name (`python3.14`) is kept because Blender looks for it. `--draft` adds the Python modules the app's scripts import, and the build report lists imports the bundle cannot satisfy.

---

## 15. Other plug-in systems: GStreamer, MLT and friends

Many media libraries follow the same pattern as GTK and Qt: a core library that loads plug-ins from a built-in path, with an environment variable to override it.

* **GStreamer** (audio and video playback in GTK apps) loads plug-ins from `gstreamer-1.0/` folders, and checks them with a helper program, `gst-plugin-scanner`, whose results it caches in a registry file in your home folder (`~/.cache/gstreamer-1.0/`). A bundled GStreamer must use only its own plug-ins (`GST_PLUGIN_SYSTEM_PATH_1_0`), its own scanner (`GST_PLUGIN_SCANNER_1_0`, wrapped under `bundle_libc`) and a separate registry (`GST_REGISTRY_1_0`), or it will mix with the host's.
* **MLT** (the video engine of Kdenlive and Shotcut), **frei0r** and **LADSPA** (video and audio effects) use `MLT_REPOSITORY`, `FREI0R_PATH`, `LADSPA_PATH`.
* **GEGL** and **babl** (GIMP's image engine) use `GEGL_PATH` and `BABL_PATH`.
* **LV2** audio plug-ins (the effects of EasyEffects, Ardour and Carla) are folders ending in `.lv2`, found through `LV2_PATH`. Apps usually only *recommend* the plug-in packages, so a bundle built from the dependencies alone has none.
* **libtool modules.** Some libraries (ImageMagick's file-format "coders", for example) load their modules through **libltdl**, which opens a small `.la` text file describing each module before the module itself. Packagers usually delete `.la` files as build leftovers; for these libraries that removes every module.

> **In pydeb2ai:** `AppRun` sets each of these variables when the matching folder is bundled; a recipe's `env:` value always wins. `--draft` adds the LV2 plug-ins an app recommends (v1.1.5), and the build keeps `.la` files outside the library folders, since those are modules (v1.1.4).

---

## 16. Living on the desktop

An AppImage is a single file, so by itself it does not appear in the application menu. **Desktop integration** tools (AppImageLauncher, Gear Lever, or the desktop's own support) copy the `.desktop` file and the icon into your home folder's menu folders, usually renaming them so two AppImages cannot clash.

Two details decide whether this works well:

* **`StartupWMClass=`** in the `.desktop` file must match the **`WM_CLASS`** that the app's window announces under X11 (under Wayland, desktops compare the window's app ID with the `.desktop` file's name and with `StartupWMClass=`). Docks and task bars use that match to show the right icon and to group the window with its launcher. Because integration tools rename the `.desktop` file, matching by file name is not enough.
* **The icon** should be named in `Icon=` without a path or extension, and be available in a sharp size (an SVG or a large PNG).

An AppImage has exactly one `.desktop` file at the top of its AppDir, but a package can install several (Emacs has one for the editor and one for its mail composer), or none at all (command-line programs such as gnuplot). A command-line program still gets one, marked `Terminal=true`, so a menu entry opens it in a terminal window. `appimagetool` also refuses a `.desktop` file without `Categories=`, the menu section it belongs in.

> **In pydeb2ai:** the build picks the `.desktop` file named after the app (v1.1.4), adds `Categories=Utility;` with a warning when there are none, and writes a terminal launcher and a placeholder icon for a program that has no `.desktop` file (v1.1.2).

Other points worth knowing:

* **Settings stay in your home folder.** An AppImage writes its settings to the same places an installed app would (`~/.config`, `~/.local/share`). Running a newer AppImage of an app you also have installed may upgrade those settings.
* **Updates** are not automatic: you download a new file. The specification lets an AppImage carry update information, so tools like AppImageUpdate can download only the changed parts (using a `.zsync` file published next to it).
* **Trust**: an AppImage runs with your permissions, like any program you download. Only run AppImages from sources you trust, or ones you built yourself.

> **In pydeb2ai:** the smoke test reads the `WM_CLASS` of the window the app opens and warns when it does not match `StartupWMClass=`, giving the `startup_wm_class:` recipe line that fixes it. Each AppImage also carries a manifest of every bundled package and version, and `pydeb2ai --outdated` tells you which AppImages to rebuild when the distribution publishes updates (security fixes included). The packages themselves are verified from the distribution's signing key down to each `.deb`.

---

## 17. Where the packages come from: `.deb` files, APT and signatures

### What a `.deb` file is

A **`.deb`** package is an archive with two parts: the **control** part (the package's name, version, the packages it depends on, and scripts to run when it is installed or removed) and the **data** part (the files themselves, laid out as they go under `/`). Unpacking only the data part of every `.deb` into one folder gives the AppDir's `usr/` tree.

The installation scripts (**maintainer scripts**, such as `postinst`) are *not* run when the files are only unpacked. Anything they would have done on a real install has to be done another way: compiling GSettings schemas and the MIME database, or making the **alternatives** links. Debian lets several packages provide one command (`gnuplot` can be `gnuplot-qt` or `gnuplot-x11`); `postinst` registers each with `update-alternatives`, which makes `/usr/bin/gnuplot` a link to the chosen one. Without that step the bundle has no `gnuplot` command at all.

### Indexes and dependencies

An **APT repository** (Debian's archive, Ubuntu's, a PPA) publishes, for each release (**suite**: Debian's `trixie` and `forky`, Ubuntu's `resolute` for 26.04 and `stonking` for 26.10) and **component** (`main`, `contrib`...), a **`Packages` index**: one entry per package with its version, its dependencies, the file to download and the file's **SHA256** checksum (a fingerprint that changes if a single byte of the file changes). `apt` reads these indexes, works out every package the requested one needs, directly or through others (**dependency resolution**), and downloads them. A dependency can be a choice (`pipewire-jack | libjack-jackd2-0`), a minimum version (`libglib2.0-0t64 (>= 2.84)`), or a **virtual package** that any of several packages **provide**. Weaker relations, **Recommends** and **Suggests**, name packages that most users want but the program can start without, and are where optional features such as plug-ins often hide.

### Signatures: who vouches for the files

Mirrors are run by many different people, and many serve plain `http`. So each suite also has an **`InRelease`** file: the SHA256 of every index, **signed** with the archive's private key. Anyone with the archive's public key (shipped in `debian-archive-keyring` or `ubuntu-keyring`, and added by hand for a PPA) can check that the file is exactly what the archive published. The result is a **chain of trust**: the key vouches for `InRelease`, `InRelease` for each `Packages` index, each index for each `.deb`. A broken link anywhere means a damaged mirror, a meddling proxy or tampering.

> **In pydeb2ai:** the resolver works like `apt`, in memory: it reads the indexes of the recipe's `sources:`, resolves the dependencies (leaving out what the exclude lists give to the host), checks `InRelease` with the host's own `sqv` or `gpgv` and APT keys, and checks every index and every `.deb` against the signed checksums. The `.deb`s are kept in `./<app>/` for the next build and shared between recipes in `~/.cache/pydeb2ai/debs`, so a second Qt or GTK app downloads only what the first one did not have; cached files are checked again before each use. The build runs the maintainer scripts' important jobs itself (schemas, MIME database, alternatives links from `postinst`). The manual's [Where pydeb2ai Keeps Files](manual.md#where-pydeb2ai-keeps-files-and-when-to-clean-up) says when to clear the caches.

---

## 18. Checking a build: the smoke test

A bundle can look complete on paper and still fail: a library loaded with `dlopen()` (chapter 7) is missing, a helper starts with the wrong loader, a hard-coded path finds nothing. The quickest test is to start the app. Doing that automatically after every build needs a few tricks, so the test neither disturbs the desktop nor depends on it:

* **A hidden display.** **Xvfb** ("X virtual framebuffer") is an X11 display server that draws into memory instead of onto a screen. The app opens its window there; nothing appears on the desktop, and a screenshot of the hidden screen can still be taken.
* **A private session bus.** Desktop programs talk to each other over **D-Bus**. Many apps, on start-up, ask the bus whether a copy of themselves is already running and, if so, hand over to it and quit. A private bus (`dbus-run-session`) makes the test app the only one.
* **A throw-away home folder,** so the test writes no settings into yours.
* **Watching what it loads.** While a program runs, `/proc/<pid>/maps` lists every file mapped into its memory, including every library, whether it came from `DT_NEEDED` or from `dlopen()`. A library there that comes from the building machine's `/usr` rather than from the bundle is one the bundle lacks.
* **Asking the display which windows exist,** with their titles and `WM_CLASS` (chapter 16).

The test cannot press buttons or open files, so it finds start-up problems, not every missing feature; it is a first check, not a replacement for trying the app.

> **In pydeb2ai:** after packaging, the build runs the app's `AppRun` this way for 10 seconds (`--smoke-test-seconds`), then reports an early quit, loader errors in the app's output, libraries it loaded from the host that the bundle lacks, whether a window appeared and whether its `WM_CLASS` matches the `.desktop` file, and saves `<app>/smoke-test-screenshot.png`. It never fails the build; `--no-smoke-test` skips it.

---

## 19. Glossary

| Term | Meaning |
| :--- | :--- |
| **Alternatives** | Debian's way to let several packages provide one command, through links made by `update-alternatives`. |
| **AppDir** | The folder inside an AppImage: `AppRun`, `.desktop` file, icon and a `usr/` tree. |
| **APT repository / index** | A server of `.deb` packages, and the `Packages` file listing them with versions, dependencies and checksums. |
| **AppImage** | A single executable file made of a runtime and a compressed filesystem image holding an AppDir. |
| **App bundle** (GNUstep) | A folder such as `Gomoku.app/` holding a GNUstep program with its images and settings. |
| **AppRun** | The program (usually a shell script) the runtime starts first; it prepares the environment and starts the app. |
| **`bundle_libc`** | `pydeb2ai` mode that bundles glibc and starts the app through the bundled loader. |
| **`.deb`** | A Debian package: control data (name, version, dependencies, install scripts) plus the files. |
| **D-Bus** | The message bus desktop programs use to talk to each other. |
| **`.desktop` file** | A text file describing a launcher: name, command, icon, categories. |
| **`dlopen()`** | Loading a library while a program runs, rather than at start-up; invisible to `ldd`. |
| **Dynamic loader** (`ld-linux`) | The program that loads a dynamically linked program's libraries and starts it. Part of glibc. |
| **DwarFS** | A compressed, read-only filesystem format that also removes duplicate files; an alternative to SquashFS. |
| **ELF** | The file format of Linux programs, shared libraries and plug-ins. |
| **Environment variable** | A `NAME=value` setting passed from each program to the programs it starts. |
| **Exclude list** | A list of packages or libraries left out of the bundle because the host provides them. |
| **FUSE** | Kernel feature that lets an ordinary program provide a filesystem; how an AppImage mounts itself. |
| **glibc** | The GNU C Library, the base library of almost every Linux program; a set of tightly coupled parts. |
| **Host** | The system an AppImage runs on (in `pydeb2ai`, also the system it is built on). |
| **Host check** | `pydeb2ai`'s comparison of what the bundle needs with what the host has. |
| **`InRelease`** | A suite's signed list of the checksums of its indexes; the start of APT's chain of trust. |
| **Maintainer scripts** | Scripts in a `.deb` that run when it is installed (`postinst`); not run when files are only unpacked. |
| **Mount** | Make a disk or disk image appear as a folder. |
| **`pkexec`** | A program that asks for the administrator password and runs one command as root. |
| **Plug-in** | A shared library (or helper program) an app or library loads by itself from a folder. |
| **Recommends** | A weaker package relation: wanted by most users, not needed to start. Optional plug-ins often hide here. |
| **Relocatable** | Able to run from any folder, not only from where it was built to be installed. |
| **Runtime** | The small program at the start of an AppImage file that mounts the image and starts `AppRun`. |
| **SHA256** | A checksum: a fingerprint of a file that changes if any byte of it changes. |
| **Shared library** (`.so`) | A file of ready-made functions that many programs load and share. |
| **Shebang** | The `#!` first line of a script, naming its interpreter. |
| **Smoke test** | A quick automatic start of a freshly built app, to catch problems that stop it from starting. |
| **Shim** (wrapper) | A small script that takes the place of a program, prepares something, then starts the real program. |
| **SONAME** | The name a shared library answers to, such as `libfoo.so.1`; changes when compatibility breaks. |
| **SquashFS** | The standard compressed, read-only filesystem format inside AppImages. |
| **Symbolic link** (symlink) | A small file that only names another path, like a shortcut. |
| **Symbol** | A named function or variable a library provides; glibc symbols carry version tags such as `GLIBC_2.42`. |
| **Suite** | A release of a distribution in APT terms: `trixie`, `forky`, `resolute`, `stonking`. |
| **Type 2** | The current AppImage format: an ELF runtime followed by a SquashFS (or DwarFS) image. |
| **Xvfb** | An X11 display server that draws into memory: a screen nobody sees. |

---

### Further reading

* [AppImage documentation](https://docs.appimage.org/) — the official reference for the format and for packaging, including [the runtime's environment variables](https://docs.appimage.org/packaging-guide/environment-variables.html) and [running AppImages](https://docs.appimage.org/user-guide/run-appimages.html).
* [AppImage specification](https://github.com/AppImage/AppImageSpec/blob/master/draft.md) and the [FUSE page](https://github.com/AppImage/AppImageKit/wiki/FUSE) of the AppImageKit wiki.
* [`ld.so(8)`](https://man7.org/linux/man-pages/man8/ld.so.8.html) — the dynamic loader: search order, `--library-path`, `--argv0`.
* [How the GNU C Library handles backward compatibility](https://developers.redhat.com/blog/2019/08/01/how-the-gnu-c-library-handles-backward-compatibility) — symbol versions explained.
* Qt: [Using `qt.conf`](https://doc.qt.io/qt-6/qt-conf.html) and [Deploying plugins](https://doc.qt.io/qt-6/deployment-plugins.html).
* [GStreamer environment variables](https://gstreamer.freedesktop.org/documentation/gstreamer/running.html).
* [`AppImage/type2-runtime`](https://github.com/AppImage/type2-runtime) — the runtime `pydeb2ai` uses by default.
* [`manual.md`](manual.md) — every `pydeb2ai` recipe key, command-line option and build step mentioned above, in detail.
