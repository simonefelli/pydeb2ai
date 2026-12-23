"""v1.0.64: the bundle manifest with `--outdated`, and the .deb cache shared by every
recipe's build."""
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai import apt as apt_mod
from pydeb2ai.apt import AptIndex, AptResolver, PackageEntry, parse_packages_text, prune_shared_cache
from pydeb2ai.cli import build_parser, main
from pydeb2ai.manifest import (
    MANIFEST_REL,
    OutdatedReport,
    build_manifest,
    check_outdated,
    compare_manifest,
    load_manifests,
    log_outdated,
    write_manifest,
)

import test_pipeline as tp

URL = "http://mirror.example/debian/pool/main"


def _entry(name, version, local=False, sha="ab" * 32):
    """A PackageEntry from a remote index (or a local .deb)."""
    filename = f"/tmp/{name}_{version}_amd64.deb" if local else f"{URL}/{name}_{version}_amd64.deb"
    return PackageEntry(name=name, version=version, filename=filename, sha256="" if local else sha)


def _manifest(**over):
    """A manifest of an app with three packages from one Debian source line."""
    entries = {"demo": _entry("demo", "1.0-1"), "libfoo1": _entry("libfoo1", "2.0-1"),
               "libpin": _entry("libpin", "3.0-1"), "libgone": _entry("libgone", "1.0-1"),
               "mylocal": _entry("mylocal", "0.1", local=True)}
    args = dict(tool_version="1.0.64", app="Demo", recipe_path=Path("/r/Demo.yml"),
                recipe_text="app: Demo\n", arch="x86_64", deb_arch="amd64", dist="trixie",
                sources=["deb http://mirror.example/debian trixie main"], entries=entries,
                active_debs=["demo_1.0-1_amd64.deb", "gh-tool_5_amd64.deb"],
                pins={"libpin": "3.0-1"}, bundle_libc=False, app_version="1.0", host_os="Debian 13")
    args.update(over)
    return build_manifest(**args)


def _current_index():
    """The 'current' index: libfoo1 and libpin have newer versions, libgone is gone."""
    idx = AptIndex()
    idx.add_entries([_entry("demo", "1.0-1"), _entry("libfoo1", "2.0-2"), _entry("libpin", "3.1-1"),
                     _entry("mylocal", "9.9")])
    return idx


