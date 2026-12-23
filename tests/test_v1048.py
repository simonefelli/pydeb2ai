"""v1.0.48: host check (bundled packages' versions and libraries' symbols vs the host)."""
import logging
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai import cli
from pydeb2ai.appdir import delete_blacklisted
from pydeb2ai.apt import AptIndex, AptResolver, parse_packages_text
from pydeb2ai.hostcheck import (
    HostLibraries,
    HostPackages,
    check_host_libraries,
    check_host_packages,
    deb_member_names,
    host_version_gaps,
    library_keep_list,
    parse_relations,
    read_dpkg_status,
    read_elf_symbols,
)
from pydeb2ai.recipe import load_recipe_text
from pydeb2ai.report import iter_elf_files

_GCC = shutil.which("gcc") or shutil.which("cc")


class TestRelations(unittest.TestCase):
    def test_parse_keeps_versions_and_alternatives(self):
        self.assertEqual(
            parse_relations("libgpg-error0 (>= 1.56), a | b:any (>> 2), c (< 3)"),
            [[("libgpg-error0", ">=", "1.56")], [("a", "", ""), ("b", ">>", "2")], [("c", "<=", "3")]],
        )

    def test_packages_index_keeps_raw_relations(self):
        entry = parse_packages_text(
            "Package: libgcrypt20\nVersion: 1.12.0-1\nFilename: pool/l.deb\n"
            "Pre-Depends: libc6 (>= 2.34)\nDepends: libgpg-error0 (>= 1.56)\n"
        )[0]
        self.assertEqual(entry.relations_raw, "libc6 (>= 2.34), libgpg-error0 (>= 1.56)")
        self.assertEqual(entry.depends, [["libc6"], ["libgpg-error0"]])


_STATUS = """\
Package: libgpg-error0
Status: install ok installed
Architecture: amd64
Version: 1.51-4

Package: libgpg-error0
Status: install ok installed
Architecture: i386
Version: 1.99-1

Package: libold
Status: deinstall ok config-files
Architecture: amd64
Version: 9.0

Package: libasound2t64
Status: install ok installed
Architecture: amd64
Version: 1.2.14-1
Provides: libasound2 (= 1.2.14-1),
 libasound-virtual
"""


