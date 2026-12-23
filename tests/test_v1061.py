"""v1.0.61: bundle_libc AppRun drops the host's LD_PRELOAD, the debug log lists the
environment, and verified recipes no longer set the Qt6 paths the build sets."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apprun import render_libc_apprun
from pydeb2ai.recipe import load_recipe_file

ROOT = Path(__file__).resolve().parent.parent
# A preload path that does not exist: the system loader only warns about it.
_PRELOAD = "/nonexistent/libhost-preload.so"


def _app(td: str, apprun: str) -> Path:
    """An AppDir whose fake loader prints LD_PRELOAD as the app would see it."""
    appdir = Path(td) / "App.AppDir"
    for rel, text in (
        ("lib64/ld-linux-x86-64.so.2", '#!/bin/sh\necho "APP_LD_PRELOAD=${LD_PRELOAD-unset}"\n'),
        ("usr/bin/demo", "#!/bin/false\n"),
        ("AppRun", apprun),
    ):
        path = appdir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    (appdir / "demo.desktop").write_text("[Desktop Entry]\nExec=demo\n")
    return appdir


def _run(appdir: Path, **extra: str) -> subprocess.CompletedProcess:
    """Run AppRun with a minimal environment plus `extra`."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **extra}
    return subprocess.run([str(appdir / "AppRun")], capture_output=True, text=True, env=env, cwd=str(appdir.parent))


