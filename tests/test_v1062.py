"""v1.0.62: --draft adds the Qt SQLite driver and programs an app runs from its own
directory (Shotcut's ffmpeg/ffprobe), the smoke test warns about host-provided libraries
this machine lacks, and the Shotcut recipe is the plain draft."""
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apt import AptIndex, PackageEntry
from pydeb2ai.drafter import draft_recipe_from_index, inspect_extracted_deb
from pydeb2ai.recipe import load_recipe_file, load_recipe_text
from pydeb2ai.smoketest import (
    SmokeResult,
    left_to_host_check,
    log_smoke_result,
    missing_host_libraries,
)

ROOT = Path(__file__).resolve().parent.parent
_SOURCES = ["deb http://archive.ubuntu.com/ubuntu resolute main universe"]


def _index(extra_depends=()) -> AptIndex:
    """A small resolute index: a Qt6 video editor and the packages the draft may add."""
    idx = AptIndex()
    names = ["libqt6core6t64", "libqt6gui6", "libqt6sql6", "libqt6sql6-sqlite", "libqt6sql6-psql",
             "libqt6sql6-mysql", "ffmpeg", "mediainfo", "qt6-svg-plugins"]
    entries = [PackageEntry(name=n, version="1.0-1", filename=f"pool/{n}_1.0-1_amd64.deb") for n in names]
    deps = [["libqt6core6t64"], ["libqt6gui6"], ["libqt6sql6"]] + [list(d) for d in extra_depends]
    entries.append(PackageEntry(name="cutter", version="2.0-1", filename="pool/cutter_2.0-1_amd64.deb",
                                depends=deps))
    idx.add_entries(entries)
    return idx


def _inspect(td: str, binary: bytes):
    """Inspect a fake extracted .deb whose usr/bin/cutter holds `binary`."""
    root = Path(td)
    (root / "usr/bin").mkdir(parents=True)
    (root / "usr/bin/cutter").write_bytes(binary)
    return inspect_extracted_deb(root, "cutter")


# Strings as they sit in Shotcut's .rodata: NUL-separated, next to the Qt symbol that
# makes the draft treat the file as one that looks up its own executable.
_SHOTCUT_LIKE = (b"\x7fELF\x00_ZN16QCoreApplication16applicationDirPathEv\x00ffmpeg\x00ffprobe\x00"
                 b"QSQLITE\x00QPSQL\x00ffmpeg failed with\x00")


