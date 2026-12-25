"""v1.1.8: lessons from 30 difficult apps of the Anylinux-AppImages list drafted with a
plain --draft: GStreamer plugins in native builds, data paths in Python modules,
launcher scripts in usr/games, the KDE QML style, qmmp's plugin dir, the .desktop
ranking, Python errors in the smoke test, and indexes read by hash while a mirror syncs."""
import hashlib
import lzma
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai import apt
from pydeb2ai.apt import AptIndex, parse_packages_text, read_index_dir
from pydeb2ai.appdir import _desktop_rank, copy_desktop_files
from pydeb2ai.drafter import (_SELF_LOCATING_APPS, default_sources_for_dist,
                              draft_recipe_from_index, inspect_extracted_deb,
                              python_literal_script_lines)
from pydeb2ai.recipe import load_recipe_text
from pydeb2ai.smoketest import SmokeResult, last_python_error, quit_early_warning


def _index(text):
    idx = AptIndex()
    idx.add_entries(parse_packages_text(text, base_url="http://deb.debian.org/debian"))
    return idx


def _draft(text, pkg):
    res = draft_recipe_from_index(index=_index(text), package_name=pkg, dist="trixie",
                                  host_dist="trixie", sources=default_sources_for_dist("trixie"))
    return res, load_recipe_text(res.yaml_text)


def _pkg(name, depends="", source=""):
    out = f"Package: {name}\nVersion: 1-1\nFilename: pool/main/x/{name}_amd64.deb\n"
    if source:
        out += f"Source: {source}\n"
    if depends:
        out += f"Depends: {depends}\n"
    return out + "\n"


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)


class TestNativeGstreamer(unittest.TestCase):
    TEXT = (
        _pkg("lollypop", "python3, gir1.2-gstreamer-1.0, libgtk-3-0t64")
        + _pkg("python3") + _pkg("gir1.2-gstreamer-1.0", "libgstreamer1.0-0")
        + _pkg("libgstreamer1.0-0") + _pkg("libgtk-3-0t64")
        + "".join(_pkg(p) for p in ("gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good",
                                     "gstreamer1.0-libav", "gstreamer1.0-gl",
                                     "gstreamer1.0-pulseaudio", "gstreamer1.0-gtk3"))
    )

    def test_gstreamer_through_gi_gets_plugins_and_paths(self):
        res, recipe = _draft(self.TEXT, "lollypop")
        for p in ("gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good", "gstreamer1.0-gtk3"):
            self.assertIn(p, recipe.ingredients.packages)
        self.assertIn("gstreamer1.0-plugins-base", recipe.ingredients.include_debs)
        self.assertEqual(recipe.ingredients.packages.count("gstreamer1.0-plugins-base"), 1)
        self.assertIn("GST_PLUGIN_SYSTEM_PATH_1_0", res.yaml_text)
        self.assertIn("GST_PLUGIN_SCANNER_1_0", res.yaml_text)

    def test_no_gstreamer_no_plugins(self):
        text = _pkg("app", "libgtk-3-0t64") + _pkg("libgtk-3-0t64") + _pkg("gstreamer1.0-plugins-base")
        res, recipe = _draft(text, "app")
        self.assertNotIn("gstreamer1.0-plugins-base", recipe.ingredients.packages)
        self.assertNotIn("GST_", res.yaml_text)


class TestKdeQmlStyle(unittest.TestCase):
    def test_plasma_integration_brings_org_kde_desktop(self):
        text = (_pkg("haruna", "libqt6core6t64, libqt6qml6, libkf6iconthemes6")
                + _pkg("libqt6core6t64") + _pkg("libqt6qml6") + _pkg("libkf6iconthemes6")
                + _pkg("plasma-integration") + _pkg("qml6-module-org-kde-desktop"))
        _res, recipe = _draft(text, "haruna")
        self.assertIn("plasma-integration", recipe.ingredients.packages)
        self.assertIn("qml6-module-org-kde-desktop", recipe.ingredients.packages)

    def test_widgets_app_without_qml_does_not(self):
        text = (_pkg("kapp", "libqt6core6t64, libkf6iconthemes6") + _pkg("libqt6core6t64")
                + _pkg("libkf6iconthemes6") + _pkg("plasma-integration")
                + _pkg("qml6-module-org-kde-desktop"))
        _res, recipe = _draft(text, "kapp")
        self.assertNotIn("qml6-module-org-kde-desktop", recipe.ingredients.packages)


