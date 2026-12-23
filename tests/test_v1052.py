"""v1.0.52: host programs get the host's environment back; pinned, checked tool downloads."""
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai import tools
from pydeb2ai.apprun import (
    HOST_ENV_HELPER_DIR,
    apprun_is_generated,
    host_env_var_names,
    install_host_env_helpers,
    render_gio_launch_desktop,
    render_host_run,
    render_libc_apprun,
    render_native_apprun,
    render_union_apprun,
    render_xdg_open_shim,
    sh_save_host_env,
    write_apprun,
)
from pydeb2ai.recipe import load_recipe_text

# Prints the environment as NAME=VALUE lines into the file named by $1.
_DUMP_ENV = "#!/bin/sh\nout=\"$1\"\nshift\nenv > \"$out\"\n"


def _env_file(path: Path) -> dict:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, val = line.split("=", 1)
            out[key] = val
    return out


def _write_exe(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class TestShellSyntax(unittest.TestCase):
    def test_all_new_scripts_pass_sh_n(self):
        names = host_env_var_names({"MLT_REPOSITORY": "x"})
        scripts = [
            render_host_run(), render_xdg_open_shim(), render_gio_launch_desktop(),
            "#!/bin/sh\n" + sh_save_host_env(names),
            render_libc_apprun({}, host_env=names),
            render_native_apprun({}, host_env=names),
            render_union_apprun({}, host_env=names),
        ]
        for text in scripts:
            res = subprocess.run(["sh", "-n"], input=text, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_save_comes_before_every_export(self):
        names = host_env_var_names({})
        for text in (render_libc_apprun({}, host_env=names), render_native_apprun({}, host_env=names),
                     render_union_apprun({}, host_env=names)):
            save = text.index("PYDEB2AI_HOST_ENV_VARS")
            first_export = min(text.index(f"export {v}") for v in ("PATH", "LD_LIBRARY_PATH", "UNION_PRELOAD")
                               if f"export {v}" in text)
            self.assertLess(save, first_export)
            self.assertIn("GIO_LAUNCH_DESKTOP", text)

    def test_no_save_without_host_env(self):
        for text in (render_libc_apprun({}), render_native_apprun({}), render_union_apprun({})):
            self.assertNotIn("PYDEB2AI_HOST_ENV_VARS", text)
            self.assertNotIn("GIO_LAUNCH_DESKTOP", text)

    def test_names_include_env_keys_once(self):
        names = host_env_var_names({"MLT_REPOSITORY": "a", "PATH": "b", "PYDEB2AI_X": "c", "bad-name": "d"})
        self.assertEqual(names.count("PATH"), 1)
        self.assertIn("MLT_REPOSITORY", names)
        self.assertNotIn("PYDEB2AI_X", names)
        self.assertNotIn("bad-name", names)


class TestHostEnvAtRunTime(unittest.TestCase):
    """Build a small native AppDir and check what a host program started by the app sees."""

    def _make_appdir(self, root: Path) -> Path:
        appdir = root / "app.AppDir"
        (appdir / "usr/lib/python3/dist-packages").mkdir(parents=True)
        (appdir / "app.desktop").write_text("[Desktop Entry]\nName=App\nExec=myapp\n", encoding="utf-8")
        # The app: record its own environment, then open a "URL" with xdg-open.
        _write_exe(appdir / "usr/bin/myapp",
                   '#!/bin/sh\nenv > "$OUT_DIR/app.env"\nxdg-open "$OUT_DIR/host.env"\n')
        write_apprun(appdir=appdir, bundle_libc=False, union=False, arch="x86_64",
                     env={"MY_APP_VAR": "$HERE/data"})
        self.assertTrue(apprun_is_generated(appdir))
        install_host_env_helpers(appdir)
        return appdir

    def _host_bin(self, root: Path) -> Path:
        host_bin = root / "hostbin"
        _write_exe(host_bin / "xdg-open", _DUMP_ENV)
        return host_bin

    def _run(self, appdir: Path, root: Path, extra_env=None):
        env = {
            "PATH": f"{root / 'hostbin'}:/usr/bin:/bin",
            "HOME": str(root),
            "OUT_DIR": str(root),
            "LD_LIBRARY_PATH": "/host/lib",
            "XDG_DATA_DIRS": "",
        }
        env.update(extra_env or {})
        res = subprocess.run([str(appdir / "AppRun")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return env

    def test_xdg_open_gets_the_host_environment(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._host_bin(root)
            appdir = self._make_appdir(root)
            host = self._run(appdir, root)
            app_env = _env_file(root / "app.env")
            host_env = _env_file(root / "host.env")
            # The app itself runs with AppRun's environment ...
            self.assertEqual(app_env["PYTHONHOME"], f"{appdir}/usr")
            self.assertTrue(app_env["LD_LIBRARY_PATH"].startswith(f"{appdir}/usr/lib"))
            self.assertEqual(app_env["MY_APP_VAR"], f"{appdir}/data")
            # ... the host program gets the host's back.
            self.assertEqual(host_env["PATH"], host["PATH"])
            self.assertEqual(host_env["LD_LIBRARY_PATH"], "/host/lib")
            self.assertEqual(host_env["XDG_DATA_DIRS"], "", "set-but-empty stays set and empty")
            for gone in ("PYTHONHOME", "PYTHONPATH", "MY_APP_VAR", "GIO_LAUNCH_DESKTOP",
                         "PYDEB2AI_HOST_ENV_VARS", "PYDEB2AI_HOST_PATH"):
                self.assertNotIn(gone, host_env)
            self.assertEqual(host_env["OUT_DIR"], str(root), "variables AppRun did not touch stay")

    def test_keep_env_switch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._host_bin(root)
            appdir = self._make_appdir(root)
            self._run(appdir, root, {"PYDEB2AI_KEEP_ENV": "1"})
            self.assertEqual(_env_file(root / "host.env")["PYTHONHOME"], f"{appdir}/usr")

    def test_values_saved_by_the_first_apprun_survive_a_second(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._host_bin(root)
            appdir = self._make_appdir(root)
            # As if the app had restarted itself through AppRun: PATH already changed.
            self._run(appdir, root, {"PYDEB2AI_HOST_ENV_VARS": "PATH", "PYDEB2AI_HOST_PATH": f"/orig/bin:{root / 'hostbin'}:/usr/bin:/bin",
                                     "PATH": f"{appdir}/usr/bin:{root / 'hostbin'}:/usr/bin:/bin"})
            self.assertEqual(_env_file(root / "host.env")["PATH"], f"/orig/bin:{root / 'hostbin'}:/usr/bin:/bin")

    def test_gio_launch_desktop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            appdir = self._make_appdir(root)
            helper = appdir / HOST_ENV_HELPER_DIR / "gio-launch-desktop"
            host_prog = root / "hostbin" / "dump"
            _write_exe(host_prog, _DUMP_ENV)
            inner_prog = appdir / "usr/bin/dump-inner"
            _write_exe(inner_prog, _DUMP_ENV)
            env = {"PATH": "/usr/bin:/bin", "PYTHONHOME": "/appdir/usr",
                   "PYDEB2AI_HOST_ENV_VARS": "PYTHONHOME"}
            subprocess.run([str(helper), str(host_prog), str(root / "h.env")], env=env, check=True)
            subprocess.run([str(helper), str(inner_prog), str(root / "i.env")], env=env, check=True)
            outside, inside = _env_file(root / "h.env"), _env_file(root / "i.env")
            self.assertNotIn("PYTHONHOME", outside)
            self.assertEqual(inside["PYTHONHOME"], "/appdir/usr")
            self.assertTrue(outside["GIO_LAUNCHED_DESKTOP_FILE_PID"].isdigit())


class TestInstallHelpers(unittest.TestCase):
    def test_bundled_xdg_open_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            _write_exe(appdir / "usr/bin/xdg-open", "#!/bin/sh\necho bundled\n")
            written = install_host_env_helpers(appdir)
            self.assertIn("usr/bin/xdg-open", written)
            kept = appdir / HOST_ENV_HELPER_DIR / "xdg-open.bundled"
            self.assertIn("echo bundled", kept.read_text())
            self.assertIn("host-run", (appdir / "usr/bin/xdg-open").read_text())

    def test_bundled_xdg_open_used_without_host_one(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "app"
            _write_exe(appdir / "usr/bin/xdg-open", "#!/bin/sh\necho bundled \"$1\"\n")
            install_host_env_helpers(appdir)
            empty = Path(td) / "empty"
            empty.mkdir()
            # Only a PATH without xdg-open; the shim also tries /usr/bin and /bin.
            if any(Path(d, "xdg-open").exists() for d in ("/usr/local/bin", "/usr/bin", "/bin")):
                self.skipTest("this machine has a host xdg-open")
            res = subprocess.run([str(appdir / "usr/bin/xdg-open"), "x"], env={"PATH": f"{empty}:/usr/bin:/bin"},
                                 capture_output=True, text=True)
            self.assertEqual(res.stdout.strip(), "bundled x")

    def test_upstream_binary_and_opt_out_are_not_generated(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "AppRun").write_bytes(b"\x7fELF")
            self.assertFalse(apprun_is_generated(appdir))
            write_apprun(appdir=appdir, bundle_libc=True, union=False, arch="x86_64", env={},
                         restore_host_env=False)
            self.assertFalse(apprun_is_generated(appdir))
            write_apprun(appdir=appdir, bundle_libc=True, union=False, arch="x86_64", env={})
            self.assertTrue(apprun_is_generated(appdir))

    def test_recipe_key(self):
        base = "app: x\ningredients:\n  packages:\n    - x\n"
        self.assertTrue(load_recipe_text(base).restore_host_env)
        self.assertFalse(load_recipe_text(base + "restore_host_env: false\n").restore_host_env)


class TestPinnedTools(unittest.TestCase):
    def _pin(self, data: bytes):
        return tools.PinnedTool("https://example.invalid/t", hashlib.sha256(data).hexdigest())

    def test_every_pin_is_a_sha256(self):
        for name, pin in tools.PINNED_TOOLS.items():
            self.assertRegex(pin.sha256, r"^[0-9a-f]{64}$", name)
            self.assertTrue(pin.url.startswith("https://github.com/"), name)
            self.assertNotIn("/latest/", pin.url, name)
        for arch in ("x86_64", "aarch64"):
            for name in (tools.appimagetool_name(arch), tools.apprun_name(arch),
                         tools.uruntime_name("dwarfs", arch), tools.uruntime_name("dwarfs-lite", arch)):
                self.assertIn(name, tools.PINNED_TOOLS)

    def test_good_cache_is_used_without_download(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            (cache / "t").write_bytes(b"good")
            with mock.patch.dict(tools.PINNED_TOOLS, {"t": self._pin(b"good")}), \
                    mock.patch("pydeb2ai.tools.download_file") as dl:
                path = tools.fetch_pinned_tool("t", cache)
            dl.assert_not_called()
            self.assertTrue(os.access(path, os.X_OK))

    def test_bad_cache_is_downloaded_again(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            (cache / "t").write_bytes(b"damaged")

            def fake_download(url, dest):
                dest.write_bytes(b"good")
                return dest
            with mock.patch.dict(tools.PINNED_TOOLS, {"t": self._pin(b"good")}), \
                    mock.patch("pydeb2ai.tools.download_file", side_effect=fake_download):
                path = tools.fetch_pinned_tool("t", cache)
            self.assertEqual(path.read_bytes(), b"good")

    def test_bad_download_stops_the_build(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)

            def fake_download(url, dest):
                dest.write_bytes(b"evil")
                return dest
            with mock.patch.dict(tools.PINNED_TOOLS, {"t": self._pin(b"good")}), \
                    mock.patch("pydeb2ai.tools.download_file", side_effect=fake_download):
                with self.assertRaises(RuntimeError):
                    tools.fetch_pinned_tool("t", cache)
            self.assertFalse((cache / "t").exists())

    def test_unpinned_arch_stops_with_a_hint(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(RuntimeError, "PATH"):
                tools.fetch_pinned_tool(tools.appimagetool_name("riscv64"), Path(td))


if __name__ == "__main__":
    unittest.main()
