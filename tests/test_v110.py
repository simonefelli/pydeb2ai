"""v1.1.0: the version number is the same everywhere a release states it."""
import re
import unittest
from pathlib import Path

from pydeb2ai import __version__

ROOT = Path(__file__).resolve().parent.parent


class VersionConsistencyTest(unittest.TestCase):
    """`__init__.__version__` is the source; the docs must follow it."""

    def test_manual_states_the_version(self):
        text = (ROOT / "manual.md").read_text(encoding="utf-8")
        self.assertIn("**Version:** `%s`" % __version__, text)
        self.assertIn("unzip pydeb2ai-v%s.zip" % __version__, text)
        self.assertIn("Print `pydeb2ai v%s`" % __version__, text)

    def test_ai_log_current_state_and_last_section(self):
        text = (ROOT / "ai_log.md").read_text(encoding="utf-8")
        self.assertIn("## Current State (v%s," % __version__, text)
        sections = re.findall(r"^## v(\d+\.\d+\.\d+) ", text, re.M)
        self.assertEqual(sections[-1], __version__)

    def test_changelog_has_an_entry(self):
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        first = re.search(r"^## \[?v?(\d+\.\d+\.\d+)", text, re.M)
        self.assertIsNotNone(first)
        self.assertEqual(first.group(1), __version__)


if __name__ == "__main__":
    unittest.main()
