"""v1.0.53: exclude lists reviewed for t64-era suites; split source families; whole glibc."""
import collections
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import LIBC_LIB_PATTERNS
from pydeb2ai.apt import AptIndex, AptResolver, parse_packages_text, read_list_file
from pydeb2ai.hostcheck import HOST_ONLY_SONAMES, HostPackages, check_host_packages, upstream_version

_DATA = Path(__file__).resolve().parent.parent / "data"

# Package names that no longer exist in trixie, forky or resolute (or exist only as a
# virtual Provides, which an exact-name exclude never matches).
_DEAD_DEBS = {
    "gksu", "kde-runtime", "libpango1.0-0", "libegl1-mesa", "libgl1-mesa", "libgl1-mesa-glx",
    "libwayland-egl1-mesa", "mime-support", "libgcc1", "libasound2", "libcups2", "libgtk-3-0",
    "libatk1.0-0", "libgtk2.0-0", "libgdk-pixbuf2.0-0",
}

# A small source family: pango (libpango, libpangocairo, libpangoxft) and cairo.
_INDEX = """Package: app
Version: 1.0
Filename: pool/app.deb
Depends: libpangoxft-1.0-0, libgtk-3-0t64, libcairo-gobject2

Package: libgtk-3-0t64
Source: gtk+3.0
Version: 3.24.52-1
Filename: pool/gtk.deb
Depends: libpangocairo-1.0-0 (>= 1.40)

Package: libpangoxft-1.0-0
Source: pango1.0
Version: 1.57.0-1
Filename: pool/pangoxft.deb
Depends: libpango-1.0-0 (= 1.57.0-1)

Package: libpango-1.0-0
Source: pango1.0
Version: 1.57.0-1
Filename: pool/pango.deb

Package: libpangocairo-1.0-0
Source: pango1.0
Version: 1.57.0-1
Filename: pool/pangocairo.deb
Depends: libpango-1.0-0 (= 1.57.0-1)

Package: libcairo-gobject2
Source: cairo
Version: 1.18.4-3
Filename: pool/cairo-gobject.deb
Depends: libcairo2 (= 1.18.4-3)

Package: libcairo2
Source: cairo
Version: 1.18.4-3
Filename: pool/cairo.deb
"""


class TestExcludeLists(unittest.TestCase):
    def test_no_duplicates_and_no_dead_names(self):
        for name in ("excludedeblist", "excludelist"):
            entries = read_list_file(_DATA / name)
            dupes = [e for e, n in collections.Counter(entries).items() if n > 1]
            self.assertEqual(dupes, [], name)
        debs = set(read_list_file(_DATA / "excludedeblist"))
        self.assertEqual(debs & _DEAD_DEBS, set())

    def test_entries_are_single_names(self):
        for entry in read_list_file(_DATA / "excludedeblist"):
            self.assertRegex(entry, r"^[a-z0-9][a-z0-9.+-]*$")
        for entry in read_list_file(_DATA / "excludelist"):
            self.assertRegex(entry, r"^[A-Za-z0-9_.+-]+\.so(\.[0-9]+)*$")

    def test_global_excludes_recipes_used_to_repeat(self):
        debs = set(read_list_file(_DATA / "excludedeblist"))
        for pkg in ("mesa-libgallium", "libegl-mesa0", "libglx-mesa0", "gnupg", "gpg-agent",
                    "procps", "libgcc-s1", "libasound2t64", "libc-bin", "media-types"):
            self.assertIn(pkg, debs)
        # Bundled on purpose: listing them would switch every verified GTK recipe to host GTK.
        for pkg in ("libgtk-3-0t64", "libatk1.0-0t64", "libgdk-pixbuf-2.0-0", "libcups2t64"):
            self.assertNotIn(pkg, debs)

    def test_gles_dispatchers_left_to_host(self):
        libs = set(read_list_file(_DATA / "excludelist"))
        for soname in ("libGLESv2.so.2", "libGLESv1_CM.so.1"):
            self.assertIn(soname, libs)
            self.assertIn(soname, HOST_ONLY_SONAMES)
        self.assertNotIn("libcidn.so.1", libs)
        self.assertIn("libc_malloc_debug.so.0", libs)


class TestBundleLibcKeepsAllGlibc(unittest.TestCase):
    def test_every_listed_glibc_library_is_kept(self):
        for lib in ("libmvec.so.1", "libanl.so.1", "libBrokenLocale.so.1", "libthread_db.so.1",
                    "libc_malloc_debug.so.0", "libc.so.6", "ld-linux-x86-64.so.2"):
            self.assertTrue(LIBC_LIB_PATTERNS.match(lib), lib)
        for lib in ("libstdc++.so.6", "libgcc_s.so.1", "libz.so.1"):
            self.assertFalse(LIBC_LIB_PATTERNS.match(lib), lib)


class TestSplitSourceFamily(unittest.TestCase):
    def _run(self, host):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        index = AptIndex()
        index.add_entries(parse_packages_text(_INDEX, base_url="http://example.invalid/"))
        excluded = {"libpango-1.0-0", "libpangocairo-1.0-0", "libcairo2"}
        resolver = AptResolver(index, Path(td.name), set(excluded), dry_run=True)
        with self.assertLogs("pydeb2ai", level="INFO"):
            resolver.resolve_and_download("app")
            result = check_host_packages(resolver, host, set(excluded), False)
        return resolver, result

    def test_other_upstream_release_bundles_whole_family(self):
        host = HostPackages(versions={"libpango-1.0-0": "1.56.3-1", "libpangocairo-1.0-0": "1.56.3-1",
                                      "libcairo2": "1.18.4-1"})
        resolver, result = self._run(host)
        self.assertIn("libpango-1.0-0", result.kept)
        self.assertIn("exact pin", result.kept["libpango-1.0-0"])
        # libgtk-3-0t64's ">= 1.40" is met by the host, but once libpango is bundled the
        # host's libpangocairo would be another release than its bundled sibling.
        self.assertIn("libpangocairo-1.0-0", result.kept)
        # Same upstream cairo, other Debian revision: left to the host.
        self.assertNotIn("libcairo2", result.kept)
        self.assertNotIn("libcairo2", resolver.entries)

    def test_same_upstream_release_keeps_host_copies(self):
        host = HostPackages(versions={"libpango-1.0-0": "1.57.0-2", "libpangocairo-1.0-0": "1.57.0-2",
                                      "libcairo2": "1.18.4-3"})
        _resolver, result = self._run(host)
        self.assertEqual(result.kept, {})

    def test_upstream_version(self):
        self.assertEqual(upstream_version("1:1.18.4-3ubuntu1"), "1.18.4")
        self.assertEqual(upstream_version("2.0"), "2.0")
        self.assertEqual(upstream_version("1.0-1-2"), "1.0-1")


if __name__ == "__main__":
    unittest.main()
