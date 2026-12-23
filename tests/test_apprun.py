import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apprun import render_libc_apprun, render_native_apprun, render_union_apprun


class TestAppRun(unittest.TestCase):
    def test_all_templates_pass_sh_syntax(self):
        templates = {
            "libc": render_libc_apprun({"QT_PLUGIN_PATH": "$HERE/usr/lib/qt6/plugins"}),
            "union": render_union_apprun({"CUSTOM_VAR": "hello"}),
            "native": render_native_apprun({"QGIS_PREFIX_PATH": "$HERE/usr"}),
        }
        with tempfile.TemporaryDirectory() as td:
            for name, content in templates.items():
                p = Path(td) / f"AppRun_{name}"
                p.write_text(content, encoding="utf-8")
                res = subprocess.run(["sh", "-n", str(p)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"{name} AppRun syntax error: {res.stderr}")

    def test_native_and_union_apprun_exports(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/lib/x86_64-linux-gnu/girepository-1.0").mkdir(parents=True)
            (appdir / "usr/lib/x86_64-linux-gnu/libheif/plugins").mkdir(parents=True)
            (appdir / "usr/lib/python3/dist-packages").mkdir(parents=True)
            (appdir / "usr/bin").mkdir(parents=True)
            (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo\n")

            demo = appdir / "usr/bin/demo"
            demo.write_text(
                "#!/bin/sh\n"
                'echo "GI=$GI_TYPELIB_PATH"\n'
                'echo "HEIF=$LIBHEIF_PLUGIN_PATH"\n'
                'echo "PY=$PYTHONPATH"\n'
                'echo "CUSTOM=$QGIS_PREFIX_PATH"\n'
            )
            demo.chmod(0o755)

            ap = appdir / "AppRun"
            ap.write_text(render_native_apprun({"QGIS_PREFIX_PATH": "$HERE/usr"}))
            ap.chmod(0o755)

            env = os.environ.copy()
            for k in ("GI_TYPELIB_PATH", "LIBHEIF_PLUGIN_PATH", "PYTHONPATH"):
                env.pop(k, None)

            res = subprocess.run([str(ap)], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(f"GI={appdir}/usr/lib/x86_64-linux-gnu/girepository-1.0", res.stdout)
            self.assertIn(f"HEIF={appdir}/usr/lib/x86_64-linux-gnu/libheif/plugins", res.stdout)
            self.assertIn(f"PY={appdir}/usr/lib/python3/dist-packages", res.stdout)
            self.assertIn(f"CUSTOM={appdir}/usr", res.stdout)

    def test_detect_private_lib_dirs_and_apprun_injection(self):
        from pydeb2ai.apprun import detect_private_lib_dirs

        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            # Standard multiarch dir with shared libs (must NOT be flagged as private)
            multiarch = appdir / "usr/lib/x86_64-linux-gnu"
            multiarch.mkdir(parents=True)
            (multiarch / "libgtk-4.so.1").write_bytes(b"")

            # Private library dir (should be detected)
            fm_dir = multiarch / "font-manager"
            fm_dir.mkdir(parents=True)
            (fm_dir / "libfontmanager.so.0").write_bytes(b"")

            for ignored in (
                "usr/lib/x86_64-linux-gnu/gstreamer-1.0",
                "usr/lib/x86_64-linux-gnu/gio",
                "usr/lib/x86_64-linux-gnu/gconv",
                "usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0",
                "usr/lib/python3.13",
            ):
                d = appdir / ignored
                d.mkdir(parents=True)
                (d / "libplugin.so.0").write_bytes(b"")

            detected = detect_private_lib_dirs(appdir)
            self.assertEqual(detected, ["usr/lib/x86_64-linux-gnu/font-manager"])

            for rendered in (
                render_libc_apprun(extra_lib_dirs=detected),
                render_native_apprun(extra_lib_dirs=detected),
                render_union_apprun(extra_lib_dirs=detected),
            ):
                self.assertIn("usr/lib/x86_64-linux-gnu/font-manager", rendered)
                res = subprocess.run(["sh", "-n"], input=rendered, text=True, capture_output=True)
                self.assertEqual(res.returncode, 0, res.stderr)



    def test_binpatch_apprun_chdirs_to_usr(self):
        from pydeb2ai.apprun import render_libc_apprun, render_native_apprun, render_union_apprun
        for fn, expected in [
            (render_native_apprun, 'cd "$HERE/usr"'),
            (render_libc_apprun, 'cd "$HERE/usr"'),
            (render_union_apprun, 'cd "${HERE}/usr"'),
        ]:
            script = fn(binpatch=True)
            self.assertIn(expected, script)
            res = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)
        native_bp = render_native_apprun(binpatch=True)
        self.assertIn("GDK_PIXBUF_MODULE_FILE", native_bp)



    def test_write_apprun_binpatch_uses_native_posix_without_env(self):
        from pydeb2ai.apprun import write_apprun
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/bin").mkdir(parents=True)
            write_apprun(appdir=appdir, bundle_libc=False, union=False, arch="x86_64", env={}, binpatch=True)
            apprun_text = (appdir / "AppRun").read_text(encoding="utf-8")
            self.assertTrue(apprun_text.startswith("#!/bin/sh\n"))
            self.assertIn('cd "$HERE/usr"', apprun_text)
            self.assertIn("GDK_PIXBUF_MODULE_FILE", apprun_text)
            res = subprocess.run(["sh", "-n"], input=apprun_text, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)


def _write_exec(path: Path, text: str) -> None:
    """Write an executable helper script for runtime AppRun/shim tests."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class TestAppRunV1026(unittest.TestCase):
    """v1.0.26: shared lib path, ld shims, union path hygiene, pixbuf cache cleanup."""

    def test_bundled_lib_path_is_single_source_of_truth(self):
        from pydeb2ai.apprun import BUNDLED_LIB_DIRS, bundled_lib_path
        rel = bundled_lib_path("")
        self.assertEqual(rel.split(":"), list(BUNDLED_LIB_DIRS))
        self.assertIn(f'LIB_PATH="{bundled_lib_path("$HERE")}"', render_libc_apprun())
        self.assertTrue(bundled_lib_path("$HERE", ["usr/lib/x/priv"]).endswith(":$HERE/usr/lib/x/priv"))

    def test_render_ld_shim_runs_target_through_bundled_loader(self):
        from pydeb2ai.apprun import render_ld_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            # Fake loader: prints the arguments it was given instead of loading an ELF.
            _write_exec(appdir / "lib64/ld-linux-x86-64.so.2", '#!/bin/sh\necho "LOADER_ARGS: $*"\n')
            shim = appdir / "usr/bin/tool"
            _write_exec(shim, render_ld_shim('$(cd "$SELF_DIR/../.." && pwd)', "$SELF_DIR/tool.bin",
                                            ["usr/lib/priv"], argv0_expr="$0"))
            res = subprocess.run([str(shim), "x"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(f"{appdir}/usr/lib/priv", res.stdout)
            self.assertIn(f"--argv0 {shim} {appdir}/usr/bin/tool.bin x", res.stdout)

            (appdir / "lib64/ld-linux-x86-64.so.2").unlink()
            res = subprocess.run([str(shim)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 127)
            self.assertIn("bundled ld-linux not found", res.stderr)

    def test_union_apprun_leaves_no_empty_path_entries(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=showenv\n")
            _write_exec(appdir / "usr/bin/showenv",
                        '#!/bin/sh\nfor v in LD_LIBRARY_PATH QT_PLUGIN_PATH PERLLIB GSETTINGS_SCHEMA_DIR XDG_DATA_DIRS; do\n'
                        '  eval "echo $v=\\$$v"\ndone\n')
            _write_exec(appdir / "AppRun", render_union_apprun())
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            res = subprocess.run([str(appdir / "AppRun")], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            values = dict(line.split("=", 1) for line in res.stdout.splitlines())
            for key in ("LD_LIBRARY_PATH", "QT_PLUGIN_PATH", "PERLLIB", "GSETTINGS_SCHEMA_DIR"):
                entries = values[key].split(":")
                self.assertNotIn("", entries, f"{key} has an empty (cwd) entry: {values[key]!r}")
            self.assertTrue(values["XDG_DATA_DIRS"].endswith(":/usr/local/share:/usr/share"))

    def test_libc_apprun_rewrites_pixbuf_cache_and_removes_stale_copies(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            rt_dir = Path(td) / "run"
            rt_dir.mkdir()
            _write_exec(appdir / "lib64/ld-linux-x86-64.so.2",
                        '#!/bin/sh\necho "PIXBUF=$GDK_PIXBUF_MODULE_FILE"\n')
            _write_exec(appdir / "usr/bin/demo", "#!/bin/false\n")
            (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo %F\n")
            cache = appdir / "usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders.cache"
            cache.parent.mkdir(parents=True)
            cache.write_text('"usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-png.so"\n')
            # A copy left behind by a process that no longer exists (PID above pid_max).
            stale = rt_dir / "appimage-pixbuf-loaders-2147483646.cache"
            stale.write_text("old")
            _write_exec(appdir / "AppRun", render_libc_apprun())
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "XDG_RUNTIME_DIR": str(rt_dir)}
            res = subprocess.run([str(appdir / "AppRun")], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(stale.exists())
            pixbuf_file = Path(res.stdout.strip().split("=", 1)[1])
            self.assertEqual(pixbuf_file.parent, rt_dir)
            self.assertIn(f'"{appdir}/usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0', pixbuf_file.read_text())


class TestAppRunV1027(unittest.TestCase):
    """v1.0.27: chdir_usr in every AppRun mode, with relative-argument preservation."""

    def test_all_modes_render_chdir_usr(self):
        for fn, expected in (
            (render_libc_apprun, 'cd "$HERE/usr"'),
            (render_native_apprun, 'cd "$HERE/usr"'),
            (render_union_apprun, 'cd "${HERE}/usr"'),
        ):
            script = fn(chdir_usr=True)
            self.assertIn(expected, script)
            self.assertNotIn(expected, fn())
            res = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_chdir_usr_keeps_relative_file_arguments_valid(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            caller = Path(td) / "caller"
            caller.mkdir()
            (caller / "video.mkv").write_text("x")
            (appdir / "demo.desktop").parent.mkdir(parents=True)
            (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo %F\n")
            _write_exec(appdir / "usr/bin/demo", '#!/bin/sh\necho "PWD=$PWD"\nfor a in "$@"; do echo "ARG=$a"; done\n')
            _write_exec(appdir / "AppRun", render_native_apprun(chdir_usr=True))
            res = subprocess.run(
                [str(appdir / "AppRun"), "video.mkv", "--fullscreen", "missing.mkv", "a b"],
                cwd=caller, capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            lines = res.stdout.splitlines()
            self.assertEqual(lines[0], f"PWD={appdir}/usr")
            self.assertEqual(
                lines[1:],
                [f"ARG={caller}/video.mkv", "ARG=--fullscreen", "ARG=missing.mkv", "ARG=a b"],
            )

    def test_libc_chdir_usr_applies_to_debug_launch_with_relative_log(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            caller = Path(td) / "caller"
            caller.mkdir()
            _write_exec(appdir / "lib64/ld-linux-x86-64.so.2", '#!/bin/sh\necho "LOADER_PWD=$PWD"\n')
            _write_exec(appdir / "usr/bin/demo", "#!/bin/false\n")
            (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo\n")
            _write_exec(appdir / "AppRun", render_libc_apprun(chdir_usr=True))
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "APPIMAGE_DEBUG_LOG": "trace.log"}
            res = subprocess.run([str(appdir / "AppRun")], cwd=caller, capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            log_text = (caller / "trace.log").read_text()
            self.assertIn(f"LOADER_PWD={appdir}/usr", log_text)

    def test_write_apprun_chdir_usr_alone_generates_native_script(self):
        from pydeb2ai.apprun import write_apprun
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            write_apprun(appdir=appdir, bundle_libc=False, union=False, arch="x86_64", env={}, chdir_usr=True)
            text = (appdir / "AppRun").read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#!/bin/sh\n"))
            self.assertIn('cd "$HERE/usr"', text)
            # (The name itself is in the v1.0.52 list of saved host variables.)
            self.assertNotIn("export GDK_PIXBUF_MODULE_FILE", text, "host pixbuf override is binpatch-only")


class TestAppRunScriptInterpV1032(unittest.TestCase):
    """v1.0.32: #! entrypoints keep interpreter options; ELF interpreters use the bundled loader."""

    def _run(self, shebang, interp_name, interp_body):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            _write_exec(appdir / "lib64/ld-linux-x86-64.so.2", '#!/bin/sh\necho "LOADER $*"\n')
            _write_exec(appdir / "usr/bin/app", shebang + "\nimport x\n")
            interp = appdir / "usr/bin" / interp_name
            if isinstance(interp_body, bytes):
                interp.write_bytes(interp_body)
                interp.chmod(0o755)
            else:
                _write_exec(interp, interp_body)
            (appdir / "app.desktop").write_text("[Desktop Entry]\nExec=app %F\n")
            _write_exec(appdir / "AppRun", render_libc_apprun())
            res = subprocess.run([str(appdir / "AppRun"), "book.epub"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout.strip(), str(appdir)

    def test_elf_interpreter_runs_through_loader_with_its_options(self):
        # Foliate: `#!/usr/bin/gjs -m`; gjs is a plain ELF with no shim of its own.
        for shebang in ("#!/usr/bin/gjs -m", "#!/usr/bin/env -S gjs -m"):
            out, appdir = self._run(shebang, "gjs", b"\x7fELF fake gjs")
            self.assertTrue(out.startswith("LOADER --library-path "), out)
            self.assertTrue(out.endswith(f" {appdir}/usr/bin/gjs -m {appdir}/usr/bin/app book.epub"), out)

    def test_script_interpreter_shim_is_run_directly_with_options(self):
        # python3 under bundle_libc is a /bin/sh shim that calls the loader itself.
        out, appdir = self._run("#!/usr/bin/python3 -s", "python3", '#!/bin/sh\necho "SHIM $*"\n')
        self.assertEqual(out, f"SHIM -s {appdir}/usr/bin/app book.epub")
        out, appdir = self._run("#!/usr/bin/env python3", "python3", '#!/bin/sh\necho "SHIM $*"\n')
        self.assertEqual(out, f"SHIM {appdir}/usr/bin/app book.epub")


class TestGiTypelibPrivateDirsV1032(unittest.TestCase):
    """gjs keeps GjsPrivate-1.0.typelib in usr/lib/<triplet>/gjs/girepository-1.0."""

    def test_private_typelib_dir_is_on_gi_typelib_path(self):
        import subprocess
        import tempfile
        from pydeb2ai import apprun
        with tempfile.TemporaryDirectory() as tmp:
            here = Path(tmp)
            pub = here / "usr/lib/x86_64-linux-gnu/girepository-1.0"
            priv = here / "usr/lib/x86_64-linux-gnu/gjs/girepository-1.0"
            pub.mkdir(parents=True)
            priv.mkdir(parents=True)
            script = 'HERE="$1"\n' + apprun._SH_GI_TYPELIB + 'echo "$GI_TYPELIB_PATH"\n'
            out = subprocess.run(["/bin/sh", "-c", script, "sh", str(here)],
                                 capture_output=True, text=True, check=True,
                                 env={"PATH": "/usr/bin:/bin"}).stdout.strip()
            # Public directory first, private one after it, nothing else.
            self.assertEqual(out, f"{pub}:{priv}")


class TestExecEnvPrefixV1033(unittest.TestCase):
    """Audacity ships `Exec=env GDK_BACKEND=x11 audacity %F`: `env` must not launch the app."""

    _SHOW = '#!/bin/sh\necho "ARGS=$*"\necho "GDK=$GDK_BACKEND"\necho "FOO=$FOO"\n'

    def _run(self, render, exec_line, env_extra=None, with_loader=True):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            if with_loader:
                # Fake loader: prints what it would run, then runs it (a shell script here).
                _write_exec(appdir / "lib64/ld-linux-x86-64.so.2",
                            '#!/bin/sh\nshift 2\necho "LOADER $1"\nexec "$@"\n')
            _write_exec(appdir / "usr/bin/demo", self._SHOW)
            (appdir / "demo.desktop").write_text(f"[Desktop Entry]\nExec={exec_line}\n")
            _write_exec(appdir / "AppRun", render)
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            env.update(env_extra or {})
            res = subprocess.run([str(appdir / "AppRun"), "song.flac"],
                                 capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout.splitlines(), appdir

    def test_libc_apprun_runs_app_through_loader_and_applies_assignments(self):
        lines, appdir = self._run(render_libc_apprun(),
                                  "env GDK_BACKEND=x11 FOO=a=b demo --fast %F")
        # Before the fix the loader was handed /usr/bin/env, which exec'd demo itself.
        self.assertEqual(lines[0], f"LOADER {appdir}/usr/bin/demo")
        self.assertEqual(lines[1:], ["ARGS=--fast song.flac", "GDK=x11", "FOO=a=b"])

    def test_existing_values_win_over_exec_assignments(self):
        lines, _ = self._run(render_libc_apprun({"GDK_BACKEND": "wayland"}),
                             "/usr/bin/env GDK_BACKEND=x11 FOO=desk demo", {"FOO": "user"})
        self.assertEqual(lines[1:], ["ARGS=song.flac", "GDK=wayland", "FOO=user"])

    def test_native_apprun_and_env_with_options_untouched(self):
        lines, _ = self._run(render_native_apprun(), "env GDK_BACKEND=x11 demo", with_loader=False)
        self.assertEqual(lines, ["ARGS=song.flac", "GDK=x11", "FOO="])
        # `env -u VAR prog` is not rewritten: the program run is still `env`.
        lines, _ = self._run(render_libc_apprun(), "env -u FOO demo", {"FOO": "user"})
        self.assertTrue(lines[0].startswith("LOADER /") and lines[0].endswith("/env"), lines)
        self.assertEqual(lines[1:], ["ARGS=song.flac", "GDK=", "FOO="])


class TestLoaderPatternV1033(unittest.TestCase):
    """A `<loader>-h` symlink to AppRun (Audacity's plugin host) must never be taken as LOADER."""

    def test_libc_apprun_ignores_loader_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            libdir = appdir / "usr/lib/x86_64-linux-gnu"
            _write_exec(libdir / "ld-linux-x86-64.so.2", '#!/bin/sh\necho "REAL LOADER"\n')
            _write_exec(appdir / "usr/bin/demo", "#!/bin/false\n")
            (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo\n")
            _write_exec(appdir / "AppRun", render_libc_apprun())
            # Several aliases, so `find | head -n 1` would meet one of them first.
            for suffix in ("-h", "-a", ".bak", "-z"):
                (libdir / f"ld-linux-x86-64.so.2{suffix}").symlink_to("../../../AppRun")
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            res = subprocess.run([str(appdir / "AppRun")], capture_output=True, text=True, env=env, timeout=20)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "REAL LOADER")

    def test_find_bundled_loader_ignores_aliases(self):
        from pydeb2ai.appdir import _find_bundled_loader
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            libdir = appdir / "usr/lib/x86_64-linux-gnu"
            libdir.mkdir(parents=True)
            (appdir / "AppRun").write_text("#!/bin/sh\n")
            (libdir / "ld-linux-x86-64.so.2-h").symlink_to("../../../AppRun")
            self.assertIsNone(_find_bundled_loader(appdir))
            (libdir / "ld-linux-x86-64.so.2").write_text("")
            self.assertEqual(_find_bundled_loader(appdir), libdir / "ld-linux-x86-64.so.2")


if __name__ == "__main__":
    unittest.main()


class TestAppRunNofileV1040(unittest.TestCase):
    """v1.0.40: AppRun raises the soft open-file limit (Inkscape crashed at 1024)."""

    def test_nofile_in_libc_and_native(self):
        from pydeb2ai.apprun import render_libc_apprun, render_native_apprun
        for text in (render_libc_apprun(), render_native_apprun()):
            self.assertIn('ulimit -n "$_NOFILE_HARD"', text)
            self.assertLess(text.index("_NOFILE_HARD"), text.index("exec "))

    def test_nofile_raises_soft_limit(self):
        import shutil
        import subprocess
        from pydeb2ai.apprun import _SH_NOFILE
        sh = shutil.which("sh")
        if sh is None:
            self.skipTest("no sh")
        script = "set -e\nulimit -Sn 64\n" + _SH_NOFILE + "ulimit -n\n"
        out = subprocess.run([sh, "-c", script], capture_output=True, text=True, check=True).stdout.strip()
        self.assertNotEqual(out, "64")


class TestAppRunHidesVenvV1042(unittest.TestCase):
    def test_venv_dropped_from_path(self):
        import subprocess
        from pydeb2ai.apprun import _SH_PYTHON
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app/usr/bin").mkdir(parents=True)
            (root / "app/usr/bin/python3").write_text("")
            (root / "venv/bin").mkdir(parents=True)
            (root / "venv/pyvenv.cfg").write_text("home = /usr/bin\n")
            script = f'HERE="{root}/app"\n' + _SH_PYTHON + 'echo "$PATH|${VIRTUAL_ENV:-unset}"\n'
            env = {"PATH": f"{root}/app/usr/bin:{root}/venv/bin:/usr/bin:/bin", "VIRTUAL_ENV": f"{root}/venv"}
            out = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), f"{root}/app/usr/bin:/usr/bin:/bin|unset")
            # Without a bundled Python the PATH is left alone.
            (root / "app/usr/bin/python3").unlink()
            out = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout.strip(), f"{env['PATH']}|{root}/venv")


class TestLoaderInBinV1043(unittest.TestCase):
    """v1.0.43: `loader_in_bin: true` copies ld-linux to usr/bin; AppRun and shims prefer it."""

    def _appdir(self, td):
        appdir = Path(td) / "App.AppDir"
        libdir = appdir / "usr/lib/x86_64-linux-gnu"
        _write_exec(libdir / "ld-linux-x86-64.so.2", '#!/bin/sh\necho "LOADER $0"\n')
        _write_exec(appdir / "usr/bin/demo", "#!/bin/false\n")
        (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo\n")
        _write_exec(appdir / "AppRun", render_libc_apprun())
        return appdir

    def _run(self, exe):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        res = subprocess.run([str(exe)], capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()

    def test_install_copies_loader_and_apprun_prefers_it(self):
        from pydeb2ai.appdir import install_loader_in_bin
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            self.assertTrue(self._run(appdir / "AppRun").endswith("/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"))
            # Off, or without bundle_libc: nothing is copied.
            self.assertIsNone(install_loader_in_bin(appdir, bundle_libc=True, enabled=False))
            self.assertIsNone(install_loader_in_bin(appdir, bundle_libc=False, enabled=True))
            self.assertFalse((appdir / "usr/bin/ld-linux-x86-64.so.2").exists())
            dest = install_loader_in_bin(appdir, bundle_libc=True, enabled=True)
            self.assertEqual(dest, appdir / "usr/bin/ld-linux-x86-64.so.2")
            self.assertFalse(dest.is_symlink())
            self.assertTrue(os.access(dest, os.X_OK))
            # Idempotent.
            self.assertEqual(install_loader_in_bin(appdir, bundle_libc=True, enabled=True), dest)
            self.assertTrue(self._run(appdir / "AppRun").endswith("/usr/bin/ld-linux-x86-64.so.2"))

    def test_symlink_in_bin_is_replaced_by_copy(self):
        from pydeb2ai.appdir import install_loader_in_bin
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            link = appdir / "usr/bin/ld-linux-x86-64.so.2"
            link.symlink_to("../lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
            # A symlink would make /proc/self/exe the lib dir again, so it is not preferred.
            self.assertNotIn("/usr/bin/", self._run(appdir / "AppRun").split(" ", 1)[1])
            dest = install_loader_in_bin(appdir, bundle_libc=True, enabled=True)
            self.assertFalse(dest.is_symlink())
            self.assertIn("LOADER", dest.read_text())

    def test_shims_prefer_loader_in_bin(self):
        from pydeb2ai.apprun import render_ld_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            _write_exec(appdir / "usr/bin/helper", render_ld_shim('$SELF_DIR/../..', '$SELF_DIR/helper.bin'))
            self.assertTrue(self._run(appdir / "usr/bin/helper").endswith("/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"))
            shutil.copy2(appdir / "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2", appdir / "usr/bin/ld-linux-x86-64.so.2")
            self.assertTrue(self._run(appdir / "usr/bin/helper").endswith("/usr/bin/ld-linux-x86-64.so.2"))

    def test_glycin_bwrap_shim_prefers_loader_in_bin(self):
        from pydeb2ai.appdir import install_glycin_bwrap_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            (appdir / "usr/libexec/glycin-loaders").mkdir(parents=True)
            install_glycin_bwrap_shim(appdir, bundle_libc=True)
            shutil.copy2(appdir / "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2", appdir / "usr/bin/ld-linux-x86-64.so.2")
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            res = subprocess.run([str(appdir / "usr/bin/bwrap"), "--ro-bind", "/", "/", "/usr/libexec/glycin-loaders/x"],
                                 capture_output=True, text=True, env=env, timeout=20)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(res.stdout.strip().endswith("/usr/bin/ld-linux-x86-64.so.2"), res.stdout)
            self.assertEqual(subprocess.run(["sh", "-n", str(appdir / "usr/bin/bwrap")]).returncode, 0)

    def test_recipe_key(self):
        from pydeb2ai.recipe import load_recipe_text
        r = load_recipe_text("app: demo\nbundle_libc: true\nloader_in_bin: true\ningredients:\n  packages: [demo]\n")
        self.assertTrue(r.loader_in_bin)
        r = load_recipe_text("app: demo\ningredients:\n  packages: [demo]\n")
        self.assertFalse(r.loader_in_bin)


class TestNativeAppRunForTypelibsV1050(unittest.TestCase):
    """v1.0.50: a native AppDir with bundled typelibs gets the script that sets GI_TYPELIB_PATH."""

    def test_bundled_typelibs_select_native_script(self):
        from pydeb2ai.apprun import bundled_gi_typelib_dirs, write_apprun
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            gi = appdir / "usr/lib/x86_64-linux-gnu/girepository-1.0"
            gi.mkdir(parents=True)
            (gi / "Gtk-3.0.typelib").write_bytes(b"GOBJ")
            self.assertEqual(bundled_gi_typelib_dirs(appdir), ["usr/lib/x86_64-linux-gnu/girepository-1.0"])
            write_apprun(appdir=appdir, bundle_libc=False, union=False, arch="x86_64", env={})
            text = (appdir / "AppRun").read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#!/bin/sh"))
            self.assertIn("GI_TYPELIB_PATH", text)

    def test_without_typelibs_keeps_upstream_binary(self):
        from pydeb2ai.apprun import bundled_gi_typelib_dirs, write_apprun
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "app"
            cache = Path(td) / "cache"
            cache.mkdir()
            (cache / "AppRun-x86_64").write_bytes(b"\x7fELF-upstream")
            # An empty typelib dir does not count.
            (appdir / "usr/lib/x86_64-linux-gnu/girepository-1.0").mkdir(parents=True)
            self.assertEqual(bundled_gi_typelib_dirs(appdir), [])
            # v1.0.52: the upstream AppRun is a pinned, checked download (tools.py).
            from unittest import mock
            with mock.patch("pydeb2ai.apprun.fetch_pinned_tool", return_value=cache / "AppRun-x86_64"):
                write_apprun(appdir=appdir, bundle_libc=False, union=False, arch="x86_64", env={},
                             cache_dir=cache)
            self.assertEqual((appdir / "AppRun").read_bytes(), b"\x7fELF-upstream")