class TestOwnFilesRelocated(unittest.TestCase):
    def test_python_constant_naming_own_data_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/lib/python3/dist-packages/gsecrets/const.py",
                   b'PKGDATADIR = "/usr/share/secrets"\nPKCS11 = "/usr/lib/x86_64-linux-gnu/opensc.so"\n'
                   b"# see /usr/share/secrets for data\n")
            _touch(root / "usr/lib/python3/dist-packages/gsecrets/other.py",
                   b'X = "/usr/share/not-shipped"\n')
            _touch(root / "usr/lib/python3/dist-packages/gsecrets/__pycache__/const.cpython-313.py",
                   b'PKGDATADIR = "/usr/share/secrets"\n')
            _touch(root / "usr/share/secrets/resources.gresource", b"x")
            insp = inspect_extracted_deb(root, "secrets")
            rel = "usr/lib/python3/dist-packages/gsecrets/const.py"
            self.assertEqual(insp.python_data_paths, {rel: ["/usr/share/secrets"]})
            # Not a binpatch target: AppRun keeps the caller's folder.
            self.assertNotIn(rel, insp.hardcoded_usr_paths)

    def test_script_lines_rewrite_both_quote_styles(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            mod = appdir / "usr/lib/python3/dist-packages/catfish_lib/defs.py"
            _touch(mod, b"A = '/usr/share/catfish'\nB = \"/usr/share/catfish\"\nC = '/usr/share/catfishX'\n"
                        b"import os\nJ = os.path.join(os.path.dirname(__file__), A)\n")
            (appdir / "usr/share/catfish").mkdir(parents=True)
            lines = python_literal_script_lines("usr/lib/python3/dist-packages/catfish_lib/defs.py",
                                                ["/usr/share/catfish"])
            for line in lines:
                subprocess.run(["bash", "-ec", line], cwd=appdir, check=True)
            ns = {"__file__": str(mod)}
            exec(compile(mod.read_text(), str(mod), "exec"), ns)
            want = os.path.realpath(appdir / "usr/share/catfish")
            for key in ("A", "B", "J"):
                self.assertEqual(os.path.realpath(ns[key]), want, key)
            self.assertEqual(ns["C"], "/usr/share/catfishX")

    def test_draft_writes_script_section(self):
        from pydeb2ai.drafter import DebInspection
        text = _pkg("secrets", "python3, libgtk-4-1") + _pkg("python3") + _pkg("libgtk-4-1")
        insp = DebInspection(python_data_paths={
            "usr/lib/python3/dist-packages/gsecrets/const.py": ["/usr/share/secrets"]})
        res = draft_recipe_from_index(index=_index(text), package_name="secrets", dist="trixie",
                                      host_dist="trixie", sources=default_sources_for_dist("trixie"),
                                      inspection=insp)
        recipe = load_recipe_text(res.yaml_text)
        self.assertEqual(len(recipe.script), 1)
        self.assertIn("../../../../share/secrets", recipe.script[0])
        self.assertNotIn("binpatch_files", res.yaml_text)

    def test_launcher_script_in_usr_games(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/games/luanti",
                   b'#!/bin/sh\nset -eu\nexec /usr/libexec/luanti/luanti "$@"\n', 0o755)
            _touch(root / "usr/libexec/luanti/luanti", b"\x7fELF" + b"\0" * 60, 0o755)
            _touch(root / "usr/games/notexec", b"#!/bin/sh\nexec /usr/libexec/luanti/luanti\n", 0o644)
            insp = inspect_extracted_deb(root, "luanti")
            self.assertIn("usr/games/luanti", insp.hardcoded_usr_paths)
            self.assertEqual(insp.usr_strings["usr/games/luanti"], ["/usr/libexec/luanti"])
            self.assertNotIn("usr/games/notexec", insp.hardcoded_usr_paths)

    def test_usr_bin_script_naming_own_libexec_program(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/tool", b"#!/bin/sh\nexec /usr/libexec/tool/real\n", 0o755)
            _touch(root / "usr/bin/host", b"#!/bin/sh\nexec /usr/libexec/polkit-agent\n", 0o755)
            _touch(root / "usr/libexec/tool/real", b"\x7fELF" + b"\0" * 60, 0o755)
            insp = inspect_extracted_deb(root, "tool")
            self.assertIn("usr/bin/tool", insp.hardcoded_usr_paths)
            self.assertNotIn("usr/bin/host", insp.hardcoded_usr_paths)


class TestQmmp(unittest.TestCase):
    def test_self_locating(self):
        env, _why = _SELF_LOCATING_APPS["qmmp"]
        self.assertEqual(env, {"QMMP_PLUGINS": "$HERE/usr/lib/qmmp/plugins"})


class TestDesktopRank(unittest.TestCase):
    def test_settings_page_whose_program_is_missing_loses(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            apps = appdir / "usr/share/applications"
            apps.mkdir(parents=True)
            kcm = apps / "kcm_kdeconnect.desktop"
            kcm.write_text("[Desktop Entry]\nType=Application\nExec=systemsettings kcm_kdeconnect\nNoDisplay=true\n")
            app = apps / "org.kde.kdeconnect.app.desktop"
            app.write_text("[Desktop Entry]\nType=Application\nExec=kdeconnect-app\n")
            envd = apps / "zz.desktop"
            envd.write_text("[Desktop Entry]\nType=Application\nExec=env A=1 kdeconnect-app %U\n")
            _touch(appdir / "usr/bin/kdeconnect-app", b"x", 0o755)
            ranked = sorted([kcm, app], key=lambda p: _desktop_rank(p, "kdeconnect", appdir))
            self.assertEqual(ranked, [app, kcm])
            # `env VAR=value prog` is followed to the program, which the AppDir has.
            self.assertEqual(_desktop_rank(envd, "kdeconnect", appdir)[2], 0)
            self.assertEqual(_desktop_rank(kcm, "kdeconnect", appdir)[2], 1)
            # A short web shortcut elsewhere in the tree, without Exec=, loses too.
            amg = appdir / "usr/share/kf6/searchproviders/amg.desktop"
            amg.parent.mkdir(parents=True)
            amg.write_text("[Desktop Entry]\nType=Service\nName=AMG\nKeys=amg\n")
            ranked = sorted([amg, kcm, app], key=lambda p: _desktop_rank(p, "kdeconnect", appdir))
            self.assertEqual(ranked, [app, kcm, amg])
            # Without the AppDir the old order (by NoDisplay, then length) is kept.
            self.assertEqual(sorted([kcm, app], key=lambda p: _desktop_rank(p, "kdeconnect"))[0], app)

    def test_root_copy_skips_settings_page(self):
        # copy_desktop_files put kcm_kdeconnect.desktop (suffix "kdeconnect.desktop") at the
        # root, and the root file always wins; it must be skipped so the ranking decides.
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            apps = appdir / "usr/share/applications"
            apps.mkdir(parents=True)
            (apps / "kcm_kdeconnect.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=KDE Connect\nExec=systemsettings kcm_kdeconnect\n")
            (apps / "org.kde.kdeconnect.app.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=KDE Connect\nExec=kdeconnect-app\nIcon=kdeconnect\nCategories=Qt;KDE;Network;\n")
            _touch(appdir / "usr/bin/kdeconnect-app", b"x", 0o755)
            copy_desktop_files(appdir, "kdeconnect")
            self.assertEqual(list(appdir.glob("*.desktop")), [])
            (apps / "kdeconnect.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=KDE Connect\nExec=kdeconnect-app\n")
            copy_desktop_files(appdir, "kdeconnect")
            self.assertEqual([p.name for p in appdir.glob("*.desktop")], ["kdeconnect.desktop"])


class TestSmokePythonError(unittest.TestCase):
    OUT = ("Gtk-WARNING: something\nTraceback (most recent call last):\n"
           '  File "/x/usr/bin/secrets", line 50, in main\n    resource = Gio.resource_load(p)\n'
           "gi.repository.GLib.GError: g-file-error-quark: Failed to open file\n")

    def test_last_python_error(self):
        self.assertEqual(last_python_error(self.OUT),
                         "gi.repository.GLib.GError: g-file-error-quark: Failed to open file")
        self.assertEqual(last_python_error("all fine\n"), "")

    def test_gui_app_quitting_after_traceback_warns(self):
        res = SmokeResult(exit_code=0, python_error="AttributeError: x")
        self.assertIn("Python error", quit_early_warning(res))
        res.terminal_app = True
        self.assertEqual(quit_early_warning(res), "")

    def test_gui_app_quitting_without_window_warns(self):
        res = SmokeResult(exit_code=0, window_checked=True, desktop_id="org.x.App")
        self.assertIn("without showing a window", quit_early_warning(res))
        res.still_running = True
        self.assertEqual(quit_early_warning(res), "")


class TestIndexByHash(unittest.TestCase):
    def test_stale_file_replaced_by_by_hash_copy(self):
        good = lzma.compress(b"Package: a\nVersion: 1\nFilename: pool/a.deb\n\n")
        stale = lzma.compress(b"Package: old\nVersion: 0\nFilename: pool/o.deb\n\n")
        url = "https://m/debian/dists/x/main/binary-amd64/Packages.xz"
        sha = hashlib.sha256(good).hexdigest()
        served = {url: stale, f"https://m/debian/dists/x/main/binary-amd64/by-hash/SHA256/{sha}": good}
        with mock.patch.object(apt, "_http_get_bytes", side_effect=lambda u, errors=None: served.get(u)):
            entries, _why = read_index_dir("https://m/debian/dists/x/main/binary-amd64",
                                           "https://m/debian", expected={url: sha})
        self.assertEqual([e.name for e in entries], ["a"])

    def test_no_by_hash_copy_still_stops(self):
        stale = lzma.compress(b"Package: old\n\n")
        url = "https://m/debian/dists/x/main/binary-amd64/Packages.xz"
        with mock.patch.object(apt, "_http_get_bytes", side_effect=lambda u, errors=None: stale if u == url else None):
            with self.assertRaises(apt.ReleaseVerificationError):
                read_index_dir("https://m/debian/dists/x/main/binary-amd64", "https://m/debian",
                               expected={url: "0" * 64})


if __name__ == "__main__":
    unittest.main()
