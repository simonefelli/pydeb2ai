"""v1.1.6: lessons from LMMS, Xiphos, Claws Mail and Neovim (apps from the
Anylinux-AppImages list): the native AppRun keeps the caller's folder, native builds use
their own gdk-pixbuf loaders, host commands stay unrelocated, self-locating apps."""
import os
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import _binpatch_bytes, generate_pixbuf_cache
from pydeb2ai.apt import AptIndex, parse_packages_text
from pydeb2ai.drafter import default_sources_for_dist, draft_recipe_from_index
from pydeb2ai.recipe import load_recipe_file, load_recipe_text
from pydeb2ai.smoketest import desktop_is_terminal_app

ROOT = Path(__file__).resolve().parent.parent
T = "x86_64-linux-gnu"


class TestNativePixbufCache(unittest.TestCase):
    def test_bundled_query_tool_is_used(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "AppDir"
            base = appdir / f"usr/lib/{T}/gdk-pixbuf-2.0"
            (base / "2.10.0/loaders").mkdir(parents=True)
            tool = base / "gdk-pixbuf-query-loaders"
            tool.write_text('#!/bin/sh\necho "\\"$GDK_PIXBUF_MODULEDIR/libpixbufloader_svg.so\\""\n')
            tool.chmod(0o755)
            from unittest import mock
            with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
                generate_pixbuf_cache(appdir, bundle_libc=False)
            cache = (base / "2.10.0/loaders.cache").read_text()
            self.assertIn(f'"usr/lib/{T}/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader_svg.so"', cache)

    def test_native_apprun_uses_bundled_cache(self):
        from pydeb2ai.apprun import render_native_apprun
        text = render_native_apprun({})
        self.assertIn("appimage-pixbuf-loaders-", text)


class TestBinpatchHostCommands(unittest.TestCase):
    def test_unbundled_program_kept(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/bin").mkdir(parents=True)
            (appdir / "usr/bin/helper").write_bytes(b"")
            data = b"/usr/sbin/sendmail -t -i\0/usr/bin/helper\0/usr/share/app\0/usr/bin/env\0/usr/bin\0"
            out = _binpatch_bytes(data, appdir)
            self.assertEqual(len(out), len(data))
            self.assertEqual(out, b"/usr/sbin/sendmail -t -i\0././/bin/helper\0././/share/app\0/usr/bin/env\0././/bin\0")

    def test_without_appdir_all_relocated(self):
        self.assertEqual(_binpatch_bytes(b"/usr/sbin/sendmail"), b"././/sbin/sendmail")


class TestSelfLocatingDraft(unittest.TestCase):
    def test_lmms_gets_plugin_dir_and_no_relocation(self):
        from pydeb2ai.drafter import DebInspection
        idx = AptIndex()
        idx.add_entries(parse_packages_text(
            "Package: lmms\nVersion: 1.2.2-6\nFilename: pool/main/l/lmms/l_amd64.deb\n",
            base_url="http://deb.debian.org/debian"))
        insp = DebInspection(hardcoded_usr_paths=["usr/bin/lmms"])
        res = draft_recipe_from_index(index=idx, package_name="lmms", dist="trixie", host_dist="trixie",
                                      sources=default_sources_for_dist("trixie"), inspection=insp)
        r = load_recipe_text(res.yaml_text)
        self.assertFalse(r.binpatch_files)
        self.assertEqual(r.env["LMMS_PLUGIN_DIR"], f"$HERE/usr/lib/{T}/lmms/")


class TestTerminalApp(unittest.TestCase):
    def test_terminal_flag(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "nvim.desktop").write_text("[Desktop Entry]\nName=Neovim\nTerminal=true\n")
            self.assertTrue(desktop_is_terminal_app(appdir))
            (appdir / "nvim.desktop").write_text("[Desktop Entry]\nName=Neovim\n")
            self.assertFalse(desktop_is_terminal_app(appdir))


class TestRecipes(unittest.TestCase):
    def test_lmms(self):
        r = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Lmms.yml")
        self.assertFalse(r.binpatch_files)
        self.assertIn("LMMS_PLUGIN_DIR", r.env)
        self.assertEqual(r.startup_wm_class, "lmms")

    def test_neovim(self):
        r = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Neovim.yml")
        self.assertEqual(r.app, "neovim")
        self.assertFalse(r.binpatch_files)


if __name__ == "__main__":
    unittest.main()
