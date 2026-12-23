r"""End-to-end, fully offline tests of the `cli.run_build()` pipeline.

A tiny synthetic `.deb` is built with `dpkg-deb --build`, fed through a recipe that
exercises most recipe features, and the resulting AppDir is inspected. Only the
final packaging step (`build_type2_appimage`, which needs appimagetool/uruntime)
and the host-tool check are replaced with fakes, so every other stage — extraction,
icons, AppRun generation, flattening, prune_docs, binpatch_files, script:, desktop
normalization, shims, excludelist pruning, .DirIcon, post_script — runs for real
and in its real order. This catches ordering bugs that per-function tests cannot.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai.cli import main
from pydeb2ai.smoketest import SmokeResult

# Minimal valid PNG header (IHDR 48x48) so icon helpers treat the file as an image.
_PNG_48 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    + (48).to_bytes(4, "big")
    + (48).to_bytes(4, "big")
    + b"\x08\x06\x00\x00\x00"
)

RECIPE = r"""app: demo
bundle_libc: true
prune_docs: true
binpatch_files:
  - usr/bin/demo
wrap_bins: [helper]

env:
  DEMO_HOME: "$HERE/usr/share/demo"

ingredients:
  debs:
    - ./demo_1.2.3-1_amd64.deb

script:
  - touch script_ran
  # binpatch_files and prune_docs must already have run when script: starts.
  - test ! -e usr/share/doc
  - grep -q '././/share/demo' usr/bin/demo

post_script:
  - test -e usr/bin/helper.bin
  - touch post_script_ran
"""


def _write(path: Path, data, mode: int = 0o644) -> None:
    """Create `path` (and parents) with bytes/str `data` and permission `mode`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    path.chmod(mode)