class TestManifest(unittest.TestCase):
    def test_contents(self):
        data = _manifest()
        self.assertEqual(data["format"], 1)
        self.assertEqual(data["generator"], "pydeb2ai 1.0.64")
        self.assertEqual(data["recipe"], "/r/Demo.yml")
        names = [p["name"] for p in data["packages"]]
        self.assertEqual(names, sorted(names))
        demo = next(p for p in data["packages"] if p["name"] == "demo")
        self.assertEqual(demo["origin"], f"{URL}/demo_1.0-1_amd64.deb")
        self.assertEqual(next(p for p in data["packages"] if p["name"] == "mylocal")["origin"], "local")
        self.assertEqual(next(p for p in data["packages"] if p["name"] == "libpin")["pinned"], "3.0-1")
        self.assertEqual(data["other_debs"], ["gh-tool_5_amd64.deb"])

    def test_write_and_load_from_appdir_and_json(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "Demo.AppDir"
            with self.assertLogs("pydeb2ai.manifest", level="INFO") as cm:
                path = write_manifest(appdir, _manifest())
            self.assertIn("5 packages, 1 other .deb(s)", cm.output[0])
            self.assertEqual(path, appdir / MANIFEST_REL)
            loaded = load_manifests([str(appdir), str(path), str(Path(td) / "nothing.json")])
            self.assertEqual([d["app"] if d else None for _l, d, _e in loaded], ["Demo", "Demo", None])
            self.assertIn("no such file", loaded[2][2])

    def test_load_from_appimage_runs_its_extract_option(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            src = tdp / "m.json"
            src.write_text(json.dumps(_manifest()))
            # A fake AppImage: its runtime answers --appimage-extract <file> like the real one.
            img = tdp / "out" / "Demo-1.0-x86_64.AppImage"
            img.parent.mkdir()
            img.write_text(f'#!/bin/sh\n[ "$1" = --appimage-extract ] || exit 9\n'
                           f'mkdir -p "squashfs-root/$(dirname "$2")" && cp {src} "squashfs-root/$2"\n')
            img.chmod(0o755)
            (img.parent / "Old.AppImage").write_text("#!/bin/sh\nexit 1\n")
            (img.parent / "Old.AppImage").chmod(0o755)
            loaded = load_manifests([str(img.parent)])
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded[0][1]["app"], "Demo")
            self.assertIsNone(loaded[1][1])
            self.assertIn("built before v1.0.64", loaded[1][2])


class TestOutdated(unittest.TestCase):
    def test_compare(self):
        r = compare_manifest(_manifest(), _current_index())
        self.assertEqual(r.newer, [("libfoo1", "2.0-1", "2.0-2")])
        self.assertEqual(r.pinned, [("libpin", "3.0-1", "3.1-1")])
        self.assertEqual(r.gone, [("libgone", "1.0-1")])
        self.assertEqual(r.checked, 4)
        self.assertIn("mylocal 0.1 (local .deb)", r.unchecked)
        self.assertIn("gh-tool_5_amd64.deb (not from an APT source)", r.unchecked)

    def test_check_reads_each_source_set_once_and_logs(self):
        with tempfile.TemporaryDirectory() as td:
            for i in (1, 2):
                (Path(td) / f"m{i}.json").write_text(json.dumps(_manifest(app=f"App{i}")))
            calls = []

            def fake_update(self, sources, deb_arch, jobs):
                calls.append((tuple(sources), deb_arch))
                self.add_entries(_current_index().by_name["libfoo1"] + _current_index().by_name["demo"])
                return 2

            with mock.patch.object(AptIndex, "update_from_sources", fake_update):
                reports = check_outdated([str(Path(td) / "m1.json"), str(Path(td) / "m2.json")], jobs=2)
            self.assertEqual(len(calls), 1)
            self.assertEqual([r.app for r in reports], ["App1", "App2"])
            with self.assertLogs("pydeb2ai.manifest", level="INFO") as cm:
                stale = log_outdated(reports)
            self.assertEqual(stale, 2)
            text = "\n".join(cm.output)
            self.assertIn("1 of 4 bundled packages have newer versions; rebuild with `pydeb2ai /r/Demo.yml`: "
                          "libfoo1 2.0-1 -> 2.0-2", text)
            self.assertIn("no longer in the recorded sources", text)

    def test_up_to_date_and_errors(self):
        up = OutdatedReport(label="a", app="A", checked=3, built="2026-12-23T10:00:00Z")
        bad = OutdatedReport(label="b", error="no such file")
        with self.assertLogs("pydeb2ai.manifest", level="INFO") as cm:
            self.assertEqual(log_outdated([up, bad]), 0)
        text = "\n".join(cm.output)
        self.assertIn("INFO:pydeb2ai.manifest:A (a): up to date (3 packages checked", text)
        self.assertIn("WARNING:pydeb2ai.manifest:b: no such file", text)

    def test_cli(self):
        args = build_parser().parse_args(["--outdated", "out/", "x.AppImage"])
        self.assertEqual(args.outdated, ["out/", "x.AppImage"])
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"PYDEB2AI_LOG": ""}):
            cwd = os.getcwd()
            os.chdir(td)
            try:
                self.assertEqual(main(["--no-log", "--outdated", "missing.json"]), 1)
            finally:
                os.chdir(cwd)


class TestPipelineManifest(unittest.TestCase):
    """The offline end-to-end build writes the manifest into the AppDir."""

    setUp = tp.TestBuildPipeline.setUp
    tearDown = tp.TestBuildPipeline.tearDown
    _run = tp.TestBuildPipeline._run

    def test_full_build_writes_manifest(self):
        rc, _calls = self._run("Demo.yml", "--no-log")
        self.assertEqual(rc, 0)
        data = json.loads((self.tmp / "demo/demo.AppDir" / MANIFEST_REL).read_text())
        self.assertEqual(data["app"], "demo")
        self.assertTrue(data["recipe"].endswith("Demo.yml"))
        self.assertIn("app: demo", data["recipe_text"])
        self.assertEqual(data["other_debs"], ["demo_1.2.3-1_amd64.deb"])


def _payload(name):
    """Contents of the fake .deb of package `name`."""
    return f"deb of {name}".encode()


