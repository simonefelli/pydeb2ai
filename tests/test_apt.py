import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apt import (
    AptIndex,
    AptResolver,
    acquire_recipe_debs,
    index_local_deb,
    load_excludedeblist,
    parse_dep_field,
    parse_packages_text,
    parse_source_line,
)


SAMPLE_INDEX = """Package: qgis
Version: 3.40.6+dfsg-1
Filename: pool/main/q/qgis/qgis_3.40.6+dfsg-1_amd64.deb
Depends: python3, libfoo1

Package: qgis
Version: 1:3.44.16+18trixie
Filename: pool/main/q/qgis/qgis_3.44.16+18trixie_amd64.deb
Pre-Depends: python3-minimal
Depends: libfoo1 | libbar1, virtual-re2-abi, gnupg

Package: python3-minimal
Version: 3.13.5-1
Filename: pool/main/p/python3-defaults/python3-minimal_3.13.5-1_amd64.deb

Package: libfoo1
Version: 1.0-1
Filename: pool/main/f/foo/libfoo1_1.0-1_amd64.deb

Package: libre2-11
Version: 20260526-1
Provides: virtual-re2-abi (= 1.0)
Filename: pool/main/r/re2/libre2-11_20260526-1_amd64.deb

Package: gnupg
Version: 2.4.7-1
Filename: pool/main/g/gnupg2/gnupg_2.4.7-1_all.deb
"""


class TestApt(unittest.TestCase):
    def test_parse_dep_field_and_source_line(self):
        deps = parse_dep_field("perl:any (>= 5.30), liba | libb (>= 2), libc6")
        self.assertEqual(deps, [["perl"], ["liba", "libb"], ["libc6"]])
        parsed = parse_source_line("deb [signed-by=/etc/apt/key.gpg] https://deb.debian.org/debian trixie main contrib")
        self.assertEqual(parsed, ("https://deb.debian.org/debian", "trixie", ["main", "contrib"]))
        self.assertIsNone(parse_source_line("deb file:/tmp/local ./"))

    def test_epoch_predepends_provides_and_excludes(self):
        idx = AptIndex()
        idx.add_entries(parse_packages_text(SAMPLE_INDEX, base_url="https://example.org/debian"))

        with tempfile.TemporaryDirectory() as td:
            resolver = AptResolver(idx, Path(td), excluded={"gnupg"}, dry_run=True)
            resolver.resolve_and_download("qgis")

            self.assertIn("qgis_3.44.16+18trixie_amd64.deb", resolver.active_debs)
            self.assertNotIn("qgis_3.40.6+dfsg-1_amd64.deb", resolver.active_debs)
            self.assertIn("python3-minimal_3.13.5-1_amd64.deb", resolver.active_debs)
            self.assertIn("libre2-11_20260526-1_amd64.deb", resolver.active_debs)
            self.assertIn("libfoo1_1.0-1_amd64.deb", resolver.active_debs)
            self.assertNotIn("gnupg_2.4.7-1_all.deb", resolver.active_debs)
            self.assertEqual(len(resolver.active_debs), len(set(resolver.active_debs)))

    def test_excludedeblist_overrides(self):
        with tempfile.TemporaryDirectory() as td:
            lst = Path(td) / "excludedeblist"
            lst.write_text("# comment\nlibc6\nlibc-bin\npython3 # base\nglib-networking\n")
            excl_default = load_excludedeblist(lst, bundle_libc=False, include_debs=["python3"])
            self.assertIn("libc6", excl_default)
            self.assertNotIn("python3", excl_default)

            excl_libc = load_excludedeblist(lst, bundle_libc=True, include_debs=[])
            self.assertNotIn("libc6", excl_libc)
            self.assertNotIn("libc-bin", excl_libc)
            self.assertIn("python3", excl_libc)

    def test_acquire_recipe_debs_dry_run_returns_source_without_copy(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src_deb = base / "pdfbooklet_3.1.7_all.deb"
            src_deb.write_bytes(b"fake-deb")
            work_dir = base / "pdfbooklet"
            paths = acquire_recipe_debs([str(src_deb)], work_dir, base, dry_run=True)
            self.assertEqual(paths, [src_deb.resolve()])
            self.assertFalse(work_dir.exists())

    def test_index_local_deb_real_dpkg_deb(self):
        if not shutil.which("dpkg-deb"):
            self.skipTest("dpkg-deb not available")
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            pkg_dir = base / "pkg"
            (pkg_dir / "DEBIAN").mkdir(parents=True)
            (pkg_dir / "DEBIAN/control").write_text(
                "Package: pdfbooklet\n"
                "Version: 3.1.7\n"
                "Architecture: all\n"
                "Maintainer: Test <test@example.com>\n"
                "Depends: python3, gir1.2-poppler-0.18\n"
                "Description: Test package\n",
                encoding="utf-8",
            )
            deb_path = base / "pdfbooklet_3.1.7_all.deb"
            subprocess.run(
                ["dpkg-deb", "--build", str(pkg_dir), str(deb_path)],
                check=True,
                capture_output=True,
            )
            entry = index_local_deb(deb_path)
            self.assertIsNotNone(entry)
            self.assertEqual(entry.name, "pdfbooklet")
            self.assertEqual(entry.version, "3.1.7")
            self.assertEqual(entry.filename, str(deb_path.resolve()))
            self.assertEqual(entry.depends, [["python3"], ["gir1.2-poppler-0.18"]])


    def test_excludedeblist_logs_noop_include_debs(self):
        from pydeb2ai.apt import load_excludedeblist
        with tempfile.TemporaryDirectory() as td:
            lst = Path(td) / "excludedeblist"
            lst.write_text("libc6\nlibpango-1.0-0\n", encoding="utf-8")
            with self.assertLogs("pydeb2ai.apt", level="DEBUG") as cm:
                excluded = load_excludedeblist(lst, bundle_libc=False, include_debs=["libpango-1.0-0", "not-in-list"])
            self.assertNotIn("libpango-1.0-0", excluded)
            self.assertTrue(any("no-op" in m and "not-in-list" in m for m in cm.output))


if __name__ == "__main__":
    unittest.main()
