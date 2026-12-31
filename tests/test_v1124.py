"""v1.1.24: output files under chdir_usr, gnuplot/htmldoc drafts, and data/extras."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apprun import _sh_chdir_usr
from pydeb2ai.apt import AptIndex, PackageEntry
from pydeb2ai.drafter import _SELF_LOCATING_APPS, _upstream_series, draft_recipe_from_index
from pydeb2ai.lists import DATA_DIR, known_extras, read_list_sections
from pydeb2ai.recipe import load_recipe_text

SOURCES = ["deb https://deb.debian.org/debian trixie main"]


def _run_snippet(cwd: Path, here: Path, args):
    """Run the chdir_usr snippet in `cwd` and return the arguments it passes on."""
    script = (f'HERE="{here}"\n' + _sh_chdir_usr() +
              'for a in "$@"; do printf "%s\\n" "$a"; done\n')
    out = subprocess.run(["sh", "-c", script, "sh"] + list(args), cwd=str(cwd),
                         check=True, capture_output=True, text=True).stdout
    return out.splitlines()


class ChdirUsrOutputFiles(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name).resolve()
        (self.root / "app/usr").mkdir(parents=True)
        (self.root / "sub").mkdir()
        (self.root / "in.html").write_text("x")

    def tearDown(self):
        self._td.cleanup()

    def test_snippet_is_posix_sh(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as fh:
            fh.write(_sh_chdir_usr())
        try:
            subprocess.run(["sh", "-n", fh.name], check=True)
        finally:
            os.unlink(fh.name)

    def test_output_option_values_become_absolute(self):
        r = str(self.root)
        got = _run_snippet(self.root, self.root / "app", [
            "-f", "a.pdf", "in.html", "-o", "out.png", "-o", "sub/x.png", "--output=o.pdf",
            "--outfile=sub/q.ps", "-f", "sub/b.pdf"])
        self.assertEqual(got, [
            "-f", f"{r}/a.pdf", f"{r}/in.html", "-o", f"{r}/out.png", "-o", f"{r}/sub/x.png",
            f"--output={r}/o.pdf", f"--outfile={r}/sub/q.ps", "-f", f"{r}/sub/b.pdf"])

    def test_other_values_pass_through(self):
        args = ["-f", "force", "-o", "nodir/x.png", "-o", "key=val", "-o", "a,b", "-t", "pdf14",
                "--output=", "-o", "", "/abs/path", "--", "name"]
        self.assertEqual(_run_snippet(self.root, self.root / "app", args), args)


class GnuplotHtmldocDrafts(unittest.TestCase):
    def test_series(self):
        self.assertEqual(_upstream_series("6.0.2+dfsg1-1"), "6.0")
        self.assertEqual(_upstream_series("1:2.5-3"), "2.5")
        self.assertEqual(_upstream_series("7"), "7.0")

    def test_table_has_the_apps(self):
        for name in ("gnuplot", "gnuplot-qt", "gnuplot-x11", "gnuplot-nox"):
            self.assertIn("GNUPLOT_LIB", _SELF_LOCATING_APPS[name][0])
        self.assertEqual(set(_SELF_LOCATING_APPS["htmldoc"][0]), {"HTMLDOC_DATA", "HTMLDOC_HELP"})

    def test_htmldoc_draft_has_no_binpatch_files(self):
        from pydeb2ai.drafter import DebInspection
        idx = AptIndex()
        idx.add_entries([PackageEntry(name="htmldoc", version="1.9.20-1",
                                      filename="pool/main/h/htmldoc/htmldoc_1.9.20-1_amd64.deb")])
        insp = DebInspection(hardcoded_usr_paths=["usr/bin/htmldoc"])
        text = draft_recipe_from_index(idx, "htmldoc", "trixie", "trixie", SOURCES, inspection=insp,
                                       extras_path=Path("/nonexistent")).yaml_text
        self.assertNotIn("binpatch_files", text.replace("# No binpatch_files", ""))
        self.assertIn('HTMLDOC_DATA: "$HERE/usr/share/htmldoc"', text)
        self.assertIn('HTMLDOC_HELP: "$HERE/usr/share/doc/htmldoc"', text)


    def test_cross_release_self_locating_keeps_folder(self):
        from pydeb2ai.drafter import DebInspection
        idx = AptIndex()
        idx.add_entries([PackageEntry(name="gnuplot", version="6.0.6+dfsg2-2",
                                      filename="pool/main/g/gnuplot/gnuplot_6.0.6+dfsg2-2_amd64.deb")])
        insp = DebInspection(hardcoded_usr_paths=["usr/bin/gnuplot-qt"])
        text = draft_recipe_from_index(idx, "gnuplot", "forky", "trixie", SOURCES, inspection=insp,
                                       extras_path=Path("/nonexistent")).yaml_text
        self.assertIn("chdir_usr: false", text)
        self.assertIn('GNUPLOT_LIB: "$HERE/usr/share/gnuplot/gnuplot/6.0"', text)
        native = draft_recipe_from_index(idx, "gnuplot", "trixie", "trixie", SOURCES, inspection=insp,
                                         extras_path=Path("/nonexistent")).yaml_text
        self.assertNotIn("chdir_usr", native)


class KnownExtras(unittest.TestCase):
    def _index(self, names):
        idx = AptIndex()
        idx.add_entries([PackageEntry(name="xsane", version="0.999-12",
                                      filename="pool/main/x/xsane/xsane_0.999-12_amd64.deb",
                                      depends=[["glib-networking"]])]
                        + [PackageEntry(name=n, version="1.0-1", filename=f"pool/main/x/{n}_1.0-1_amd64.deb")
                           for n in names])
        return idx

    def _draft(self, extras_text, names):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "extras"
            path.write_text(extras_text)
            return draft_recipe_from_index(self._index(names), "xsane", "trixie", "trixie", SOURCES,
                                           extras_path=path).yaml_text

    def test_entries_of_every_kind(self):
        text = self._draft(
            "[xsane]\ntesseract-ocr  # OCR\n+glib-networking\n!bubblewrap\nmissing-pkg\n"
            "TESSDATA_PREFIX=$HERE/usr/share/tesseract-ocr/5/tessdata\nX_DIR=$HERE/usr/lib/{triplet}/x\n"
            "[other]\nnot-for-xsane\n",
            ["tesseract-ocr", "glib-networking", "bubblewrap", "not-for-xsane"])
        recipe = load_recipe_text(text)
        self.assertIn("tesseract-ocr", recipe.ingredients.packages)
        self.assertNotIn("missing-pkg", recipe.ingredients.packages)
        self.assertNotIn("not-for-xsane", text)
        self.assertIn("glib-networking", recipe.ingredients.include_debs)
        # A dependency is not repeated in packages:, only bundled through include_debs.
        self.assertNotIn("glib-networking", recipe.ingredients.packages)
        self.assertIn("bubblewrap", recipe.ingredients.exclude)
        self.assertIn('TESSDATA_PREFIX: "$HERE/usr/share/tesseract-ocr/5/tessdata"', text)
        self.assertIn('X_DIR: "$HERE/usr/lib/x86_64-linux-gnu/x"', text)
        self.assertIn("# Note     : Known extras from data/extras", text)

    def test_no_section_no_note(self):
        text = self._draft("[other]\nfoo\n", [])
        self.assertNotIn("Known extras", text)

    def test_shipped_file_parses(self):
        sections = read_list_sections(DATA_DIR / "extras")
        for app in ("brasero", "xsane", "kdenlive", "sigil", "pdfarranger"):
            self.assertTrue(sections.get(app), app)
        for app, entries in sections.items():
            for entry in entries:
                self.assertRegex(entry, r"^([+!]?[a-z0-9][a-z0-9.+-]*|[A-Z_][A-Z0-9_]*=.+)$", (app, entry))
        self.assertIn("sane-airscan", known_extras("Xsane"))
        self.assertEqual(known_extras("no-such-app"), [])


if __name__ == "__main__":
    unittest.main()