def _index(names):
    """A Packages index of independent packages with correct SHA256s."""
    text = "\n".join(
        f"Package: {n}\nVersion: 1.0-1\nFilename: pool/main/{n}_1.0-1_amd64.deb\n"
        f"SHA256: {hashlib.sha256(_payload(n)).hexdigest()}\n" for n in names) + "\n"
    idx = AptIndex()
    idx.add_entries(parse_packages_text(text, base_url="http://mirror.example/debian"))
    return idx


class TestSharedDebCache(unittest.TestCase):
    def _fake_download(self, calls):
        def fake(url, dest, timeout=120):
            name = Path(url).name.split("_", 1)[0]
            calls.append(name)
            Path(dest).write_bytes(_payload(name))
            return Path(dest)
        return fake

    def test_second_app_takes_debs_from_the_shared_cache(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            shared = tdp / "cache/debs"
            calls = []
            with mock.patch.object(apt_mod, "download_file", side_effect=self._fake_download(calls)):
                first = AptResolver(_index(["a", "b"]), tdp / "App1", excluded=set(), shared_cache=shared)
                (tdp / "App1").mkdir()
                first.resolve_and_download("a")
                first.resolve_and_download("b")
                first.download_pending()
                self.assertEqual(sorted(calls), ["a", "b"])
                self.assertEqual(sorted(p.name for p in shared.iterdir()),
                                 ["a_1.0-1_amd64.deb", "b_1.0-1_amd64.deb"])
                # Another app needing a, b and c downloads only c.
                (tdp / "App2").mkdir()
                second = AptResolver(_index(["a", "b", "c"]), tdp / "App2", excluded=set(), shared_cache=shared)
                for n in "abc":
                    second.resolve_and_download(n)
                second.download_pending()
            self.assertEqual(sorted(calls), ["a", "b", "c"])
            self.assertEqual(second.from_shared, 2)
            self.assertEqual(second.verified, 3)
            self.assertEqual((tdp / "App2/a_1.0-1_amd64.deb").read_bytes(), _payload("a"))
            self.assertTrue((shared / "c_1.0-1_amd64.deb").is_file())

    def test_bad_shared_copy_is_dropped_and_downloaded(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            shared = tdp / "debs"
            shared.mkdir()
            (shared / "a_1.0-1_amd64.deb").write_bytes(b"damaged")
            (tdp / "App").mkdir()
            calls = []
            with mock.patch.object(apt_mod, "download_file", side_effect=self._fake_download(calls)):
                res = AptResolver(_index(["a"]), tdp / "App", excluded=set(), shared_cache=shared)
                res.resolve_and_download("a")
                res.download_pending()
            self.assertEqual(calls, ["a"])
            self.assertEqual(res.from_shared, 0)
            self.assertEqual((shared / "a_1.0-1_amd64.deb").read_bytes(), _payload("a"))

    def test_existing_app_cache_fills_the_shared_cache_and_none_disables(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "App").mkdir()
            (tdp / "App/a_1.0-1_amd64.deb").write_bytes(_payload("a"))
            res = AptResolver(_index(["a"]), tdp / "App", excluded=set(), shared_cache=tdp / "debs")
            res.resolve_and_download("a")
            self.assertTrue((tdp / "debs/a_1.0-1_amd64.deb").is_file())
            res = AptResolver(_index(["a"]), tdp / "App", excluded=set(), shared_cache=None)
            res.resolve_and_download("a")
            self.assertEqual(res.pending, [])

    def test_prune(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            old, new = cache / "old_1_amd64.deb", cache / "new_1_amd64.deb"
            old.write_bytes(b"12345")
            new.write_bytes(b"1")
            past = time.time() - 100 * 86400
            os.utime(old, (past, past))
            self.assertEqual(prune_shared_cache(cache, max_days=90), (1, 5))
            self.assertEqual([p.name for p in cache.iterdir()], ["new_1_amd64.deb"])
            self.assertEqual(prune_shared_cache(cache / "none"), (0, 0))

    def test_cli_options(self):
        args = build_parser().parse_args(["r.yml", "--deb-cache", "/x/debs"])
        self.assertEqual(args.deb_cache, "/x/debs")
        self.assertFalse(args.no_deb_cache)
        self.assertTrue(build_parser().parse_args(["r.yml", "--no-deb-cache"]).no_deb_cache)


if __name__ == "__main__":
    unittest.main()
