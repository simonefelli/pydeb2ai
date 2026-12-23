"""v1.0.55: post-build smoke test (start the app under Xvfb, report problems)."""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from pydeb2ai.cli import _smoke_test_skip_reason, build_parser
from pydeb2ai.recipe import load_recipe_text
from pydeb2ai.smoketest import (
    SmokeResult,
    appdir_pids,
    classify_host_libs,
    log_smoke_result,
    run_smoke_test,
    scan_output,
    smoke_env,
)

_HAVE_XVFB = bool(shutil.which("Xvfb"))


def _appdir(root: Path, script: str) -> Path:
    """Make an AppDir whose AppRun is the given POSIX shell script body."""
    appdir = root / "Demo.AppDir"
    (appdir / "usr/bin").mkdir(parents=True)
    apprun = appdir / "AppRun"
    apprun.write_text("#!/bin/sh\nHERE=\"$(dirname \"$(readlink -f \"$0\")\")\"\n" + script + "\n")
    apprun.chmod(0o755)
    return appdir


class TestScanOutput(unittest.TestCase):
    """Loader errors and softer problems are picked out of the app's output."""

    def test_fatal_and_soft_lines(self):
        text = (
            "starting\n"
            "foo: error while loading shared libraries: libbar.so.1: cannot open shared object file\n"
            "12: symbol lookup error: /x/libgtk.so: undefined symbol: g_foo\n"
            "/x/app: /lib/libc.so.6: version `GLIBC_2.42' not found (required by /x/app)\n"
            "Failed to load module \"canberra-gtk-module\"\n"
            "ModuleNotFoundError: No module named 'gi'\n"
            "all fine\n"
        )
        fatal, soft = scan_output(text)
        self.assertEqual(len(fatal), 3)
        self.assertIn("libbar.so.1", fatal[0])
        self.assertEqual(len(soft), 2)

    def test_repeated_lines_are_reported_once(self):
        text = "\n".join(f"[{i}] Failed to load module \"x\"" for i in range(50))
        fatal, soft = scan_output(text)
        self.assertEqual(fatal, [])
        self.assertEqual(len(soft), 1)


class TestClassifyHostLibs(unittest.TestCase):
    """Host libraries are split into the exclude lists' ones and the bundle's gaps."""

    # path -> (DT_SONAME, DT_NEEDED) of made-up host files.
    _FILES = {
        "/app/Demo.AppDir/usr/lib/libown.so.1": ("libown.so.1", []),
        "/usr/lib/x86_64-linux-gnu/libc.so.6": ("libc.so.6", []),
        "/usr/lib/x86_64-linux-gnu/libnss_systemd.so.2": ("libnss_systemd.so.2", ["libsystemd.so.0"]),
        "/usr/lib/x86_64-linux-gnu/libsystemd.so.0.40.0": ("libsystemd.so.0", ["libc.so.6"]),
        "/usr/lib/x86_64-linux-gnu/dri/radeonsi_dri.so": ("", ["libLLVM.so.19.1"]),
        "/usr/lib/x86_64-linux-gnu/libLLVM.so.19.1": ("libLLVM.so.19.1", ["libz3.so.4"]),
        "/usr/lib/x86_64-linux-gnu/libz3.so.4": ("libz3.so.4", []),
        "/usr/lib/x86_64-linux-gnu/libEGL_mesa.so.0.0.0": ("libEGL_mesa.so.0", []),
        "/usr/lib/x86_64-linux-gnu/libGL.so.1.7.0": ("libGL.so.1", []),
        "/usr/lib/x86_64-linux-gnu/libfontconfig.so.1.15.0": ("libfontconfig.so.1", []),
        "/usr/lib/x86_64-linux-gnu/libasound.so.2.0.0": ("libasound.so.2", []),
        "/usr/lib/x86_64-linux-gnu/libcanberra.so.0.2.5": ("libcanberra.so.0", []),
        "/usr/lib/x86_64-linux-gnu/gio/modules/libgvfsdbus.so": ("", []),
        "/usr/lib/x86_64-linux-gnu/libX11.so.6.4.0": ("libX11.so.6", []),
        "/usr/lib/x86_64-linux-gnu/libXcursor.so.1.0.2": ("libXcursor.so.1", []),
        "/usr/bin/python3.13": ("", ["libexpat.so.1"]),
        "/usr/lib/x86_64-linux-gnu/libexpat.so.1.10.2": ("libexpat.so.1", []),
        # v1.0.58: a host GTK input-method module and the library it needs.
        "/usr/lib/x86_64-linux-gnu/gtk-4.0/4.0.0/immodules/libim-ibus.so": ("", ["libibus-1.0.so.5"]),
        "/usr/lib/x86_64-linux-gnu/libibus-1.0.so.5.0.532": ("libibus-1.0.so.5", []),
    }

    def _classify(self, bundle_libc):
        """Run classify_host_libs on the made-up files."""
        from unittest import mock
        from pydeb2ai.report import ElfInfo

        def fake(path):
            soname, needed = self._FILES[str(path)]
            return ElfInfo(has_interp=str(path).startswith("/usr/bin/"), needed=needed, soname=soname)

        with mock.patch("pydeb2ai.smoketest.read_elf_info", side_effect=fake):
            return classify_host_libs(
                self._FILES, "/app/Demo.AppDir/", {"libfontconfig.so.1", "libX11.so.6"}, {"libasound2t64"},
                {"libasound2t64", "libcanberra0t64"}, bundle_libc=bundle_libc,
            )

    def test_split_by_soname_and_needs_of_host_libraries(self):
        unexpected, expected = self._classify(bundle_libc=False)
        # The module stays unexpected (an INFO line); what it needs does not (v1.0.58).
        self.assertEqual(set(unexpected), {"libcanberra.so.0", "libgvfsdbus.so", "libim-ibus.so"})
        self.assertEqual(
            set(expected),
            {"libc.so.6", "libnss_systemd.so.2", "libsystemd.so.0", "radeonsi_dri.so",
             "libLLVM.so.19.1", "libz3.so.4", "libEGL_mesa.so.0", "libGL.so.1",
             "libfontconfig.so.1", "libasound.so.2", "libX11.so.6", "libXcursor.so.1",
             "python3.13", "libexpat.so.1", "libibus-1.0.so.5"},
        )
        self.assertEqual(expected["libGL.so.1"], "/usr/lib/x86_64-linux-gnu/libGL.so.1.7.0")

    def test_host_glibc_under_bundle_libc_is_a_problem(self):
        unexpected, expected = self._classify(bundle_libc=True)
        self.assertIn("libc.so.6", unexpected)
        self.assertIn("libnss_systemd.so.2", expected)