class TestDpkgStatus(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.path = Path(self.td.name) / "status"
        self.path.write_text(_STATUS)

    def tearDown(self):
        self.td.cleanup()

    def test_native_arch_installed_and_provides(self):
        host = read_dpkg_status(self.path, "amd64")
        self.assertEqual(host.versions["libgpg-error0"], "1.51-4")
        self.assertNotIn("libold", host.versions)
        self.assertTrue(host.satisfies("libasound2", ">=", "1.2"))
        self.assertFalse(host.satisfies("libasound2", ">=", "1.3"))
        self.assertTrue(host.satisfies("libasound-virtual", "", ""))
        self.assertFalse(host.satisfies("libasound-virtual", ">=", "1"))
        self.assertFalse(host.satisfies("libgpg-error0", ">=", "1.56"))
        self.assertEqual(host.describe("libnone"), "host has none")

    def test_missing_status_file(self):
        self.assertIsNone(read_dpkg_status(Path(self.td.name) / "nope", "amd64"))


_INDEX = """\
Package: app
Version: 1.0
Filename: pool/app.deb
Depends: libgcrypt20 (>= 1.12), libcairo-gobject2, dpkg (>= 1.30), libgl1 (>= 9), libc6 (>= 2.42), libharfbuzz0b (>= 10), libmissingdrv

Package: libgcrypt20
Version: 1.12.0-1
Filename: pool/libgcrypt20.deb
Depends: libgpg-error0 (>= 1.56)

Package: libgpg-error0
Version: 1.56-1
Filename: pool/libgpg-error0.deb
Depends: libc6 (>= 2.34), libnewdep

Package: libnewdep
Version: 1
Filename: pool/libnewdep.deb

Package: libcairo-gobject2
Version: 1.18.4-1
Filename: pool/libcairo-gobject2.deb
Depends: libcairo2 (= 1.18.4-1)

Package: libharfbuzz0b
Version: 10.4-1
Filename: pool/libharfbuzz0b.deb

Package: libgpg-error0
Version: 1.56-1
Filename: pool/dup.deb
"""


class TestCheckHostPackages(unittest.TestCase):
    def _run(self, host, include_debs=(), bundle_libc=False):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        index = AptIndex()
        index.add_entries(parse_packages_text(_INDEX, base_url="http://example.invalid/"))
        excluded = {"libgpg-error0", "libcairo2", "dpkg", "libgl1", "libc6"} - set(include_debs)
        # libmissingdrv: excluded by the recipe (exclude:), so never bundled by the check.
        resolver = AptResolver(index, Path(self.td.name), excluded | {"libmissingdrv"}, dry_run=True)
        with self.assertLogs("pydeb2ai", level="INFO"):
            resolver.resolve_and_download("app")
            result = check_host_packages(resolver, host, set(excluded), bundle_libc, include_debs)
        return resolver, result

    def test_too_old_library_is_bundled_with_its_deps(self):
        host = HostPackages(versions={"libgpg-error0": "1.51-4", "libcairo2": "1.18.4-0.1",
                                      "dpkg": "1.22", "libgl1": "1.7", "libc6": "2.41-12"})
        resolver, result = self._run(host)
        self.assertIn("libgpg-error0", result.kept)
        self.assertIn("libgcrypt20 needs libgpg-error0 (>= 1.56), host has 1.51-4", result.kept["libgpg-error0"])
        self.assertIn("libgpg-error0", resolver.entries)
        self.assertIn("libnewdep", resolver.entries)  # the kept package's own deps
        self.assertNotIn("libcairo2", result.kept)  # "=" pin to the same upstream release: skipped (v1.0.53)
        self.assertEqual(result.pins_skipped, 1)
        self.assertIn("dpkg", result.non_library)
        self.assertIn("libgl1", result.host_too_old)  # driver: never bundled
        self.assertNotIn("libmissingdrv", result.host_too_old)  # not installed: INFO only
        self.assertIn("libmissingdrv", result.non_library)
        self.assertIn("libc6", result.host_too_old)  # host glibc without bundle_libc
        self.assertNotIn("libc6", resolver.entries)

    def test_recent_host_keeps_nothing_and_flags_needless_override(self):
        host = HostPackages(versions={"libgpg-error0": "1.58-1", "libcairo2": "1.18.4-1",
                                      "dpkg": "1.31", "libgl1": "9.1", "libc6": "2.42-1"})
        resolver, result = self._run(host, include_debs=["libgpg-error0"])
        self.assertEqual(result.kept, {})
        self.assertEqual(result.host_too_old, {})
        self.assertEqual(result.unneeded_overrides, ["libgpg-error0"])

    def test_missing_library_is_bundled(self):
        host = HostPackages(versions={"libcairo2": "1.18.4-1", "dpkg": "1.31", "libgl1": "9.1", "libc6": "2.42-1"})
        _resolver, result = self._run(host)
        self.assertIn("host has none", result.kept["libgpg-error0"])


def _compile(td: Path, name: str, src: str, args=()) -> Path:
    c = td / f"{name}.c"
    c.write_text(src)
    out = td / name
    subprocess.run([_GCC, "-shared", "-fPIC", "-o", str(out), str(c), *args], check=True, capture_output=True)
    return out


_V1 = "int foo_a(void){return 1;}\n"
_V2 = "int foo_a(void){return 1;}\nint foo_b(void){return 2;}\n"


@unittest.skipUnless(_GCC, "needs a C compiler")
class TestHostLibraries(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        build = self.root / "build"
        build.mkdir()
        vs1 = build / "v1.map"
        vs1.write_text("FOO_1 { global: foo_a; local: *; };\n")
        vs2 = build / "v2.map"
        vs2.write_text("FOO_1 { global: foo_a; local: *; };\nFOO_2 { global: foo_b; } FOO_1;\n")
        self.host_v1 = _compile(build, "v1", _V1, ["-Wl,-soname,libfoo.so.1", f"-Wl,--version-script={vs1}"])
        self.host_v2 = _compile(build, "v2", _V2, ["-Wl,-soname,libfoo.so.1", f"-Wl,--version-script={vs2}"])
        self.host_nover = _compile(build, "nover1", _V1, ["-Wl,-soname,libfoo.so.1"])
        bundled_nover = _compile(build, "nover2", _V2, ["-Wl,-soname,libfoo.so.1"])
        self.appdir = self.root / "AppDir"
        libdir = self.appdir / "usr/lib/x86_64-linux-gnu"
        libdir.mkdir(parents=True)
        self.libdir = libdir
        self.bundled = libdir / "libfoo.so.1"
        shutil.copy(self.host_v2, self.bundled)
        self.bundled_nover = bundled_nover
        # The app's library uses foo_b (FOO_2).
        (build / "libfoo.so").symlink_to(self.bundled)
        _compile(build, "libapp.so", "int foo_b(void);\nint app(void){return foo_b();}\n",
                 [f"-L{build}", "-lfoo", "-Wl,-soname,libapp.so"])
        shutil.copy(build / "libapp.so", libdir / "libapp.so")

    def tearDown(self):
        self.td.cleanup()

    def _check(self, host_path, host_only=()):
        libs = HostLibraries(search=lambda soname: [host_path] if host_path else [])
        infos = list(iter_elf_files(self.appdir))
        return check_host_libraries(self.appdir, ["libfoo.so.1", "libunused.so.1"], infos, libs, host_only)

    def test_reads_versions_and_symbols(self):
        syms = read_elf_symbols(self.libdir / "libapp.so")
        self.assertIn("foo_b", syms.undefined)
        self.assertEqual(syms.verneeds["libfoo.so.1"], {"FOO_2"})
        self.assertEqual(read_elf_symbols(self.host_v2).verdefs, {"FOO_1", "FOO_2"})
        self.assertIsNone(read_elf_symbols(self.root / "build" / "v1.map"))

    def test_old_host_copy_is_kept(self):
        result = self._check(self.host_v1)
        self.assertIn("FOO_2", result.keep["libfoo.so.1"])
        self.assertIn("libapp.so", result.keep["libfoo.so.1"])

    def test_new_host_copy_is_compatible(self):
        result = self._check(self.host_v2)
        self.assertEqual(result.keep, {})
        self.assertEqual(result.compatible, {"libfoo.so.1"})

    def test_missing_host_copy_is_kept_unless_host_only(self):
        self.assertIn("host has no copy", self._check(None).keep["libfoo.so.1"])
        result = self._check(None, host_only=["libfoo.so.1"])
        self.assertEqual((result.keep, result.host_only), ({}, {}))
        self.assertEqual(result.host_only_missing, {"libfoo.so.1"})
        result = self._check(self.host_v1, host_only=["libfoo.so.1"])
        self.assertEqual(result.keep, {})
        self.assertIn("FOO_2", result.host_only["libfoo.so.1"])

    def test_unversioned_new_symbol(self):
        shutil.copy(self.bundled_nover, self.bundled)
        build = self.root / "build2"
        build.mkdir()
        shutil.copy(self.bundled_nover, build / "libfoo.so")
        _compile(build, "libapp.so", "int foo_b(void);\nint app(void){return foo_b();}\n",
                 [f"-L{build}", "-lfoo", "-Wl,-soname,libapp.so"])
        shutil.copy(build / "libapp.so", self.libdir / "libapp.so")
        self.assertNotIn("libfoo.so.1", read_elf_symbols(self.libdir / "libapp.so").verneeds)
        result = self._check(self.host_nover)
        self.assertIn("foo_b", result.keep["libfoo.so.1"])

    def test_keep_list_and_prune(self):
        excl = self.root / "excludelist"
        excl.write_text("libfoo.so.1\nlibbar.so.2\n")
        libs = HostLibraries(search=lambda soname: [self.host_v1])
        with self.assertLogs("pydeb2ai", level="INFO") as cm:
            keep, needless = library_keep_list(self.appdir, ["libfoo.so.1", "libbar.so.2"], [], {}, libs,
                                               lambda s: False)
            delete_blacklisted(self.appdir, excl, bundle_libc=False, include_libs=[], host_keep=keep)
        self.assertTrue(self.bundled.exists())
        self.assertTrue(any("Keeping excluded library (host check): libfoo.so.1" in m for m in cm.output))
        self.assertEqual(needless, [])
        # A recipe include_libs entry the host's copy serves is reported as needless.
        libs = HostLibraries(search=lambda soname: [self.host_v2])
        keep, needless = library_keep_list(self.appdir, ["libfoo.so.1"], ["libfoo.so.1"], {}, libs, lambda s: False)
        self.assertEqual((keep, needless), ({}, ["libfoo.so.1"]))

    def test_host_version_gaps(self):
        self.bundled.unlink()
        infos = list(iter_elf_files(self.appdir))
        old = HostLibraries(search=lambda soname: [self.host_v1])
        gaps = host_version_gaps(infos, {"libapp.so"}, old, lambda s: False)
        self.assertIn("FOO_2", gaps["libfoo.so.1"])
        new = HostLibraries(search=lambda soname: [self.host_v2])
        self.assertEqual(host_version_gaps(infos, {"libapp.so"}, new, lambda s: False), {})


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb not available")
class TestDebMembers(unittest.TestCase):
    def test_member_basenames(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "pkg"
            (root / "DEBIAN").mkdir(parents=True)
            (root / "DEBIAN/control").write_text(
                "Package: libx\nVersion: 1\nArchitecture: all\nMaintainer: t <t@t>\nDescription: t\n")
            lib = root / "usr/lib/x86_64-linux-gnu"
            lib.mkdir(parents=True)
            (lib / "libx.so.1.2").write_bytes(b"x")
            os.symlink("libx.so.1.2", lib / "libx.so.1")
            deb = Path(td) / "libx.deb"
            subprocess.run(["dpkg-deb", "--build", str(root), str(deb)], check=True, capture_output=True)
            self.assertEqual(deb_member_names(deb), {"libx.so.1.2", "libx.so.1"})


class TestRecipeAndCli(unittest.TestCase):
    def test_host_check_key_and_flag(self):
        base = "app: Foo\ningredients:\n  dist: trixie\n"
        self.assertTrue(load_recipe_text(base).host_check)
        self.assertFalse(load_recipe_text(base + "host_check: false\n").host_check)
        self.assertTrue(cli.build_parser().parse_args(["r.yml", "--no-host-check"]).no_host_check)


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