def build_demo_deb(dest_dir: Path) -> Path:
    """Build `demo_1.2.3-1_amd64.deb` with a payload that touches every pipeline stage."""
    root = dest_dir / "pkgroot"
    _write(root / "DEBIAN/control",
           "Package: demo\nVersion: 1.2.3-1\nArchitecture: amd64\n"
           "Maintainer: Test <test@example.invalid>\nDescription: pipeline test\n")
    # Main app: fake ELF with a hardcoded /usr path for binpatch_files to relocate.
    _write(root / "usr/bin/demo", b"\x7fELF\x02\x01\x01 /usr/share/demo/data #!/usr/bin/env", 0o755)
    # Helper ELF for wrap_bins.
    _write(root / "usr/bin/helper", b"\x7fELF\x02\x01\x01 helper", 0o755)
    # Fake bundled loader so the bundle_libc layout looks real.
    _write(root / "lib64/ld-linux-x86-64.so.2", b"\x7fELF loader", 0o755)
    _write(root / "usr/share/applications/demo.desktop",
           "[Desktop Entry]\r\nType=Application\r\nName=Demo App\r\nVersion=2.0\r\n"
           "Exec=/usr/bin/demo %F\r\nIcon=demo.png\r\nCategories=Utility\r\n")
    _write(root / "usr/share/icons/hicolor/48x48/apps/demo.png", _PNG_48)
    _write(root / "usr/share/doc/demo/README", "docs")
    _write(root / "usr/share/man/man1/demo.1", "man")
    _write(root / "usr/share/demo/data", "payload")
    # pulseaudio private dir: must be flattened BEFORE AppRun is generated.
    _write(root / "usr/lib/x86_64-linux-gnu/pulseaudio/libpulsecommon-17.0.so", b"\x7fELF")
    # A genuine package-private lib dir that AppRun and the wrappers must include.
    _write(root / "usr/lib/x86_64-linux-gnu/demo/libdemoprivate.so.1", b"\x7fELF")
    # Listed in data/excludelist -> must be pruned; .la files are always dropped.
    _write(root / "usr/lib/x86_64-linux-gnu/libX11.so.6", b"\x7fELF")
    _write(root / "usr/lib/x86_64-linux-gnu/libdemo.la", "libtool")
    # Bundled GStreamer: a plugin and the out-of-process scanner (v1.0.29 automation).
    _write(root / "usr/lib/x86_64-linux-gnu/gstreamer-1.0/libgstcoreelements.so", b"\x7fELF")
    _write(root / "usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner",
           b"\x7fELF scanner", 0o755)
    # 0600 file: normalize_permissions must make it world-readable.
    _write(root / "usr/share/demo/private.conf", "secret", 0o600)

    deb = dest_dir / "demo_1.2.3-1_amd64.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(deb)],
                   check=True, capture_output=True)
    shutil.rmtree(root)
    return deb


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb not available")
class TestBuildPipeline(unittest.TestCase):
    """Run `pydeb2ai <recipe>` end to end inside a temporary working directory."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self._old_cwd = os.getcwd()
        os.chdir(self.tmp)
        build_demo_deb(self.tmp)
        (self.tmp / "Demo.yml").write_text(RECIPE, encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.tmp / "cache")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.chdir(self._old_cwd)
        self._td.cleanup()

    def _run(self, *argv):
        """Run the CLI with packaging and the host-tool check replaced by fakes."""
        calls = []

        def fake_package(**kwargs):
            calls.append(kwargs)
            return [kwargs["out_dir"] / "Demo-fake.AppImage"]

        def fake_smoke(appdir, work_dir, **kwargs):
            # v1.0.55: the smoke test runs after packaging; here it only records its call.
            self.smoke_calls.append(dict(kwargs, appdir=appdir, work_dir=work_dir))
            return SmokeResult(still_running=True)

        self.smoke_calls = []
        with mock.patch("pydeb2ai.cli.build_type2_appimage", side_effect=fake_package), \
             mock.patch("pydeb2ai.cli.run_smoke_test", side_effect=fake_smoke), \
             mock.patch("pydeb2ai.cli._check_dependencies"), \
             mock.patch("sys.stdout"):
            rc = main(list(argv))
        return rc, calls

    def test_full_build_produces_expected_appdir(self):
        rc, calls = self._run("--log", "build.log", "--runtime", "uruntime", "Demo.yml")
        self.assertEqual(rc, 0, (self.tmp / "build.log").read_text())
        appdir = self.tmp / "demo/demo.AppDir"

        # Packaging received the detected version and the CLI runtime override.
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["version"], "1.2.3")
        self.assertEqual(calls[0]["runtime"], "uruntime")
        self.assertTrue(calls[0]["bundle_libc"])
        self.assertEqual(calls[0]["appdir"], appdir)
        # The smoke test starts that AppDir, naming the AppImage packaging produced.
        self.assertEqual(len(self.smoke_calls), 1)
        self.assertEqual(self.smoke_calls[0]["appdir"], appdir)
        self.assertEqual(self.smoke_calls[0]["appimage"].name, "Demo-fake.AppImage")
        self.assertEqual(self.smoke_calls[0]["seconds"], 10)
        self.assertIn("smoke test", (self.tmp / "build.log").read_text())

        # AppRun: loader-aware, chdir_usr implied by binpatch_files, env + private dir,
        # and NO stale pulseaudio entry (flattened before AppRun generation).
        apprun = (appdir / "AppRun").read_text(encoding="utf-8")
        self.assertTrue(os.access(appdir / "AppRun", os.X_OK))
        self.assertIn("--library-path", apprun)
        self.assertIn('cd "$HERE/usr"', apprun)
        self.assertIn('export DEMO_HOME="$HERE/usr/share/demo"', apprun)
        self.assertIn("$HERE/usr/lib/x86_64-linux-gnu/demo", apprun)
        self.assertNotIn("pulseaudio", apprun)
        self.assertTrue((appdir / "usr/lib/x86_64-linux-gnu/libpulsecommon-17.0.so").is_file())
        self.assertFalse((appdir / "usr/lib/x86_64-linux-gnu/pulseaudio").exists())
        res = subprocess.run(["sh", "-n", str(appdir / "AppRun")], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

        # prune_docs + binpatch_files (targeted: helper untouched, /usr/bin/env kept).
        self.assertFalse((appdir / "usr/share/doc").exists())
        self.assertFalse((appdir / "usr/share/man").exists())
        self.assertEqual((appdir / "usr/bin/demo").read_bytes(),
                         b"\x7fELF\x02\x01\x01 ././/share/demo/data #!/usr/bin/env")

        # wrap_bins: ELF moved to .bin, wrapper includes the private lib dir.
        self.assertEqual((appdir / "usr/bin/helper.bin").read_bytes(), b"\x7fELF\x02\x01\x01 helper")
        wrapper = (appdir / "usr/bin/helper").read_text(encoding="utf-8")
        self.assertTrue(wrapper.startswith("#!/bin/sh\n"))
        self.assertIn("usr/lib/x86_64-linux-gnu/demo", wrapper)

        # Desktop file copied to root and normalized; .DirIcon source selected.
        desktop = (appdir / "demo.desktop").read_text(encoding="utf-8")
        self.assertNotIn("\r", desktop)
        self.assertNotIn("Version=2.0", desktop)
        self.assertIn("Exec=demo %F\n", desktop)
        self.assertIn("Icon=demo\n", desktop)
        self.assertIn("Categories=Utility;\n", desktop)
        self.assertEqual((appdir / "demo.png").read_bytes(), _PNG_48)

        # excludelist pruning and dev-file cleanup; libc kept under bundle_libc.
        self.assertFalse((appdir / "usr/lib/x86_64-linux-gnu/libX11.so.6").exists())
        self.assertFalse((appdir / "usr/lib/x86_64-linux-gnu/libdemo.la").exists())
        self.assertTrue((appdir / "lib64/ld-linux-x86-64.so.2").exists())

        # Hooks ran in the AppDir, in order (their own `test` lines would fail otherwise).
        self.assertTrue((appdir / "script_ran").exists())
        self.assertTrue((appdir / "post_script_ran").exists())

        # normalize_permissions made the 0600 file world-readable.
        self.assertEqual((appdir / "usr/share/demo/private.conf").stat().st_mode & 0o444, 0o444)

        # Debug log has the header, recipe dump, per-stage lines and timing summary.
        log_text = (self.tmp / "build.log").read_text(encoding="utf-8")
        for needle in (
            "Version     : pydeb2ai v",
            "CHDIR_USR=True PRUNE_DOCS=True",
            "prune_docs: removed usr/share/doc, usr/share/man",
            "binpatch_files: relocated /usr -> ././ in usr/bin/demo",
            "Wrapped usr/bin/helper -> helper.bin",
            "finished successfully (exit code: 0)",
            "Timing    : total",
        ):
            self.assertIn(needle, log_text)

    def test_bundled_gstreamer_is_automatic(self):
        rc, _ = self._run("--log", "build.log", "Demo.yml")
        self.assertEqual(rc, 0, (self.tmp / "build.log").read_text())
        appdir = self.tmp / "demo/demo.AppDir"
        apprun = (appdir / "AppRun").read_text(encoding="utf-8")
        self.assertIn('GST_PLUGIN_SYSTEM_PATH_1_0="$HERE/usr/lib/x86_64-linux-gnu/gstreamer-1.0"', apprun)
        self.assertIn('GST_PLUGIN_SCANNER_1_0="$HERE/usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"', apprun)
        self.assertIn('GST_REGISTRY_1_0="/tmp/demo-gst-registry.bin"', apprun)
        scanner_dir = appdir / "usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0"
        self.assertEqual((scanner_dir / "gst-plugin-scanner.bin").read_bytes(), b"\x7fELF scanner")
        self.assertTrue((scanner_dir / "gst-plugin-scanner").read_text().startswith("#!/bin/sh\n"))
        log_text = (self.tmp / "build.log").read_text(encoding="utf-8")
        self.assertIn("Bundled GStreamer detected: AppRun sets GST_PLUGIN_SCANNER_1_0", log_text)

    def test_recipe_env_overrides_gstreamer_defaults(self):
        recipe = RECIPE.replace('  DEMO_HOME: "$HERE/usr/share/demo"\n',
                                '  DEMO_HOME: "$HERE/usr/share/demo"\n'
                                '  GST_REGISTRY_1_0: "/tmp/custom.bin"\n')
        (self.tmp / "Demo.yml").write_text(recipe, encoding="utf-8")
        rc, _ = self._run("--no-log", "Demo.yml")
        self.assertEqual(rc, 0)
        apprun = (self.tmp / "demo/demo.AppDir/AppRun").read_text(encoding="utf-8")
        self.assertIn('GST_REGISTRY_1_0="/tmp/custom.bin"', apprun)
        self.assertNotIn("/tmp/demo-gst-registry.bin", apprun)
        self.assertIn("GST_PLUGIN_SYSTEM_PATH_1_0=", apprun)

    def test_no_smoke_test_skips_it(self):
        """v1.0.55: --no-smoke-test (or smoke_test: false) builds without starting the app."""
        rc, _calls = self._run("--log", "build.log", "--no-smoke-test", "Demo.yml")
        self.assertEqual(rc, 0)
        self.assertEqual(self.smoke_calls, [])
        self.assertIn("Smoke test skipped: --no-smoke-test", (self.tmp / "build.log").read_text())

    def test_rebuild_starts_from_a_clean_appdir(self):
        rc, _ = self._run("--no-log", "Demo.yml")
        self.assertEqual(rc, 0)
        stray = self.tmp / "demo/demo.AppDir/stray-from-last-build"
        stray.write_text("x")
        rc, _ = self._run("--no-log", "Demo.yml")
        self.assertEqual(rc, 0)
        self.assertFalse(stray.exists(), "AppDir must be recreated on every build")
        # The cached .deb in the work dir survives rebuilds.
        self.assertTrue((self.tmp / "demo/demo_1.2.3-1_amd64.deb").is_file())

    def test_dry_run_touches_nothing(self):
        rc, calls = self._run("--no-log", "--dry-run", "Demo.yml")
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertFalse((self.tmp / "demo").exists())

    def test_failing_script_aborts_before_packaging(self):
        (self.tmp / "Demo.yml").write_text(RECIPE.replace("touch script_ran", "false"), encoding="utf-8")
        rc, calls = self._run("--log", "fail.log", "Demo.yml")
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])
        log_text = (self.tmp / "fail.log").read_text(encoding="utf-8")
        self.assertIn("Recipe script failed with exit code 1", log_text)
        self.assertIn("FAILED after", log_text)

    def test_invalid_recipe_is_rejected_with_line_number(self):
        (self.tmp / "Bad.yml").write_text("app: demo\nexclude:\n  - foo\n", encoding="utf-8")
        rc, calls = self._run("--log", "bad.log", "Bad.yml")
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])
        self.assertIn("Line 2: Unknown top-level key 'exclude'", (self.tmp / "bad.log").read_text())

    def test_unreachable_ppa_stops_the_build(self):
        """v1.0.46: no silent fallback to the main archive when a PPA can't be read."""
        recipe = RECIPE.replace(
            "ingredients:\n", "ingredients:\n  dist: resolute\n  ppas:\n    - owner/name\n"
        )
        (self.tmp / "Ppa.yml").write_text(recipe, encoding="utf-8")

        def fake_get(url, timeout=60, errors=None):
            if errors is not None:
                errors.append("HTTP Error 404: Not Found")
            return None

        with mock.patch("pydeb2ai.apt._http_get_bytes", side_effect=fake_get):
            rc, calls = self._run("--log", "ppa.log", "Ppa.yml")
        self.assertEqual(rc, 1)
        self.assertEqual(calls, [])
        log_text = (self.tmp / "ppa.log").read_text(encoding="utf-8")
        self.assertIn("FAILED after", log_text)
        self.assertIn("APT source(s) unreachable", log_text)
        self.assertIn("ppa.launchpadcontent.net/owner/name/ubuntu/ resolute main", log_text)
        self.assertFalse((self.tmp / "demo/demo.AppDir/script_ran").exists())

    def test_missing_recipe_and_version_flag(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(main(["--no-log", "Nope.yml"]), 1)
        with mock.patch("builtins.print") as fake_print:
            self.assertEqual(main(["--version"]), 0)
        self.assertTrue(fake_print.call_args[0][0].startswith("pydeb2ai v"))


if __name__ == "__main__":
    unittest.main()
