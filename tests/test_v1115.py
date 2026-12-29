"""v1.1.15: lessons from 90 fresh apps (30 hard resolute, 30 hard forky, 30 random)
drafted on a trixie host: Java runtimes and jars (JabRef, PLM, TerrainTool), /usr data
paths in any bundled Python module (Gaupol, ASCII Draw, Mugshot, Flowblade), ctypes'
find_library (Cine, Iotas), GStreamer plugins for gi-only apps (Cozy), .desktop repairs
(Calibre, vimb, lomiri-gallery-app), linked doc and license files (Veusz, PyChess),
TCLLIBPATH (WaveSurfer), static programs (GearHead), libqt5svg5 (qFlipper) and Qt5's
data dir for QtWebEngine (OpenShot)."""
import contextlib
import importlib.util
import io
import os
import struct
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from pydeb2ai.apt import AptIndex, parse_packages_text
from pydeb2ai.apprun import render_libc_apprun
from pydeb2ai.appdir import (
    _keep_linked_doc_files,
    configure_qt_conf,
    copy_desktop_files,
    fill_common_license_links,
    fix_desktop_file,
    install_jar_launchers,
    patch_ctypes_find_library,
    relativize_jar_class_paths,
    relocate_java_wrappers,
    relocate_python_usr_literals,
)
from pydeb2ai.drafter import (_is_static_elf, default_sources_for_dist, draft_recipe_from_index,
                              inspect_extracted_deb)
from pydeb2ai.recipe import load_recipe_text

T = "x86_64-linux-gnu"


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def _pkg(name, depends=""):
    out = f"Package: {name}\nVersion: 1-1\nFilename: pool/main/x/{name}_amd64.deb\n"
    if depends:
        out += f"Depends: {depends}\n"
    return out + "\n"


def _draft(text, pkg, dist="forky"):
    idx = AptIndex()
    idx.add_entries(parse_packages_text(text, base_url="http://deb.debian.org/debian"))
    res = draft_recipe_from_index(index=idx, package_name=pkg, dist=dist, host_dist="trixie",
                                  sources=default_sources_for_dist(dist))
    return res, load_recipe_text(res.yaml_text)


def _elf(path: Path, ptypes) -> None:
    """A minimal 64-bit little-endian ELF with program headers of the given types."""
    phoff, phentsize = 64, 56
    head = bytearray(64)
    head[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<Q", head, 0x20, phoff)
    struct.pack_into("<HH", head, 0x36, phentsize, len(ptypes))
    table = b"".join(struct.pack("<I", t) + bytes(phentsize - 4) for t in ptypes)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(head) + table)


