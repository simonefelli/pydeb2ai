"""v1.1.5: lessons from EasyEffects, GNU Octave and Catfish (apps from the
Anylinux-AppImages list): LV2 plugins, libGLU, versioned private lib dirs, recipes."""
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import media_env_defaults
from pydeb2ai.apprun import detect_private_lib_dirs
from pydeb2ai.apt import AptIndex, parse_packages_text
from pydeb2ai.drafter import default_sources_for_dist, draft_recipe_from_index
from pydeb2ai.recipe import load_recipe_file, load_recipe_text

ROOT = Path(__file__).resolve().parent.parent
T = "x86_64-linux-gnu"


class TestLv2Path(unittest.TestCase):
    def test_set_for_bundled_lv2_bundles(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/lib/lv2").mkdir(parents=True)  # empty: not set
            self.assertNotIn("LV2_PATH", media_env_defaults(appdir))
            manifest = appdir / "usr/lib/lv2/mda.lv2/manifest.ttl"
            manifest.parent.mkdir(parents=True)
            manifest.write_text("@prefix lv2: <http://lv2plug.in/ns/lv2core#> .\n")
            self.assertEqual(media_env_defaults(appdir)["LV2_PATH"], "$HERE/usr/lib/lv2")

    def test_lilv_never_relocated(self):
        from pydeb2ai.report import _NO_AUTO_RELOCATION_DIRS
        # liblilv's compiled-in /usr/lib/lv2 relocated to a relative path aborted EasyEffects.
        self.assertIn("lv2", _NO_AUTO_RELOCATION_DIRS)


class TestLibGluBundled(unittest.TestCase):
    def test_not_excluded(self):
        from pydeb2ai.lists import _DEFAULT_GRAPHICS_DEBS
        self.assertNotIn("libglu1-mesa", _DEFAULT_GRAPHICS_DEBS)
        lines = [l.split("#", 1)[0].strip() for l in
                 (ROOT / "data/excludedeblist").read_text().splitlines()]
        self.assertNotIn("libglu1-mesa", lines)


class TestVersionedPrivateLibDir(unittest.TestCase):
    def test_octave_style_dir(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            lib = appdir / f"usr/lib/{T}/octave/9.4.0/liboctinterp.so.12"
            lib.parent.mkdir(parents=True)
            lib.write_bytes(b"")
            (appdir / f"usr/lib/{T}/octave/site").mkdir()  # not versioned, no libs
            self.assertEqual(detect_private_lib_dirs(appdir), [f"usr/lib/{T}/octave/9.4.0"])


class TestDraftLv2Plugins(unittest.TestCase):
    def _index(self, with_lilv=True):
        text = (
            "Package: easyeffects\nVersion: 7.2.3-1\nFilename: pool/main/e/easyeffects/e_amd64.deb\n"
            "Depends: " + ("liblilv-0-0, " if with_lilv else "") + "libc6\n"
            "Recommends: lsp-plugins-lv2, mda-lv2, calf-plugins | zam-plugins, foo\n\n"
            "Package: liblilv-0-0\nVersion: 0.24-1\nFilename: pool/main/l/lilv/l_amd64.deb\n\n"
            "Package: lsp-plugins-lv2\nVersion: 1.2-1\nFilename: pool/main/l/lsp/a_amd64.deb\n"
            "Provides: lv2-plugin\n\n"
            "Package: mda-lv2\nVersion: 1.2-1\nFilename: pool/main/m/mda/b_amd64.deb\n"
            "Provides: lv2-plugin\n\n"
            "Package: calf-plugins\nVersion: 0.90-1\nFilename: pool/main/c/calf/c_amd64.deb\n"
            "Provides: ladspa-plugin, lv2-plugin\n\n"
            "Package: zam-plugins\nVersion: 4.1-1\nFilename: pool/main/z/zam/d_amd64.deb\n"
            "Provides: lv2-plugin\n\n"
            "Package: foo\nVersion: 1-1\nFilename: pool/main/f/foo/f_amd64.deb\n\n"
            "Package: libc6\nVersion: 2.41-1\nFilename: pool/main/g/glibc/libc6_amd64.deb\n"
        )
        idx = AptIndex()
        idx.add_entries(parse_packages_text(text, base_url="http://deb.debian.org/debian"))
        return idx

    def _packages(self, idx):
        res = draft_recipe_from_index(index=idx, package_name="easyeffects", dist="trixie",
                                      host_dist="trixie", sources=default_sources_for_dist("trixie"))
        return load_recipe_text(res.yaml_text).ingredients.packages

    def test_plugins_added_for_lilv_hosts(self):
        pkgs = self._packages(self._index())
        # Every LV2 alternative: EasyEffects loads Calf's Bass Enhancer by its URI.
        for p in ("lsp-plugins-lv2", "mda-lv2", "calf-plugins", "zam-plugins"):
            self.assertIn(p, pkgs)
        self.assertNotIn("foo", pkgs)

    def test_not_added_without_lilv(self):
        self.assertNotIn("mda-lv2", self._packages(self._index(with_lilv=False)))


class TestDraftQtHelpSqlite(unittest.TestCase):
    def _packages(self, with_help=True):
        text = (
            "Package: octave\nVersion: 9.4.0-1\nFilename: pool/main/o/octave/o_amd64.deb\n"
            "Depends: libqt6core6t64, libqt6sql6" + (", libqt6help6" if with_help else "") + "\n\n"
            "Package: libqt6core6t64\nVersion: 6.8.2-1\nFilename: pool/main/q/qt6-base/c_amd64.deb\n\n"
            "Package: libqt6sql6\nVersion: 6.8.2-1\nFilename: pool/main/q/qt6-base/s_amd64.deb\n\n"
            "Package: libqt6sql6-sqlite\nVersion: 6.8.2-1\nFilename: pool/main/q/qt6-base/q_amd64.deb\n\n"
            "Package: libqt6help6\nVersion: 6.8.2-1\nFilename: pool/main/q/qt6-tools/h_amd64.deb\n"
        )
        idx = AptIndex()
        idx.add_entries(parse_packages_text(text, base_url="http://deb.debian.org/debian"))
        res = draft_recipe_from_index(index=idx, package_name="octave", dist="trixie",
                                      host_dist="trixie", sources=default_sources_for_dist("trixie"))
        return load_recipe_text(res.yaml_text).ingredients.packages

    def test_sqlite_driver_for_qt_help(self):
        # Octave's documentation viewer: "Maybe the Qt SQlite module is missing?"
        self.assertIn("libqt6sql6-sqlite", self._packages())

    def test_no_driver_without_qt_help(self):
        self.assertNotIn("libqt6sql6-sqlite", self._packages(with_help=False))


class TestRecipes(unittest.TestCase):
    def test_octave(self):
        r = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Octave.yml")
        self.assertEqual(r.app, "octave")
        self.assertEqual(r.env["OCTAVE_HOME"], "$HERE/usr")
        self.assertFalse(r.binpatch_files)
        self.assertEqual(r.startup_wm_class, "octave-gui")
        self.assertIn("libqt6sql6-sqlite", r.ingredients.packages)

    def test_easyeffects_forky(self):
        r = load_recipe_file(ROOT / "verified_yml/forky_on_trixy/Easyeffects-forky.yml")
        self.assertTrue(r.bundle_libc)
        self.assertEqual(r.startup_wm_class, "easyeffects")
        for p in ("lsp-plugins-lv2", "calf-plugins", "mda-lv2", "zam-plugins"):
            self.assertIn(p, r.ingredients.packages)

    def test_catfish(self):
        r = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Catfish.yml")
        self.assertEqual(r.app, "catfish")
        self.assertIn("../../../../share/catfish", "\n".join(r.script))


if __name__ == "__main__":
    unittest.main()
