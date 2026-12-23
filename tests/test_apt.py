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


class TestAptV1026(unittest.TestCase):
    """v1.0.26: shared list reader, GitHub API asset lookup, PPA URLs, network errors."""

    def test_read_list_file_strips_comments_and_blanks(self):
        from pydeb2ai.apt import read_list_file
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "list"
            p.write_text("# header\nlibfoo.so.1  # trailing\n\n   \nlibbar.so.2\n", encoding="utf-8")
            self.assertEqual(read_list_file(p), ["libfoo.so.1", "libbar.so.2"])
            self.assertEqual(read_list_file(Path(td) / "missing"), [])

    def test_pick_amd64_deb_priority(self):
        from pydeb2ai.apt import _pick_amd64_deb
        urls = [
            "https://x/app_1.0_arm64.deb",
            "https://x/app_1.0_amd64.deb",
            "https://x/app-1.0-x86_64.deb",
            "https://x/app-1.0-x86_64.rpm",
        ]
        self.assertEqual(_pick_amd64_deb(urls), "https://x/app-1.0-x86_64.deb")
        self.assertIsNone(_pick_amd64_deb(["https://x/app_1.0_arm64.deb"]))

    def test_github_releases_prefers_api_then_falls_back_to_html(self):
        import json
        from unittest import mock
        from pydeb2ai import apt

        api_payload = json.dumps([
            {"assets": [{"browser_download_url": "https://github.com/o/r/releases/download/v2/r_2.0_arm64.deb"}]},
            {"assets": [{"browser_download_url": "https://github.com/o/r/releases/download/v1/r_1.0_amd64.deb"}]},
        ]).encode()

        def fake_get(url, timeout=60):
            return api_payload if url.startswith("https://api.github.com/") else None

        with mock.patch.object(apt, "_http_get_bytes", side_effect=fake_get):
            urls = apt._github_release_deb_urls("o/r")
        self.assertEqual(apt._pick_amd64_deb(urls), "https://github.com/o/r/releases/download/v1/r_1.0_amd64.deb")

        html = b'<a href="/o/r/releases/download/v3/r_3.0_amd64.deb">deb</a>'

        def fake_get_html(url, timeout=60):
            return None if url.startswith("https://api.github.com/") else html

        with mock.patch.object(apt, "_http_get_bytes", side_effect=fake_get_html):
            urls = apt._github_release_deb_urls("o/r")
        self.assertEqual(urls, ["https://github.com/o/r/releases/download/v3/r_3.0_amd64.deb"])

        with tempfile.TemporaryDirectory() as td, mock.patch.object(apt, "_http_get_bytes", side_effect=fake_get_html):
            fetched = apt.acquire_github_releases(["o/r"], Path(td), dry_run=True)
        self.assertEqual(fetched, ["r_3.0_amd64.deb"])

    def test_ppa_sources_use_https_launchpadcontent(self):
        from pydeb2ai.apt import build_sources_list
        from pydeb2ai.recipe import load_recipe_text
        r = load_recipe_text("app: demo\ningredients:\n  dist: noble\n  ppas:\n    - team/stable\n")
        self.assertEqual(
            build_sources_list(r),
            ["deb https://ppa.launchpadcontent.net/team/stable/ubuntu/ noble main"],
        )

    def test_http_get_bytes_swallows_truncated_responses(self):
        import http.client
        from unittest import mock
        from pydeb2ai import apt
        with mock.patch.object(apt, "urlopen", side_effect=http.client.IncompleteRead(b"partial")):
            self.assertIsNone(apt._http_get_bytes("https://example.invalid/Packages.xz"))
        with mock.patch.object(apt, "urlopen", side_effect=ConnectionResetError()):
            self.assertIsNone(apt._http_get_bytes("https://example.invalid/Packages.xz"))