class JavaWrappersPreferBundledRuntime(unittest.TestCase):
    def test_jvm_alt_names_the_bundled_runtime(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            home = app / "usr/lib/jvm/java-25-openjdk-amd64"
            _write(home / "bin/java", "#!/bin/sh\n", 0o755)
            (app / "usr/lib/jvm/default-java").symlink_to("java-25-openjdk-amd64")
            _write(app / "usr/lib/java-wrappers/jvm-list.sh",
                   '__jvm_openjdk25="/usr/lib/jvm/java-25-openjdk-$__arch"\n'
                   "__jvm_alt=$(readlink /etc/alternatives/java|sed -n 's!x!y!p')\n")
            relocate_java_wrappers(app)
            text = (app / "usr/lib/java-wrappers/jvm-list.sh").read_text()
            self.assertIn('__jvm_alt="${_pydeb2ai_usr}/lib/jvm/java-25-openjdk-amd64"', text)
            self.assertNotIn("/etc/alternatives", text)
            # A second run leaves it alone.
            self.assertEqual(relocate_java_wrappers(app), [])


class JarManifests(unittest.TestCase):
    def test_absolute_class_path_becomes_relative(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            jar = app / "usr/share/java/jaxb-runtime.jar"
            jar.parent.mkdir(parents=True)
            long = " ".join(f"/usr/share/java/lib{i}.jar" for i in range(6))
            manifest = ("Manifest-Version: 1.0\r\nClass-Path: /usr/share/java/jaxb-core.jar /u\r\n"
                        " sr/share/java/sub/x.jar other.jar " + long + "\r\nCreated-By: test\r\n\r\n")
            with zipfile.ZipFile(jar, "w") as zf:
                zf.writestr("META-INF/MANIFEST.MF", manifest)
                zf.writestr("a/B.class", b"\xca\xfe")
            (app / "usr/share/java/link.jar").symlink_to("jaxb-runtime.jar")
            self.assertEqual(relativize_jar_class_paths(app), ["usr/share/java/jaxb-runtime.jar"])
            with zipfile.ZipFile(jar) as zf:
                text = zf.read("META-INF/MANIFEST.MF").decode()
                self.assertEqual(zf.read("a/B.class"), b"\xca\xfe")
            self.assertTrue(all(len(line.encode()) <= 72 for line in text.split("\r\n")))
            unfolded = text.replace("\r\n ", "")
            self.assertIn("Class-Path: jaxb-core.jar sub/x.jar other.jar lib0.jar", unfolded)
            self.assertNotIn("/usr/", unfolded)
            self.assertIn("Created-By: test", unfolded)
            self.assertEqual(relativize_jar_class_paths(app), [])

    def test_executable_jar_link_gets_a_launcher(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            _write(app / "usr/share/terraintool/terraintool.jar", "PK")
            (app / "usr/bin").mkdir(parents=True)
            (app / "usr/bin/terraintool").symlink_to("../share/terraintool/terraintool.jar")
            (app / "usr/bin/other").symlink_to("../share/terraintool")
            self.assertEqual(install_jar_launchers(app), ["usr/bin/terraintool"])
            launcher = app / "usr/bin/terraintool"
            self.assertFalse(launcher.is_symlink())
            self.assertIn('exec java -jar "$(dirname "$(readlink -f "$0")")/../share/terraintool/terraintool.jar"',
                          launcher.read_text())
            self.assertTrue(os.access(launcher, os.X_OK))
            self.assertEqual(subprocess.run(["sh", "-n", str(launcher)]).returncode, 0)


class PythonUsrLiterals(unittest.TestCase):
    def _run(self, app, rel):
        """Import the module at AppDir-relative `rel` and return it."""
        from importlib.machinery import SourceFileLoader
        spec = importlib.util.spec_from_file_location("m", app / rel, loader=SourceFileLoader("m", str(app / rel)))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_dependency_module_and_trailing_slash(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / "usr/share/gaupol/ui").mkdir(parents=True)
            (app / "usr/share/figlet").mkdir(parents=True)
            rel = "usr/lib/python3/dist-packages/aeidon/paths.py"
            _write(app / rel, "DATA_DIR = '/usr/share/gaupol'\nFIG = \"/usr/share/figlet/\"\n"
                              "LOC = '/usr/share/locale'\nNONE = '/usr/share/not-bundled'\n"
                              "ZONE = '/usr/share/zoneinfo'\n")
            (app / "usr/share/locale").mkdir(parents=True)
            (app / "usr/share/zoneinfo").mkdir(parents=True)
            self.assertEqual(relocate_python_usr_literals(app), [rel])
            mod = self._run(app, rel)
            self.assertEqual(Path(mod.DATA_DIR).resolve(), (app / "usr/share/gaupol").resolve())
            self.assertTrue(mod.FIG.endswith("/"))
            self.assertEqual(Path(mod.FIG).resolve(), (app / "usr/share/figlet").resolve())
            self.assertEqual(mod.LOC, "/usr/share/locale")
            self.assertEqual(mod.NONE, "/usr/share/not-bundled")
            self.assertEqual(mod.ZONE, "/usr/share/zoneinfo")

    def test_prefixed_and_embedded_strings(self):
        # numpy's __config__.py has r"/usr/lib/x86_64-linux-gnu": the rewrite once left
        # the r in front of the call (NameError: r__import__; Cura did not start).
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / "usr/lib/x86_64-linux-gnu").mkdir(parents=True)
            rel = "usr/lib/python3/dist-packages/numpy/__config__.py"
            _write(app / rel, 'RAW = r"/usr/lib/x86_64-linux-gnu"\nB = b"/usr/lib/x86_64-linux-gnu"\n'
                              'F = f"/usr/lib/x86_64-linux-gnu"\n'
                              'S = "see \'/usr/lib/x86_64-linux-gnu\' here"\n# \'/usr/lib/x86_64-linux-gnu\'\n')
            self.assertEqual(relocate_python_usr_literals(app), [rel])
            mod = self._run(app, rel)
            self.assertEqual(Path(mod.RAW).resolve(), (app / "usr/lib/x86_64-linux-gnu").resolve())
            self.assertEqual(mod.B, b"/usr/lib/x86_64-linux-gnu")
            self.assertEqual(mod.F, "/usr/lib/x86_64-linux-gnu")
            self.assertEqual(mod.S, "see '/usr/lib/x86_64-linux-gnu' here")
            self.assertIn("# '/usr/lib/x86_64-linux-gnu'", (app / rel).read_text())

    def test_python_launcher_own_dir_test(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / "usr/share/flowblade/Flowblade").mkdir(parents=True)
            rel = "usr/bin/flowblade"
            _write(app / rel, "#!/usr/bin/python3\nimport os, sys\n"
                              "d = os.path.dirname(os.path.realpath(__file__))\n"
                              "OWN = d == \"/usr/bin\"\nMOD = '/usr/share/flowblade/Flowblade'\n"
                              "ENV = '/usr/bin/env'\n", 0o755)
            self.assertEqual(relocate_python_usr_literals(app), [rel])
            mod = self._run(app, rel)
            self.assertTrue(mod.OWN)
            self.assertEqual(Path(mod.MOD).resolve(), (app / "usr/share/flowblade/Flowblade").resolve())
            self.assertEqual(mod.ENV, "/usr/bin/env")
            self.assertTrue(os.access(app / rel, os.X_OK))

    def test_change_that_breaks_the_syntax_is_dropped(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / "usr/share/app").mkdir(parents=True)
            rel = "usr/lib/python3/dist-packages/app/cmd.py"
            original = "CMD = \"cp '/usr/share/app' /tmp\"\n"
            _write(app / rel, original)
            self.assertEqual(relocate_python_usr_literals(app), [])
            self.assertEqual((app / rel).read_text(), original)

    def test_draft_does_not_binpatch_a_python_launcher_testing_its_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "usr/bin/flowblade", "#!/usr/bin/python3\nif d == \"/usr/bin\":\n"
                                               "    p = \"/usr/share/flowblade\"\n", 0o755)
            (root / "usr/share/flowblade").mkdir(parents=True)
            _write(root / "usr/bin/other", "#!/usr/bin/python3\np = \"/usr/share/flowblade\"\n", 0o755)
            insp = inspect_extracted_deb(root, "flowblade")
            self.assertNotIn("usr/bin/flowblade", insp.hardcoded_usr_paths)
            # Since v1.1.18 no Python launcher whose data paths the package ships is
            # binpatched: the build's relocate_python_usr_literals rewrites them.
            self.assertNotIn("usr/bin/other", insp.hardcoded_usr_paths)


class CtypesFindLibrary(unittest.TestCase):
    def test_bundled_library_found_first(self):
        import ctypes.util
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            util = app / "usr/lib/python3.13/ctypes/util.py"
            util.parent.mkdir(parents=True)
            util.write_text(Path(ctypes.util.__file__).read_text())
            lib = app / f"usr/lib/{T}"
            lib.mkdir(parents=True)
            for name in ("libmpv.so", "libmpv.so.2", "libmpv.so.2.5.0", "libenchant-2.so.2"):
                (lib / name).touch()
            self.assertEqual(patch_ctypes_find_library(app), ["usr/lib/python3.13/ctypes/util.py"])
            self.assertEqual(patch_ctypes_find_library(app), [])
            spec = importlib.util.spec_from_file_location("u", util)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self.assertEqual(Path(mod.find_library("mpv")).name, "libmpv.so.2")
            self.assertEqual(Path(mod.find_library("enchant-2")).name, "libenchant-2.so.2")
            self.assertIsNone(mod.find_library("pydeb2ai-no-such-lib"))


class GstPluginsForGiApps(unittest.TestCase):
    def test_cross_release_gi_app_gets_playback_plugins(self):
        text = (_pkg("cozy", "python3, gir1.2-gstreamer-1.0, libgtk-4-1")
                + _pkg("python3") + _pkg("gir1.2-gstreamer-1.0", "libgstreamer1.0-0")
                + _pkg("libgstreamer1.0-0") + _pkg("libgtk-4-1")
                + "".join(_pkg(p) for p in ("gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good",
                                             "gstreamer1.0-gtk4")))
        _res, recipe = _draft(text, "cozy")
        self.assertTrue(recipe.bundle_libc)
        for p in ("gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good", "gstreamer1.0-gtk4"):
            self.assertIn(p, recipe.ingredients.packages)


class Qt5Svg(unittest.TestCase):
    def test_qt5_app_gets_libqt5svg5(self):
        text = (_pkg("qflipper", "libqt5core5t64, libqt5gui5t64, libqt5qml5") + _pkg("libqt5core5t64")
                + _pkg("libqt5gui5t64") + _pkg("libqt5qml5") + _pkg("libqt5svg5"))
        _res, recipe = _draft(text, "qflipper")
        self.assertIn("libqt5svg5", recipe.ingredients.packages)


class DesktopRepairs(unittest.TestCase):
    def test_only_the_best_prefix_match_is_copied(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            apps = app / "usr/share/applications"
            for name in ("calibre-ebook-edit", "calibre-ebook-viewer", "calibre-gui", "calibre-lrfviewer"):
                _write(apps / f"{name}.desktop", "[Desktop Entry]\nType=Application\nName=x\nExec=calibre\n")
            copy_desktop_files(app, "calibre")
            self.assertEqual(sorted(p.name for p in app.glob("*.desktop")), ["calibre-gui.desktop"])

    def test_unregistered_only_show_in_and_empty_icon(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "a.desktop"
            d.write_text("[Desktop Entry]\nType=Application\nName=G\nExec=g\nIcon=\nOnlyShowIn=Lomiri;\n"
                         "NotShowIn=GNOME;Phosh;X-Foo;\n")
            fix_desktop_file(d)
            text = d.read_text()
            self.assertNotIn("OnlyShowIn", text)
            self.assertNotIn("Icon=", text)
            self.assertIn("NotShowIn=GNOME;X-Foo;\n", text)


class DocAndLicenseLinks(unittest.TestCase):
    def test_linked_doc_dir_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            _write(app / "usr/share/doc/veusz/examples/a.vsz", "x")
            (app / "usr/share/veusz").mkdir(parents=True)
            (app / "usr/share/veusz/examples").symlink_to("../doc/veusz/examples")
            self.assertEqual(_keep_linked_doc_files(app), ["usr/share/veusz/examples"])
            self.assertFalse((app / "usr/share/veusz/examples").is_symlink())
            self.assertTrue((app / "usr/share/veusz/examples/a.vsz").is_file())

    def test_license_link_gets_the_host_text(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            host = Path(td) / "host"
            _write(host / "usr/share/common-licenses/GPL-3", "GPL")
            (app / "usr/share/pychess").mkdir(parents=True)
            (app / "usr/share/pychess/LICENSE").symlink_to("../common-licenses/GPL-3")
            (app / "usr/share/pychess/NOPE").symlink_to("../common-licenses/NOPE")
            self.assertEqual(fill_common_license_links(app, host_root=host), ["usr/share/pychess/LICENSE"])
            self.assertEqual((app / "usr/share/pychess/LICENSE").read_text(), "GPL")


class TclAndStatic(unittest.TestCase):
    def test_apprun_sets_tcllibpath(self):
        text = render_libc_apprun()
        self.assertIn('export TCLLIBPATH="$_TCL_PATH${TCLLIBPATH:+ $TCLLIBPATH}"', text)
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            (app / f"usr/lib/tcltk/{T}/snack2.2").mkdir(parents=True)
            (app / "usr/share/tcltk").mkdir(parents=True)
            start = text.index('_TCL_PATH=""')
            end = text.index("fi\n", text.index("export TCLLIBPATH")) + 3
            out = subprocess.run(["sh", "-c", f'HERE="{app}"\n' + text[start:end] + 'echo "$TCLLIBPATH"'],
                                 capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}).stdout.strip()
            self.assertEqual(out, f"{app}/usr/lib/tcltk/{T} {app}/usr/lib/tcltk {app}/usr/share/tcltk")

    def test_static_elf_detection(self):
        with tempfile.TemporaryDirectory() as td:
            static, dynamic, odd = Path(td) / "s", Path(td) / "d", Path(td) / "o"
            _elf(static, [1, 1])
            _elf(dynamic, [6, 3, 1, 2])
            odd.write_bytes(b"\x7fELF")
            self.assertTrue(_is_static_elf(static))
            self.assertFalse(_is_static_elf(dynamic))
            self.assertFalse(_is_static_elf(odd))


class Qt5DataDir(unittest.TestCase):
    def test_qt_conf_names_the_bundled_data_dir(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / f"usr/lib/{T}/qt5/plugins").mkdir(parents=True)
            (app / "usr/share/qt5/resources").mkdir(parents=True)
            configure_qt_conf(app)
            self.assertEqual((app / "usr/bin/qt.conf").read_text(),
                             f"[Paths]\nPrefix = ../lib/{T}/qt5\nData = ../../../share/qt5\n")

    def test_translations_only_with_qt_catalogues(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / f"usr/lib/{T}/qt5/plugins").mkdir(parents=True)
            _write(app / "usr/share/qt5/translations/qtbase_de.qm", "x")
            configure_qt_conf(app)
            self.assertEqual((app / "usr/bin/qt.conf").read_text(),
                             f"[Paths]\nPrefix = ../lib/{T}/qt5\nTranslations = ../../../share/qt5/translations\n")


if __name__ == "__main__":
    unittest.main()


class CleanDebCache(unittest.TestCase):
    """--clean-deb-cache (v1.1.15): asks, deletes only the cache's .deb files."""

    def _setup(self, td):
        cache = Path(td) / "debs"
        app = Path(td) / "app"
        cache.mkdir()
        app.mkdir()
        (cache / "a_1_amd64.deb").write_bytes(b"x" * 10)
        (app / "b_1_amd64.deb").write_bytes(b"y" * 20)
        os.link(app / "b_1_amd64.deb", cache / "b_1_amd64.deb")
        (cache / "c_1_amd64.deb.part123").write_bytes(b"z")
        (cache / "notes.txt").write_text("keep")
        return cache, app

    def _args(self, cache, yes=False):
        import argparse
        return argparse.Namespace(deb_cache=str(cache), yes=yes)

    def test_usage_counts_hard_links(self):
        from pydeb2ai.apt import shared_cache_usage
        with tempfile.TemporaryDirectory() as td:
            cache, _ = self._setup(td)
            self.assertEqual(shared_cache_usage(cache), (3, 31, 11))

    def test_no_answer_deletes_nothing(self):
        from pydeb2ai.cli import run_clean_deb_cache
        with tempfile.TemporaryDirectory() as td:
            cache, _ = self._setup(td)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run_clean_deb_cache(self._args(cache), ask=lambda _p: "n"), 0)
            self.assertEqual(len(list(cache.iterdir())), 4)

    def test_yes_deletes_only_debs(self):
        from pydeb2ai.cli import run_clean_deb_cache
        with tempfile.TemporaryDirectory() as td:
            cache, app = self._setup(td)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run_clean_deb_cache(self._args(cache), ask=lambda _p: "y"), 0)
            self.assertEqual([p.name for p in cache.iterdir()], ["notes.txt"])
            self.assertTrue((app / "b_1_amd64.deb").exists())
            self.assertIn("Deleted 3 file(s)", out.getvalue())

    def test_empty_cache(self):
        from pydeb2ai.cli import run_clean_deb_cache
        with tempfile.TemporaryDirectory() as td:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run_clean_deb_cache(self._args(Path(td) / "none", yes=True)), 0)
            self.assertIn("already empty", out.getvalue())
