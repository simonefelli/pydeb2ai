"""v1.1.2: gnuplot (no .desktop file, no icon, its command made by update-alternatives)."""
import os
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from pydeb2ai import appdir as appdir_mod
from pydeb2ai.appdir import (
    apply_debian_alternatives,
    ensure_diricon,
    normalize_and_validate_desktop,
    parse_alternatives,
    write_fallback_desktop,
    write_placeholder_icon,
)
from pydeb2ai.drafter import inspect_extracted_deb
from pydeb2ai.packager import extract_version_from_deb_name
from pydeb2ai.recipe import load_recipe_file

ROOT = Path(__file__).resolve().parent.parent

# Debian trixie's gnuplot-qt 6.0.2+dfsg1-1 postinst (comments left out).
GNUPLOT_QT_POSTINST = """#!/bin/sh
set -e

if [ "$1" = "configure" ] || [ "$1" = "abort-upgrade" ] || [ "$1" != "upgrade" ]; then
    update-alternatives --remove gnuplot4 /usr/bin/gnuplot4-qt

    update-alternatives --install /usr/bin/gnuplot gnuplot /usr/bin/gnuplot-qt 100 \\
      --slave /usr/share/man/man1/gnuplot.1.gz gnuplot.1.gz \\
      /usr/share/man/man1/gnuplot-qt.1.gz \\
      --slave /usr/share/gnuplot/gnuplot.gih gnuplot.gih \\
      /usr/share/gnuplot/gnuplot-qt.gih
fi
"""


