import os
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


if __name__ == "__main__":
    unittest.main()
