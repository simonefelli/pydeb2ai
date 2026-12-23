"""v1.1.1: Links2 (an XPM-only icon) and a shorter, clearer packaging-tool failure."""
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


class Links2RecipeTest(unittest.TestCase):
    def test_recipe(self):
        recipe = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Links2.yml")
        self.assertEqual(recipe.app, "links2")
        self.assertEqual(recipe.startup_wm_class, "Links")
        self.assertEqual(recipe.ingredients.packages, ["links2"])
        self.assertFalse(recipe.bundle_libc)


if __name__ == "__main__":
    unittest.main()