class TestSmokeEnvAndOptions(unittest.TestCase):
    """The app runs away from the user's desktop session; options turn the test off."""

    def test_env_is_private(self):
        base = {"WAYLAND_DISPLAY": "wayland-0", "DBUS_SESSION_BUS_ADDRESS": "unix:x",
                "HOME": "/home/u", "DISPLAY": ":0", "PYDEB2AI_HOST_PATH": "/usr/bin", "PATH": "/usr/bin"}
        env = smoke_env(base, Path("/a/Demo.AppDir"), ":42", Path("/tmp/h"),
                        Path("/o/Demo.AppImage"), as_root=True)
        self.assertNotIn("WAYLAND_DISPLAY", env)
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)
        self.assertNotIn("PYDEB2AI_HOST_PATH", env)
        self.assertEqual(env["DISPLAY"], ":42")
        self.assertEqual(env["HOME"], "/tmp/h")
        self.assertEqual(env["XDG_CONFIG_HOME"], "/tmp/h/.config")
        self.assertEqual(env["APPDIR"], "/a/Demo.AppDir")
        self.assertEqual(env["APPIMAGE"], "/o/Demo.AppImage")
        self.assertIn("--no-sandbox", env["QTWEBENGINE_CHROMIUM_FLAGS"])
        self.assertEqual(env["PATH"], "/usr/bin")

    def test_recipe_key_and_cli(self):
        self.assertTrue(load_recipe_text("app: demo\ningredients:\n  packages: [demo]\n").smoke_test)
        r = load_recipe_text("app: demo\nsmoke_test: false\ningredients:\n  packages: [demo]\n")
        self.assertFalse(r.smoke_test)
        args = build_parser().parse_args(["r.yml"])
        self.assertEqual(args.smoke_test_seconds, 10)
        self.assertEqual(_smoke_test_skip_reason(args, True, _host_arch()), "")
        self.assertIn("smoke_test: false", _smoke_test_skip_reason(args, False, _host_arch()))
        self.assertIn("this machine", _smoke_test_skip_reason(args, True, "riscv64"))
        args = build_parser().parse_args(["r.yml", "--no-smoke-test"])
        self.assertEqual(_smoke_test_skip_reason(args, True, _host_arch()), "--no-smoke-test")

    def test_skips_without_apprun(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _appdir(Path(td), "exit 0")
            (appdir / "AppRun").chmod(0o644)
            res = run_smoke_test(appdir, Path(td), seconds=1)
            self.assertIn("no executable AppRun", res.skipped)

    def test_log_lines(self):
        res = SmokeResult(exit_code=127, seconds=0.3, fatal_lines=["x: error while loading shared libraries"],
                          host_libs={"libfoo.so.1": "/usr/lib/libfoo.so.1"})
        with self.assertLogs("pydeb2ai.smoketest", level="INFO") as cm:
            log_smoke_result(res)
        text = "\n".join(cm.output)
        self.assertIn("quit after 0.3 s with exit code 127", text)
        self.assertIn("WARNING:pydeb2ai.smoketest:Smoke test: loader error", text)
        self.assertIn("libfoo.so.1 (/usr/lib/libfoo.so.1)", text)
        res = SmokeResult(still_running=True, host_libs={
            "libgvfsdbus.so": "/usr/lib/x86_64-linux-gnu/gio/modules/libgvfsdbus.so"})
        with self.assertLogs("pydeb2ai.smoketest", level="INFO") as cm:
            log_smoke_result(res)
        text = "\n".join(cm.output)
        self.assertIn("INFO:pydeb2ai.smoketest:Smoke test: host plugins/modules loaded", text)
        self.assertNotIn("WARNING", text)
        with self.assertLogs("pydeb2ai.smoketest", level="INFO") as cm:
            log_smoke_result(SmokeResult(skipped="Xvfb is not installed"))
        self.assertIn("Smoke test skipped: Xvfb is not installed", cm.output[0])


class TestSchemaCompilerMissing(unittest.TestCase):
    """v1.0.55: a missing glib-compile-schemas is a WARNING, not a silent skip."""

    def test_warns_when_schemas_cannot_be_compiled(self):
        from unittest import mock
        from pydeb2ai.appdir import compile_schemas_and_mime
        with tempfile.TemporaryDirectory() as td:
            schemas = Path(td, "usr/share/glib-2.0/schemas")
            schemas.mkdir(parents=True)
            (schemas / "org.example.demo.gschema.xml").write_text("<schemalist/>")
            with mock.patch("pydeb2ai.appdir.shutil.which", return_value=None), \
                 self.assertLogs("pydeb2ai.appdir", level="WARNING") as cm:
                compile_schemas_and_mime(Path(td))
            self.assertIn("libglib2.0-bin", cm.output[0])


class TestVlcRecipesBundleLibv4l(unittest.TestCase):
    """v1.0.55: the smoke test saw VLC load libv4l2 from the host; both VLC recipes bundle it."""

    def test_vlc_recipes(self):
        from pydeb2ai.recipe import load_recipe_file
        root = Path(__file__).resolve().parent.parent / "verified_yml"
        for suite in ("trixy_on_trixy", "forky_on_forky"):
            r = load_recipe_file(root / suite / "Vlc.yml")
            self.assertIn("libv4l-0t64", r.ingredients.packages, suite)


def _host_arch() -> str:
    """The architecture name the CLI uses for this machine."""
    from pydeb2ai.cli import _detect_system_arch
    return _detect_system_arch()


@unittest.skipUnless(_HAVE_XVFB, "needs Xvfb")
class TestRealRuns(unittest.TestCase):
    """Real runs under Xvfb with shell-script AppDirs."""

    def test_app_still_running_is_stopped_afterwards(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _appdir(Path(td), 'test -n "$DISPLAY" || exit 9\nexec "$HERE/usr/bin/sleep" 60')
            shutil.copy2("/bin/sleep", appdir / "usr/bin/sleep")
            seen = []
            res = run_smoke_test(appdir, Path(td), seconds=2,
                                 classify=lambda paths, prefix: (seen.append(set(paths)) or ({}, {})))
            self.assertEqual(res.skipped, "")
            self.assertTrue(res.still_running, res)
            self.assertTrue(any(p.endswith("/libc.so.6") for p in seen[0]), seen)
            time.sleep(0.2)
            self.assertEqual(appdir_pids(str(appdir.resolve()) + "/"), [])
            self.assertTrue((Path(td) / "smoke-test-output.log").is_file())

    def test_early_quit_with_loader_error(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _appdir(Path(td), 'echo "demo: error while loading shared libraries: libx.so.1: '
                                       'cannot open shared object file" >&2\nexit 127')
            res = run_smoke_test(appdir, Path(td), seconds=5)
            self.assertFalse(res.still_running)
            self.assertEqual(res.exit_code, 127)
            self.assertLess(res.seconds, 5)
            self.assertEqual(len(res.fatal_lines), 1)

    def test_signal_death_and_private_home(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _appdir(Path(td), 'echo "home=$HOME" ; touch "$HOME/.config/written"\nkill -SEGV $$')
            res = run_smoke_test(appdir, Path(td), seconds=5)
            self.assertEqual(res.exit_code, -11)
            out = (Path(td) / "smoke-test-output.log").read_text()
            home = out.split("home=", 1)[1].split()[0]
            self.assertNotEqual(home, os.environ.get("HOME"))
            self.assertFalse(Path(home).exists())

    def test_daemon_leaving_the_session_is_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _appdir(Path(td), 'setsid "$HERE/usr/bin/sleep" 120 &\nexit 0')
            shutil.copy2("/bin/sleep", appdir / "usr/bin/sleep")
            res = run_smoke_test(appdir, Path(td), seconds=2)
            # The program that left the session still counts as the app running.
            self.assertTrue(res.still_running, res)
            time.sleep(0.2)
            self.assertEqual(appdir_pids(str(appdir.resolve()) + "/"), [])


if __name__ == "__main__":
    unittest.main()