class TestAptIndexFetchV1028(unittest.TestCase):
    """v1.0.28: Packages index download fallbacks and source-line expansion (offline)."""

    STANZA = "Package: demo\nVersion: 1.0-1\nFilename: pool/main/d/demo/demo_1.0-1_amd64.deb\nDepends: libc6\n\n"

    def _fetch(self, responses, idx_dir="https://repo.example/dists/trixie/main/binary-amd64",
               base_url="https://repo.example"):
        """Run fetch_index_dir() against a URL -> bytes map; return (index, count, urls_tried)."""
        from unittest import mock
        from pydeb2ai import apt
        tried = []

        def fake_get(url, timeout=60, errors=None):
            tried.append(url)
            return responses.get(url)

        index = apt.AptIndex()
        with mock.patch.object(apt, "_http_get_bytes", side_effect=fake_get):
            count = index.fetch_index_dir(idx_dir, base_url)
        return index, count, tried

    def test_prefers_xz(self):
        import lzma
        idx = "https://repo.example/dists/trixie/main/binary-amd64"
        index, count, tried = self._fetch({f"{idx}/Packages.xz": lzma.compress(self.STANZA.encode())})
        self.assertEqual(count, 1)
        self.assertEqual(tried, [f"{idx}/Packages.xz"])
        entry, _ = index.select_best("demo")
        self.assertEqual(entry.filename, "https://repo.example/pool/main/d/demo/demo_1.0-1_amd64.deb")

    def test_falls_back_from_missing_or_corrupt_xz_to_gz_then_plain(self):
        import gzip
        idx = "https://repo.example/dists/trixie/main/binary-amd64"
        # Corrupt .xz (e.g. an HTML error page served with 200) -> fall back to .gz.
        _, count, tried = self._fetch({
            f"{idx}/Packages.xz": b"<html>not xz</html>",
            f"{idx}/Packages.gz": gzip.compress(self.STANZA.encode()),
        })
        self.assertEqual(count, 1)
        self.assertEqual(tried, [f"{idx}/Packages.xz", f"{idx}/Packages.gz"])
        # Only an uncompressed index available.
        _, count, tried = self._fetch({f"{idx}/Packages": self.STANZA.encode()})
        self.assertEqual(count, 1)
        self.assertEqual(len(tried), 3)
        # Nothing available at all -> 0 entries, no exception.
        _, count, _ = self._fetch({})
        self.assertEqual(count, 0)

    def test_update_from_sources_builds_component_and_flat_repo_urls(self):
        from unittest import mock
        from pydeb2ai import apt
        seen = []

        def fake_read(idx_dir, base_url):
            seen.append((idx_dir, base_url))
            return [apt.PackageEntry(name=f"p{len(seen)}{i}", version="1", filename="x") for i in range(2)], ""

        # jobs=1 keeps the order of `seen` (v1.0.56 reads index dirs in parallel).
        with mock.patch.object(apt, "read_index_dir", fake_read):
            total = apt.AptIndex().update_from_sources(
                [
                    "deb [arch=amd64 signed-by=/k.gpg] https://deb.example/debian/ forky main contrib",
                    "deb https://flat.example/repo/ /",
                    "# deb https://ignored.example trixie main",
                    "deb-src https://deb.example/debian forky main",
                ],
                deb_arch="arm64",
                jobs=1,
                verify=False,
            )
        self.assertEqual(total, 6)
        self.assertEqual(seen, [
            ("https://deb.example/debian/dists/forky/main/binary-arm64", "https://deb.example/debian/"),
            ("https://deb.example/debian/dists/forky/contrib/binary-arm64", "https://deb.example/debian/"),
            ("https://flat.example/repo", "https://flat.example/repo/"),
        ])


class TestUnreachableSourcesV1046(unittest.TestCase):
    """v1.0.46: an APT source with no readable index stops the build (no silent fallback)."""

    STANZA = TestAptIndexFetchV1028.STANZA

    def _update(self, sources, responses):
        from unittest import mock
        from pydeb2ai import apt

        def fake_get(url, timeout=60, errors=None):
            if url in responses:
                return responses[url]
            if errors is not None:
                errors.append("HTTP Error 404: Not Found")
            return None

        index = apt.AptIndex()
        with mock.patch.object(apt, "_http_get_bytes", side_effect=fake_get):
            total = index.update_from_sources(sources, deb_arch="amd64")
        return index, total

    def test_unreachable_ppa_raises_with_hint(self):
        from pydeb2ai import apt
        main = "https://archive.example/ubuntu/dists/resolute/main/binary-amd64/Packages"
        with self.assertRaises(apt.SourceUnreachableError) as ctx:
            self._update(
                [
                    "deb https://archive.example/ubuntu resolute main",
                    "deb https://ppa.launchpadcontent.net/owner/name/ubuntu/ resolute main",
                ],
                {main: self.STANZA.encode()},
            )
        msg = str(ctx.exception)
        self.assertIn("1 APT source(s) unreachable", msg)
        self.assertIn("ppa.launchpadcontent.net/owner/name", msg)
        self.assertIn("HTTP Error 404", msg)
        self.assertIn("ppas:", msg)
        self.assertNotIn("archive.example", msg)

    def test_all_failed_lines_are_listed_after_trying_every_line(self):
        from pydeb2ai import apt
        with self.assertRaises(apt.SourceUnreachableError) as ctx:
            self._update(["deb https://a.example/ x main", "deb https://b.example/repo/ /"], {})
        msg = str(ctx.exception)
        self.assertIn("2 APT source(s) unreachable", msg)
        self.assertIn("a.example", msg)
        self.assertIn("b.example", msg)
        self.assertNotIn("ppas:", msg)

    def test_partly_missing_components_only_warn(self):
        main = "https://repo.example/dists/forky/main/binary-amd64/Packages"
        with self.assertLogs("pydeb2ai", level="WARNING") as logs:
            index, total = self._update(
                ["deb https://repo.example forky main non-free"], {main: self.STANZA.encode()}
            )
        self.assertEqual(total, 1)
        self.assertIn("non-free/binary-amd64", "\n".join(logs.output))

    def test_empty_index_is_not_a_failure(self):
        # A published but empty Packages file (e.g. a fresh -security pocket) is reachable.
        idx = "https://repo.example/dists/resolute-security/main/binary-amd64/Packages"
        index, total = self._update(["deb https://repo.example resolute-security main"], {idx: b""})
        self.assertEqual(total, 0)

    def test_http_get_bytes_records_reason(self):
        from unittest import mock
        from pydeb2ai import apt
        errors = []
        with mock.patch.object(apt, "urlopen", side_effect=OSError("Tunnel connection failed: 403 Forbidden")):
            self.assertIsNone(apt._http_get_bytes("https://ppa.example/Packages.xz", errors=errors))
        self.assertEqual(errors, ["Tunnel connection failed: 403 Forbidden"])


if __name__ == "__main__":
    unittest.main()