class TestDraftSiblingProgramsAndSqlDrivers(unittest.TestCase):
    def test_inspection_finds_programs_and_drivers(self):
        with tempfile.TemporaryDirectory() as td:
            insp = _inspect(td, _SHOTCUT_LIKE)
        self.assertEqual(sorted(insp.sibling_programs), ["ffmpeg", "ffprobe"])
        self.assertEqual(sorted(insp.qt_sql_drivers), ["QPSQL", "QSQLITE"])

    def test_program_names_need_own_directory_lookup(self):
        # Without applicationDirPath / /proc/self/exe a bare "ffmpeg" is just a word.
        with tempfile.TemporaryDirectory() as td:
            insp = _inspect(td, b"\x7fELF\x00ffmpeg\x00ffprobe\x00")
        self.assertEqual(insp.sibling_programs, {})

    def test_only_whole_strings_count(self):
        with tempfile.TemporaryDirectory() as td:
            insp = _inspect(td, b"\x7fELF\x00applicationDirPath\x00ffmpeg failed\x00libffmpeg\x00")
        self.assertEqual(insp.sibling_programs, {})

    def test_draft_adds_sqlite_and_ffmpeg_suggests_server_drivers(self):
        with tempfile.TemporaryDirectory() as td:
            insp = _inspect(td, _SHOTCUT_LIKE)
        res = draft_recipe_from_index(_index(), "cutter", "resolute", "trixie", _SOURCES, inspection=insp)
        parsed = load_recipe_text(res.yaml_text)
        pkgs = parsed.ingredients.packages
        self.assertIn("libqt6sql6-sqlite", pkgs)
        self.assertIn("ffmpeg", pkgs)
        self.assertEqual(pkgs.count("ffmpeg"), 1)
        self.assertNotIn("libqt6sql6-psql", pkgs)
        self.assertIn("    # - libqt6sql6-psql", res.yaml_text)
        self.assertNotIn("libqt6sql6-mysql", res.yaml_text)

    def test_nothing_added_when_already_dependencies(self):
        with tempfile.TemporaryDirectory() as td:
            insp = _inspect(td, _SHOTCUT_LIKE)
        idx = _index(extra_depends=[["libqt6sql6-sqlite"], ["ffmpeg"]])
        res = draft_recipe_from_index(idx, "cutter", "resolute", "trixie", _SOURCES, inspection=insp)
        pkgs = load_recipe_text(res.yaml_text).ingredients.packages
        self.assertNotIn("libqt6sql6-sqlite", pkgs)
        self.assertNotIn("ffmpeg", pkgs)

    def test_no_sql_driver_without_qt_sql(self):
        idx = AptIndex()
        idx.add_entries([
            PackageEntry(name="cutter", version="2.0-1", filename="pool/cutter.deb", depends=[["libqt6core6t64"]]),
            PackageEntry(name="libqt6core6t64", version="1", filename="pool/c.deb"),
            PackageEntry(name="libqt6sql6-sqlite", version="1", filename="pool/s.deb"),
        ])
        with tempfile.TemporaryDirectory() as td:
            insp = _inspect(td, b"\x7fELF\x00QSQLITE\x00")
        res = draft_recipe_from_index(idx, "cutter", "resolute", "trixie", _SOURCES, inspection=insp)
        self.assertNotIn("libqt6sql6-sqlite", res.yaml_text)


class TestSmokeMissingHostLibraries(unittest.TestCase):
    _OUT = (
        "[Warning] <MLT> mlt_repository_init: failed to dlopen /a/usr/lib/mlt-7/libmltavformat.so  "
        "(libjack.so.0: cannot open shared object file: No such file or directory)\n"
        "[Warning] <MLT> failed to dlopen /a/usr/lib/mlt-7/libmltrtaudio.so  "
        "(libjack.so.0: cannot open shared object file: No such file or directory)\n"
        "libDeckLinkAPI.so: cannot open shared object file: No such file or directory\n"
    )

    def test_only_host_libraries_reported_once(self):
        found = missing_host_libraries(self._OUT, lambda s: s == "libjack.so.0")
        self.assertEqual(list(found), ["libjack.so.0"])
        self.assertIn("libmltavformat.so", found["libjack.so.0"])

    def test_left_to_host_check(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/lib").mkdir(parents=True)
            (appdir / "usr/lib/libbundled.so.1").write_bytes(b"")
            check = left_to_host_check(appdir, {"libjack.so.0", "libbundled.so.1"}, {"libasound2t64"},
                                       {"libasound2t64"})
            self.assertTrue(check("libjack.so.0"))
            self.assertTrue(check("libasound.so.2"))  # by package, libasound2t64
            self.assertFalse(check("libbundled.so.1"))  # the bundle has it after all
            self.assertFalse(check("libDeckLinkAPI.so"))

    def test_logged_as_warning(self):
        res = SmokeResult(still_running=True, missing_host_libs={"libjack.so.0": "line"})
        with self.assertLogs("pydeb2ai.smoketest", level="WARNING") as cm:
            log_smoke_result(res)
        self.assertTrue(any("libjack.so.0 is left to the host" in m for m in cm.output))


class TestShotcutRecipe(unittest.TestCase):
    def test_recipe_is_the_plain_draft(self):
        path = ROOT / "verified_yml/resolute_on_trixy/Shotcut-resolute.yml"
        recipe = load_recipe_file(path)
        self.assertTrue(recipe.bundle_libc)
        self.assertTrue(recipe.loader_in_bin)
        for pkg in ("shotcut", "libqt6sql6-sqlite", "ffmpeg"):
            self.assertIn(pkg, recipe.ingredients.packages)
        self.assertEqual(recipe.env, {})
        self.assertNotIn("script:", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