def _touch(path: Path, data: bytes = b"#!/bin/sh\n", mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path


def _png_size(path: Path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


class ParseAlternativesTest(unittest.TestCase):
    def test_gnuplot_postinst(self):
        self.assertEqual(parse_alternatives(GNUPLOT_QT_POSTINST), [(
            "/usr/bin/gnuplot", "/usr/bin/gnuplot-qt", 100,
            [("/usr/share/man/man1/gnuplot.1.gz", "/usr/share/man/man1/gnuplot-qt.1.gz"),
             ("/usr/share/gnuplot/gnuplot.gih", "/usr/share/gnuplot/gnuplot-qt.gih")],
        )])

    def test_variables_and_remove_calls_are_skipped(self):
        script = ('update-alternatives --install /usr/bin/foo foo /usr/lib/$ARCH/foo 50\n'
                  'update-alternatives --remove foo /usr/bin/foo-old\n'
                  'update-alternatives --quiet --install /usr/bin/bar bar /usr/bin/bar-gtk 20 || true\n')
        self.assertEqual(parse_alternatives(script), [("/usr/bin/bar", "/usr/bin/bar-gtk", 20, [])])


class ApplyAlternativesTest(unittest.TestCase):
    def test_links_made_inside_the_appdir_highest_priority_wins(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/gnuplot-qt")
            _touch(app / "usr/bin/gnuplot-nox")
            _touch(app / "usr/share/gnuplot/gnuplot-qt.gih", b"help", 0o644)
            scripts = {
                "qt.deb": GNUPLOT_QT_POSTINST,
                "nox.deb": "update-alternatives --install /usr/bin/gnuplot gnuplot /usr/bin/gnuplot-nox 10\n",
                # Its program is not in the AppDir, so it cannot win despite the priority.
                "x11.deb": "update-alternatives --install /usr/bin/gnuplot gnuplot /usr/bin/gnuplot-x11 500\n",
            }
            with mock.patch.object(appdir_mod, "read_deb_control_member",
                                   side_effect=lambda deb, name: scripts[deb.name]):
                made = apply_debian_alternatives(app, [Path(n) for n in scripts])
            self.assertEqual(os.readlink(app / "usr/bin/gnuplot"), "gnuplot-qt")
            self.assertEqual(os.readlink(app / "usr/share/gnuplot/gnuplot.gih"), "gnuplot-qt.gih")
            # The man page slave's target was not bundled (prune_docs), so no dangling link.
            self.assertFalse((app / "usr/share/man/man1/gnuplot.1.gz").is_symlink())
            self.assertEqual(made, ["usr/bin/gnuplot -> usr/bin/gnuplot-qt",
                                    "usr/share/gnuplot/gnuplot.gih -> usr/share/gnuplot/gnuplot-qt.gih"])

    def test_existing_file_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/gnuplot-qt")
            real = _touch(app / "usr/bin/gnuplot", b"real")
            with mock.patch.object(appdir_mod, "read_deb_control_member", return_value=GNUPLOT_QT_POSTINST):
                apply_debian_alternatives(app, [Path("qt.deb")])
            self.assertFalse(real.is_symlink())
            self.assertEqual(real.read_bytes(), b"real")


class FallbackDesktopTest(unittest.TestCase):
    def test_terminal_launcher_and_placeholder_icon(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/gnuplot-qt")
            os.symlink("gnuplot-qt", app / "usr/bin/gnuplot")
            _touch(app / "usr/bin/gnuplot-tool-longer")
            desktop = write_fallback_desktop(app, "gnuplot", "gnuplot")
            text = desktop.read_text()
            self.assertEqual(desktop.name, "gnuplot.desktop")
            for line in ("Exec=gnuplot", "Icon=gnuplot", "Terminal=true", "Type=Application",
                         "Categories=Utility;"):
                self.assertIn(line + "\n", text)
            self.assertEqual(_png_size(app / "gnuplot.png"), (256, 256))
            # The rest of the desktop handling accepts it.
            self.assertEqual(normalize_and_validate_desktop(app), app / "gnuplot.desktop")

    def test_prefix_match_when_no_exact_program(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/foo-cli")
            _touch(app / "usr/bin/foo-cli-extra")
            _touch(app / "usr/share/icons/hicolor/48x48/apps/foo.png", b"x", 0o644)
            desktop = write_fallback_desktop(app, "Foo", "foo")
            self.assertIn("Exec=foo-cli\n", desktop.read_text())
            self.assertIn("Name=Foo\n", desktop.read_text())
            # The package's own icon is used later by ensure_diricon; no placeholder.
            self.assertFalse((app / "foo.png").exists())

    def test_nothing_written_when_a_desktop_file_exists(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/gnuplot")
            _touch(app / "usr/share/applications/x.desktop", b"[Desktop Entry]\n", 0o644)
            self.assertIsNone(write_fallback_desktop(app, "gnuplot", "gnuplot"))
            self.assertFalse((app / "gnuplot.desktop").exists())

    def test_no_program_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/other")
            with self.assertRaises(RuntimeError) as err:
                write_fallback_desktop(app, "gnuplot", "gnuplot")
            self.assertIn("usr/bin/gnuplot*", str(err.exception))


class PlaceholderIconTest(unittest.TestCase):
    def test_valid_rgba_png(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.png"
            write_placeholder_icon(out)
            data = out.read_bytes()
            self.assertEqual(_png_size(out), (256, 256))
            self.assertEqual(data[24:26], b"\x08\x06")  # 8-bit RGBA
            idat_len = struct.unpack(">I", data[33:37])[0]
            raw = zlib.decompress(data[41:41 + idat_len])
            self.assertEqual(len(raw), 256 * (1 + 256 * 4))

    def test_missing_icon_gets_placeholder_and_warning(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            desktop = app / "a.desktop"
            desktop.write_text("[Desktop Entry]\nIcon=nothere\n")
            with self.assertLogs("pydeb2ai.appdir", level="WARNING") as cm:
                ensure_diricon(app, desktop)
            self.assertTrue((app / "nothere.png").is_file())
            self.assertIn("placeholder", cm.output[0])


class VersionAndDraftTest(unittest.TestCase):
    def test_numbered_repack_markers(self):
        self.assertEqual(extract_version_from_deb_name("gnuplot_6.0.2+dfsg1-1_all.deb"), "6.0.2")
        self.assertEqual(extract_version_from_deb_name("shotcut_26.1.30+ds-2ubuntu1_amd64.deb"), "26.1.30")
        self.assertEqual(extract_version_from_deb_name("foo_1.4+repack2-1_amd64.deb"), "1.4")
        self.assertEqual(extract_version_from_deb_name("foo_1.0+dsx-1_amd64.deb"), "1.0+dsx")

    def test_inspection_lists_desktop_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/gnuplot-qt", b"\x7fELF\0/usr/share/gnuplot/gnuplot/6.0\0")
            self.assertEqual(inspect_extracted_deb(root, "gnuplot-qt").desktop_files, [])
            _touch(root / "usr/share/applications/org.x.Y.desktop", b"[Desktop Entry]\nIcon=y\n", 0o644)
            self.assertEqual(inspect_extracted_deb(root, "y").desktop_files,
                             ["usr/share/applications/org.x.Y.desktop"])

    def test_gnuplot_recipe(self):
        recipe = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Gnuplot.yml")
        self.assertEqual(recipe.app, "gnuplot")
        # No binpatch: AppRun must not cd into usr/ for a program that takes file names at its prompt.
        self.assertFalse(recipe.effective_chdir_usr)
        for key in ("GNUPLOT_DRIVER_DIR", "GNUHELP", "GNUPLOT_PS_DIR", "GNUPLOT_LIB", "QT_PLUGIN_PATH"):
            self.assertTrue(recipe.env[key].startswith("$HERE/usr/"), key)

    def test_genius_recipe(self):
        recipe = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Genius.yml")
        self.assertEqual(recipe.app, "genius")
        # Its library is only found through the compiled-in /usr path.
        self.assertTrue(recipe.binpatch)

    def test_gnome_genius_recipe(self):
        recipe = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Gnome-genius.yml")
        self.assertEqual(recipe.app, "gnome-genius")
        self.assertTrue(recipe.binpatch)
        # The class the user's smoke test saw (WM_CLASS gnome-genius/Gnome-genius).
        self.assertEqual(recipe.startup_wm_class, "Gnome-genius")


if __name__ == "__main__":
    unittest.main()