class TestDropHostLdPreload(unittest.TestCase):
    def test_script_is_valid_sh(self):
        script = render_libc_apprun(host_env=["PATH", "LD_PRELOAD"])
        self.assertIn("PYDEB2AI_KEEP_LD_PRELOAD", script)
        res = subprocess.run(["sh", "-n"], input=script, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_dropped_by_default_kept_on_request(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _app(td, render_libc_apprun())
            self.assertIn("APP_LD_PRELOAD=unset", _run(appdir, LD_PRELOAD=_PRELOAD).stdout)
            kept = _run(appdir, LD_PRELOAD=_PRELOAD, PYDEB2AI_KEEP_LD_PRELOAD="1").stdout
            self.assertIn(f"APP_LD_PRELOAD={_PRELOAD}", kept)

    def test_recipe_env_preload_wins(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _app(td, render_libc_apprun({"LD_PRELOAD": "$HERE/usr/lib/libmine.so"}))
            out = _run(appdir, LD_PRELOAD=_PRELOAD).stdout
            self.assertIn(f"APP_LD_PRELOAD={appdir}/usr/lib/libmine.so", out)

    def test_host_value_saved_for_host_programs(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _app(td, render_libc_apprun(host_env=["PATH", "LD_PRELOAD"]))
            loader = appdir / "lib64/ld-linux-x86-64.so.2"
            loader.write_text('#!/bin/sh\necho "SAVED=${PYDEB2AI_HOST_LD_PRELOAD-none}"\n')
            self.assertIn(f"SAVED={_PRELOAD}", _run(appdir, LD_PRELOAD=_PRELOAD).stdout)


class TestDebugLogEnvironment(unittest.TestCase):
    def test_debug_log_lists_sorted_environment(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = _app(td, render_libc_apprun({"MY_VAR": "x"}))
            log = Path(td) / "trace.log"
            res = _run(appdir, APPIMAGE_DEBUG_LOG=str(log), ZZ_LAST="1", AA_FIRST="1")
            self.assertEqual(res.returncode, 0, res.stderr)
            text = log.read_text()
            self.assertIn("--- environment ---", text)
            env_part = text.split("--- environment ---", 1)[1].splitlines()
            self.assertIn("MY_VAR=x", env_part)
            self.assertIn(f"APPDIR={appdir}", env_part)
            self.assertLess(env_part.index("AA_FIRST=1"), env_part.index("ZZ_LAST=1"))


class TestQt6ConfNextToQtPrograms(unittest.TestCase):
    """A native AppDir starts Qt6 programs outside usr/bin directly (Sigil's
    usr/lib/<triplet>/sigil/sigil, QtWebEngineProcess), so they get a qt.conf too."""

    def test_written_next_to_every_qt6_program(self):
        from unittest import mock
        from pydeb2ai.appdir import configure_qt_conf
        from pydeb2ai.report import ElfInfo
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "X.AppDir"
            files = {
                "usr/lib/x86_64-linux-gnu/libQt6Core.so.6": ElfInfo(soname="libQt6Core.so.6"),
                "usr/lib/qt6/libexec/QtWebEngineProcess": ElfInfo(True, ["libQt6WebEngineCore.so.6"]),
                "usr/lib/x86_64-linux-gnu/sigil/sigil": ElfInfo(True, ["libQt6Widgets.so.6"]),
                "usr/lib/x86_64-linux-gnu/other/tool": ElfInfo(True, ["libc.so.6"]),
            }
            for rel in files:
                (app / rel).parent.mkdir(parents=True, exist_ok=True)
                (app / rel).write_bytes(b"")
            (app / "usr/share/qt6/resources").mkdir(parents=True)
            (app / "usr/share/qt6/resources/qtwebengine_resources.pak").write_bytes(b"")
            elfs = [(app / rel, info) for rel, info in files.items()]
            with mock.patch("pydeb2ai.report.iter_elf_files", return_value=elfs):
                configure_qt_conf(app)
            conf = (app / "usr/lib/qt6/libexec/qt.conf").read_text()
            self.assertIn("Prefix = ../../..", conf)
            self.assertIn("Data = share/qt6", conf)
            self.assertIn("Prefix = ../../..", (app / "usr/lib/x86_64-linux-gnu/sigil/qt.conf").read_text())
            self.assertFalse((app / "usr/lib/x86_64-linux-gnu/other/qt.conf").exists())


class TestRecipesWithoutQt6Paths(unittest.TestCase):
    """The values the build sets itself for a bundled Qt6 (v1.0.59) are gone from recipes."""

    BUILD_SET = {
        "QT_PLUGIN_PATH": "$HERE/usr/lib/x86_64-linux-gnu/qt6/plugins",
        "QML_IMPORT_PATH": "$HERE/usr/lib/x86_64-linux-gnu/qt6/qml",
        "QTWEBENGINEPROCESS_PATH": "$HERE/usr/lib/qt6/libexec/QtWebEngineProcess",
        "QTWEBENGINE_RESOURCES_PATH": "$HERE/usr/share/qt6/resources/",
        "QTWEBENGINE_LOCALES_PATH": "$HERE/usr/share/qt6/translations/qtwebengine_locales/",
    }

    def test_no_verified_recipe_repeats_them(self):
        found = []
        for path in sorted((ROOT / "verified_yml").rglob("*.yml")):
            env = load_recipe_file(path).env
            for key, value in self.BUILD_SET.items():
                if env.get(key, "").rstrip("/") == value.rstrip("/"):
                    found.append(f"{path.relative_to(ROOT)}: {key}")
        self.assertEqual(found, [])

    def test_qt5_and_upstream_qt_paths_stay(self):
        env = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Vlc.yml").env
        self.assertEqual(env["QT_PLUGIN_PATH"], "$HERE/usr/lib/x86_64-linux-gnu/qt5/plugins")
        env = load_recipe_file(ROOT / "verified_yml/forky_on_forky/Zoom.yml").env
        self.assertEqual(env["QT_PLUGIN_PATH"], "$HERE/usr/bin/Qt/plugins")


if __name__ == "__main__":
    unittest.main()


class TestPandocDataDir(unittest.TestCase):
    """v1.0.61: a bundled pandoc-data gets `pandoc_datadir` (Debian's pandoc names /usr/share/pandoc)."""

    def test_pandoc_datadir_set_for_bundled_data(self):
        from pydeb2ai.appdir import path_env_defaults
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "X.AppDir"
            app.mkdir()
            self.assertNotIn("pandoc_datadir", path_env_defaults(app))
            (app / "usr/share/pandoc/data").mkdir(parents=True)
            (app / "usr/share/pandoc/data/abbreviations").write_text("Mr.\n")
            self.assertEqual(path_env_defaults(app)["pandoc_datadir"], "$HERE/usr/share/pandoc")
