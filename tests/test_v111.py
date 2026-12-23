"""v1.1.1: Links2 (an XPM-only icon) and a shorter, clearer packaging-tool failure."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai.packager import _raise_tool_failure
from pydeb2ai.recipe import load_recipe_file

ROOT = Path(__file__).resolve().parent.parent

# The end of appimagetool's output in the user's failed Links2 build.
LINKS2_TAIL = "\n".join(
    [f"/AppDir/usr/lib/x86_64-linux-gnu/lib{i}.so used for determining architecture x86_64" for i in range(140)]
    + [
        "Using architecture x86_64",
        "Using app name extracted from desktop file: Links_2",
        "/AppDir should be packaged as Links_2-2.29.glibc2.38-x86_64.AppImage",
        "links2{.png,.svg,.xpm} defined in desktop file but not found",
        "For example, you could put a 256x256 pixel png into",
        "/AppDir/links2.png",
    ]
)


class ToolFailureTest(unittest.TestCase):
    def test_only_the_tail_is_error_and_the_message_names_the_cause(self):
        with self.assertLogs("pydeb2ai.packager", level="DEBUG") as cm:
            with self.assertRaises(RuntimeError) as err:
                _raise_tool_failure("appimagetool", 1, LINKS2_TAIL)
        self.assertEqual(
            str(err.exception),
            "appimagetool failed with exit code 1: links2{.png,.svg,.xpm} defined in desktop file but not found",
        )
        errors = [m for m in cm.output if m.startswith("ERROR")]
        self.assertEqual(len(errors), 7)  # the "last 6 of 146" line + 6 lines
        self.assertIn("last 6 of 146 output lines", errors[0])
        debug = [m for m in cm.output if m.startswith("DEBUG")]
        self.assertEqual(len(debug), 146)

    def test_short_output_has_no_header_and_uses_last_line(self):
        with self.assertLogs("pydeb2ai.packager", level="ERROR") as cm:
            with self.assertRaises(RuntimeError) as err:
                _raise_tool_failure("appimagetool", 2, "mksquashfs: disk full\n")
        self.assertEqual(str(err.exception), "appimagetool failed with exit code 2: mksquashfs: disk full")
        self.assertEqual(len(cm.output), 1)

    def test_no_output(self):
        with self.assertRaises(RuntimeError) as err:
            _raise_tool_failure("appimagetool", 3, "")
        self.assertEqual(str(err.exception), "appimagetool failed with exit code 3")


class OpenSSLDirTest(unittest.TestCase):
    def test_links_added_when_libcrypto_is_bundled(self):
        from pydeb2ai.appdir import link_openssl_dir
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            lib = appdir / "usr/lib/x86_64-linux-gnu"
            lib.mkdir(parents=True)
            (lib / "libcrypto.so.3").write_bytes(b"\x7fELF")
            # An entry the openssl package already put there stays as it is.
            (appdir / "usr/lib/ssl").mkdir()
            (appdir / "usr/lib/ssl/openssl.cnf").write_text("own", encoding="utf-8")
            made = link_openssl_dir(appdir)
            self.assertEqual(made, ["usr/lib/ssl/certs", "usr/lib/ssl/cert.pem", "usr/lib/ssl/private"])
            ssl = appdir / "usr/lib/ssl"
            self.assertEqual(os.readlink(ssl / "certs"), "/etc/ssl/certs")
            self.assertEqual(os.readlink(ssl / "cert.pem"), "/etc/ssl/certs/ca-certificates.crt")
            self.assertEqual((ssl / "openssl.cnf").read_text(encoding="utf-8"), "own")
            self.assertEqual(link_openssl_dir(appdir), [])

    def test_nothing_without_libcrypto(self):
        from pydeb2ai.appdir import link_openssl_dir
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/lib/x86_64-linux-gnu").mkdir(parents=True)
            self.assertEqual(link_openssl_dir(appdir), [])
            self.assertFalse((appdir / "usr/lib/ssl").exists())


class Links2RecipeTest(unittest.TestCase):
    def test_recipe(self):
        recipe = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Links2.yml")
        self.assertEqual(recipe.app, "links2")
        self.assertEqual(recipe.startup_wm_class, "Links")
        self.assertEqual(recipe.ingredients.packages, ["links2"])
        self.assertFalse(recipe.bundle_libc)


if __name__ == "__main__":
    unittest.main()
