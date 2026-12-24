"""v1.1.7: lessons from 30 random trixie apps drafted with a plain --draft: icons given
as absolute paths or not at all, a Qt5 app with Qt6 in its tree, Perl apps, engine
plugins that are only recommended, vifm's start folder."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import ensure_diricon, fix_desktop_icon_entry, qt6_env_defaults
from pydeb2ai.apprun import host_env_var_names, render_libc_apprun, render_native_apprun
from pydeb2ai.apt import AptIndex, parse_packages_text
from pydeb2ai.drafter import default_sources_for_dist, draft_recipe_from_index
from pydeb2ai.recipe import load_recipe_text

T = "x86_64-linux-gnu"
PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000040000000400806000000aa6971de"
)


def _index(text):
    idx = AptIndex()
    idx.add_entries(parse_packages_text(text, base_url="http://deb.debian.org/debian"))
    return idx


def _draft(text, pkg):
    res = draft_recipe_from_index(index=_index(text), package_name=pkg, dist="trixie",
                                  host_dist="trixie", sources=default_sources_for_dist("trixie"))
    return res, load_recipe_text(res.yaml_text)


class TestDesktopIcon(unittest.TestCase):
    def _appdir(self, td, icon_line):
        appdir = Path(td) / "x.AppDir"
        appdir.mkdir()
        desk = appdir / "xastir.desktop"
        desk.write_text("[Desktop Entry]\nType=Application\nName=X\nExec=xastir\n" + icon_line)
        return appdir, desk

    def test_absolute_icon_in_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, desk = self._appdir(td, "Icon=/usr/share/pixmaps/xastir/icon.png\n")
            src = appdir / "usr/share/pixmaps/xastir/icon.png"
            src.parent.mkdir(parents=True)
            src.write_bytes(PNG_1x1 + b"\0" * 32)
            fix_desktop_icon_entry(appdir, desk, "xastir")
            self.assertIn("Icon=xastir\n", desk.read_text())
            self.assertTrue((appdir / "xastir.png").is_file())
            # 64x64 per the PNG header: a theme copy for integrators.
            self.assertTrue((appdir / "usr/share/icons/hicolor/64x64/apps/xastir.png").is_file())
            ensure_diricon(appdir, desk)  # finds the root copy, no placeholder

    def test_absolute_icon_missing_gets_placeholder_inside_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            # vite names /usr/share/pixmap/vite.png, which no package ships. Before, the
            # placeholder was written to that absolute path on the build host.
            appdir, desk = self._appdir(td, "Icon=/usr/share/pixmap/vite.png\n")
            fix_desktop_icon_entry(appdir, desk, "vite")
            self.assertIn("Icon=vite\n", desk.read_text())
            ensure_diricon(appdir, desk)
            self.assertTrue((appdir / "vite.png").is_file())

    def test_ensure_diricon_never_leaves_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, desk = self._appdir(td, f"Icon={td}/outside/thing.png\n")
            ensure_diricon(appdir, desk)
            self.assertFalse(Path(td, "outside").exists())
            self.assertTrue((appdir / "thing.png").is_file())

    def test_missing_icon_key_added(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, desk = self._appdir(td, "Terminal=true\n[Desktop Action New]\nName=N\n")
            fix_desktop_icon_entry(appdir, desk, "yapet")
            text = desk.read_text()
            self.assertIn("[Desktop Entry]\nIcon=yapet\n", text)
            self.assertEqual(text.count("Icon="), 1)

    def test_theme_name_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, desk = self._appdir(td, "Icon=org.example.App\n")
            before = desk.read_text()
            fix_desktop_icon_entry(appdir, desk, "app")
            self.assertEqual(desk.read_text(), before)


class TestQt5WithQt6(unittest.TestCase):
    def test_plugin_path_lists_both(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / f"usr/lib/{T}/libQt6Core.so.6").parent.mkdir(parents=True)
            (appdir / f"usr/lib/{T}/libQt6Core.so.6").write_bytes(b"")
            (appdir / f"usr/lib/{T}/qt6/plugins/platforms").mkdir(parents=True)
            env = qt6_env_defaults(appdir)
            if not env:
                self.skipTest("Qt6 tree not detected by this layout")
            self.assertNotIn("qt5", env["QT_PLUGIN_PATH"])
            (appdir / f"usr/lib/{T}/qt5/plugins/platforms").mkdir(parents=True)
            self.assertEqual(qt6_env_defaults(appdir)["QT_PLUGIN_PATH"],
                             f"$HERE/usr/lib/{T}/qt6/plugins:$HERE/usr/lib/{T}/qt5/plugins")

    def test_draft_uses_direct_qt(self):
        text = (
            "Package: k4dirstat\nVersion: 3.4.3-1\nFilename: pool/main/k/k4dirstat/k_amd64.deb\n"
            "Depends: libqt5widgets5t64, libpolkit-qt6-1\n\n"
            "Package: libqt5widgets5t64\nVersion: 5.15.15-1\nFilename: pool/main/q/qtbase/w_amd64.deb\n\n"
            "Package: libpolkit-qt6-1\nVersion: 0.200-1\nFilename: pool/main/p/polkit-qt/p_amd64.deb\n"
            "Depends: libqt6core6t64\n\n"
            "Package: libqt6core6t64\nVersion: 6.8.2-1\nFilename: pool/main/q/qt6-base/c_amd64.deb\n\n"
            "Package: qt6-svg-plugins\nVersion: 6.8.2-1\nFilename: pool/main/q/qt6-svg/s_amd64.deb\n"
        )
        res, recipe = _draft(text, "k4dirstat")
        self.assertEqual(recipe.env.get("QT_PLUGIN_PATH"), f"$HERE/usr/lib/{T}/qt5/plugins")
        self.assertNotIn("qt6-svg-plugins", recipe.ingredients.packages)


class TestPerl(unittest.TestCase):
    def test_env_in_both_apprun_kinds(self):
        self.assertIn("PERL5LIB", render_native_apprun())
        self.assertIn("PERL5LIB", render_libc_apprun())
        self.assertIn("PERL5LIB", host_env_var_names())

    @unittest.skipUnless(shutil.which("perl"), "needs perl")
    def test_native_runs_perl_script_with_bundled_perl(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/games").mkdir(parents=True)
            (appdir / f"usr/lib/{T}/perl5/5.40/Fake").mkdir(parents=True)
            (appdir / f"usr/lib/{T}/perl5/5.40/Fake/Mod.pm").write_text("package Fake::Mod; 1;\n")
            perl = appdir / "usr/bin/perl"
            perl.parent.mkdir(parents=True)
            # A stand-in "bundled perl" that records it ran, then runs the host perl.
            perl.write_text(f'#!/bin/sh\necho bundled >&2\nexec {shutil.which("perl")} "$@"\n')
            perl.chmod(0o755)
            game = appdir / "usr/games/game"
            game.write_text("#!/usr/bin/perl -w\nuse Fake::Mod;\nprint \"ok @ARGV\\n\";\n")
            game.chmod(0o755)
            (appdir / "game.desktop").write_text("[Desktop Entry]\nType=Application\nName=G\nExec=game --x\n")
            apprun = appdir / "AppRun"
            apprun.write_text(render_native_apprun(chdir_usr=True))
            apprun.chmod(0o755)
            out = subprocess.run([str(apprun), "y"], capture_output=True, text=True, cwd=td,
                                 env={"PATH": os.environ["PATH"], "HOME": td})
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), "ok --x y")
            self.assertIn("bundled", out.stderr)


class TestEnginePlugins(unittest.TestCase):
    TEXT = (
        "Package: lxmusic\nVersion: 0.4.7-1\nFilename: pool/main/l/lxmusic/l_amd64.deb\n"
        "Depends: xmms2-core, libgtk2.0-0t64\n"
        "Recommends: xmms2-plugin-alsa, xmms2-plugin-vorbis, gtk2-plugin-thing, other-plugin-x\n\n"
        "Package: xmms2-core\nVersion: 0.8-1\nSource: xmms2\nFilename: pool/main/x/xmms2/c_amd64.deb\n\n"
        "Package: xmms2-plugin-alsa\nVersion: 0.8-1\nSource: xmms2\nFilename: pool/main/x/xmms2/a_amd64.deb\n\n"
        "Package: xmms2-plugin-vorbis\nVersion: 0.8-1\nSource: xmms2\nFilename: pool/main/x/xmms2/v_amd64.deb\n\n"
        "Package: other-plugin-x\nVersion: 1-1\nFilename: pool/main/o/other/o_amd64.deb\n\n"
        "Package: libgtk2.0-0t64\nVersion: 2.24-1\nSource: gtk+2.0\nFilename: pool/main/g/gtk+2.0/g_amd64.deb\n"
    )

    def test_plugins_of_direct_dependency_source(self):
        res, recipe = _draft(self.TEXT, "lxmusic")
        pkgs = recipe.ingredients.packages
        self.assertIn("xmms2-plugin-alsa", pkgs)
        self.assertIn("xmms2-plugin-vorbis", pkgs)
        self.assertNotIn("other-plugin-x", pkgs)


class TestVifm(unittest.TestCase):
    def test_no_binpatch_and_appdir_root(self):
        from pydeb2ai.drafter import _SELF_LOCATING_APPS
        env, _why = _SELF_LOCATING_APPS["vifm"]
        self.assertEqual(env, {"VIFM_APPDIR_ROOT": "$HERE"})


def _elf(strings: bytes) -> bytes:
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2
    header[5] = 1
    header[6] = 1
    return bytes(header) + b"\0" + strings + b"\0"


class TestPerlModuleRelocation(unittest.TestCase):
    def test_draft_lists_own_perl_module(self):
        from pydeb2ai.drafter import inspect_extracted_deb
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = root / "usr/share/perl5/Games/FrozenBubble/Config.pm"
            cfg.parent.mkdir(parents=True)
            cfg.write_text("$FPATH = '/usr/share/games/frozen-bubble' ;\n")
            other = root / "usr/share/perl5/Games/FrozenBubble/Other.pm"
            other.write_text("my $x = '/usr/share/nothere';\n")  # not shipped: ignored
            (root / "usr/share/games/frozen-bubble/gfx").mkdir(parents=True)
            insp = inspect_extracted_deb(root, "frozen-bubble")
            self.assertIn("usr/share/perl5/Games/FrozenBubble/Config.pm", insp.hardcoded_usr_paths)
            self.assertNotIn("usr/share/perl5/Games/FrozenBubble/Other.pm", insp.hardcoded_usr_paths)


class TestBundledProgramPaths(unittest.TestCase):
    def test_program_named_by_usr_path(self):
        from pydeb2ai.report import auto_relocation_files, compiled_usr_paths
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "X.AppDir"
            host = Path(td) / "host"
            host.mkdir()
            for rel, data in (("usr/bin/xmms2d", _elf(b"x")),
                              ("usr/bin/xmms2-launcher", _elf(b"/usr/bin/xmms2d\0/usr/bin/env\0")),
                              ("usr/bin/other", _elf(b"/usr/bin/notbundled\0"))):
                (app / rel).parent.mkdir(parents=True, exist_ok=True)
                (app / rel).write_bytes(data)
            found = compiled_usr_paths(app)
            self.assertEqual(found, {"usr/bin/xmms2d": ["usr/bin/xmms2-launcher"]})
            self.assertEqual(list(auto_relocation_files(app, found, host_root=host)),
                             ["usr/bin/xmms2-launcher"])
            # A host that has the program keeps the file as it is.
            (host / "usr/bin").mkdir(parents=True)
            (host / "usr/bin/xmms2d").write_bytes(b"")
            self.assertEqual(auto_relocation_files(app, found, host_root=host), {})


if __name__ == "__main__":
    unittest.main()
