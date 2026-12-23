"""v1.0.57: `[section]` headers in the exclude lists; the code reads its categories from them."""
import collections
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai import lists
from pydeb2ai.appdir import LIBC_LIBS
from pydeb2ai.apt import LIBC_DEBS, read_list_file
from pydeb2ai.hostcheck import HOST_ONLY_DEBS, HOST_ONLY_SONAMES, _auto_keepable

_DATA = Path(__file__).resolve().parent.parent / "data"


class TestListParsing(unittest.TestCase):
    def test_sections_comments_and_entries_before_a_header(self):
        text = "# header\nearly\n\n[Glibc]  # rule\nlibc6\nlibc-bin # inline\n[other]\nx\n[glibc]\nmore\n"
        self.assertEqual(lists.parse_list_text(text),
                         {"": ["early"], "glibc": ["libc6", "libc-bin", "more"], "other": ["x"]})

    def test_read_list_file_skips_headers(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "list"
            path.write_text("[a]\nfoo # c\n[b]\nbar\n", encoding="utf-8")
            self.assertEqual(read_list_file(path), ["foo", "bar"])
            self.assertEqual(lists.read_list_sections(path), {"": [], "a": ["foo"], "b": ["bar"]})
        self.assertEqual(lists.read_list_sections(Path("/nonexistent/list")), {"": []})

    def test_missing_section_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "excludelist").write_text("libGL.so.1\n", encoding="utf-8")
            (Path(td) / "excludedeblist").write_text("[graphics]\nlibegl1\n", encoding="utf-8")
            with mock.patch.object(lists, "DATA_DIR", Path(td)):
                lists._sections.cache_clear()
                try:
                    self.assertEqual(lists.glibc_libs(), lists._DEFAULT_GLIBC_LIBS)
                    self.assertEqual(lists.host_only_libs(), lists._DEFAULT_HOST_ONLY_LIBS)
                    self.assertEqual(lists.host_only_debs(), frozenset({"libegl1"}))
                finally:
                    lists._sections.cache_clear()


class TestShippedLists(unittest.TestCase):
    def test_every_entry_in_exactly_one_section(self):
        for name in ("excludedeblist", "excludelist"):
            sections = lists.read_list_sections(_DATA / name)
            self.assertEqual(sections[""], [], f"{name}: entries before the first section")
            counts = collections.Counter(e for entries in sections.values() for e in entries)
            self.assertEqual([e for e, n in counts.items() if n > 1], [], name)

    def test_rule_sections_exist_and_match_the_defaults(self):
        deb = lists.read_list_sections(_DATA / "excludedeblist")
        lib = lists.read_list_sections(_DATA / "excludelist")
        self.assertEqual(frozenset(deb["glibc"]), lists._DEFAULT_GLIBC_DEBS)
        self.assertEqual(frozenset(deb["graphics"]), lists._DEFAULT_GRAPHICS_DEBS)
        self.assertEqual(frozenset(lib["glibc"]), lists._DEFAULT_GLIBC_LIBS)
        self.assertEqual(frozenset(lib["graphics"] + lib["audio"]), lists._DEFAULT_HOST_ONLY_LIBS)

    def test_code_uses_the_sections(self):
        self.assertEqual(LIBC_DEBS, {"libc6", "libc-bin"})
        self.assertIn("libmvec.so.1", LIBC_LIBS)
        self.assertNotIn("libstdc++.so.6", LIBC_LIBS)
        self.assertIn("libGLESv2.so.2", HOST_ONLY_SONAMES)
        self.assertIn("libpipewire-0.3.so.0", HOST_ONLY_SONAMES)
        self.assertIn("mesa-libgallium", HOST_ONLY_DEBS)

    def test_host_check_never_bundles_drivers_glibc_or_dev_packages(self):
        for pkg in ("libegl1", "libgbm1", "libc6", "libc6-dev", "libc-bin"):
            self.assertFalse(_auto_keepable(pkg, False), pkg)
        for pkg in ("libgpg-error0", "libpango-1.0-0", "zlib1g"):
            self.assertTrue(_auto_keepable(pkg, False), pkg)


if __name__ == "__main__":
    unittest.main()
