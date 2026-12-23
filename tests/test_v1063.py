"""v1.0.63: the smoke test's window check (a small X11 client), window and icon matching
(StartupWMClass, `startup_wm_class:`, the desktop icon report), and the pinned AppImage
runtime."""
import os
import shutil
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from pydeb2ai.appdir import desktop_icon_report, set_startup_wm_class
from pydeb2ai.packager import ensure_runtime_file
from pydeb2ai.recipe import load_recipe_text
from pydeb2ai.smoketest import (
    SmokeResult,
    log_smoke_result,
    read_desktop_keys,
    run_smoke_test,
    window_match,
)
from pydeb2ai.tools import PINNED_TOOLS, runtime_name
from pydeb2ai.x11 import WindowInfo, write_png_bgrx

_DESKTOP = "[Desktop Entry]\nType=Application\nName=Demo\nExec=demo\nIcon=demo\n"


def _win(inst, cls, w=800, h=600, icon=False, title="Demo"):
    """A WindowInfo with the given WM_CLASS and size."""
    return WindowInfo(1, w, h, (inst, cls), title, icon)


class TestPng(unittest.TestCase):
    def test_bgrx_to_rgb_png(self):
        # 2x1 pixels: pure red, pure blue (BGRX order in memory).
        pixels = bytes([0, 0, 255, 0, 255, 0, 0, 0])
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "s.png"
            write_png_bgrx(out, pixels, 2, 1)
            data = out.read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        width, height = struct.unpack(">II", data[16:24])
        self.assertEqual((width, height), (2, 1))
        idat = data.index(b"IDAT")
        (length,) = struct.unpack(">I", data[idat - 4:idat])
        raw = zlib.decompress(data[idat + 4:idat + 4 + length])
        self.assertEqual(raw, b"\0" + bytes([255, 0, 0, 0, 0, 255]))


class TestWindowMatch(unittest.TestCase):
    def test_startup_wm_class_matches_class_or_instance(self):
        self.assertEqual(window_match([_win("gimp", "Gimp")], "gimp", "Gimp")[0], "wmclass")
        self.assertEqual(window_match([_win("gimp", "Gimp")], "org.gimp.GIMP", "gimp")[0], "wmclass")

    def test_wrong_startup_wm_class(self):
        status, suggestion = window_match([_win("kate", "kate")], "org.kde.kate", "Kate5")
        self.assertEqual((status, suggestion), ("none", "kate"))

    def test_name_only_match(self):
        self.assertEqual(window_match([_win("org.kde.kate", "org.kde.kate")], "org.kde.kate", ""),
                         ("name", "org.kde.kate"))

    def test_no_match_suggests_biggest_window(self):
        wins = [_win("splash", "Splash", 200, 100), _win("blender", "Blender", 1200, 700)]
        self.assertEqual(window_match(wins, "blender", "x"), ("none", "Blender"))
        self.assertEqual(window_match(wins, "org.blender.Blender", ""), ("none", "Blender"))

    def test_no_class(self):
        self.assertEqual(window_match([_win("", "")], "demo", ""), ("nowindow", ""))


class TestDesktopKeys(unittest.TestCase):
    def test_read_and_set(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            desk = appdir / "org.demo.App.desktop"
            desk.write_text(_DESKTOP + "\n[Desktop Action new]\nName=New\nExec=demo --new\n"
                            "StartupWMClass=not-this-one\n")
            self.assertEqual(read_desktop_keys(appdir), ("org.demo.App", ""))
            self.assertTrue(set_startup_wm_class(desk, "Demo"))
            text = desk.read_text()
            self.assertIn("Icon=demo\nStartupWMClass=Demo\n\n[Desktop Action new]", text)
            self.assertEqual(read_desktop_keys(appdir), ("org.demo.App", "Demo"))
            # Replacing keeps one line; the same value again changes nothing.
            self.assertTrue(set_startup_wm_class(desk, "Other"))
            self.assertEqual(desk.read_text().count("StartupWMClass=Other"), 1)
            self.assertFalse(set_startup_wm_class(desk, "Other"))
            self.assertFalse(set_startup_wm_class(desk, " "))

    def test_set_without_other_groups(self):
        with tempfile.TemporaryDirectory() as td:
            desk = Path(td) / "demo.desktop"
            desk.write_text(_DESKTOP)
            set_startup_wm_class(desk, "Demo")
            self.assertTrue(desk.read_text().endswith("Icon=demo\nStartupWMClass=Demo\n"))

    def test_recipe_key(self):
        r = load_recipe_text("app: Demo\nstartup_wm_class: Demo\ningredients:\n  dist: trixie\n")
        self.assertEqual(r.startup_wm_class, "Demo")
        self.assertEqual(load_recipe_text("app: Demo\n").startup_wm_class, "")


class TestIconReport(unittest.TestCase):
    def _appdir(self, td, icon_line="Icon=demo"):
        appdir = Path(td)
        desk = appdir / "demo.desktop"
        desk.write_text(_DESKTOP.replace("Icon=demo", icon_line))
        return appdir, desk

    def test_missing_and_absolute(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, desk = self._appdir(td, "Comment=x")
            self.assertEqual(desktop_icon_report(appdir, desk)[0][0], "warning")
            appdir, desk = self._appdir(td, "Icon=/usr/share/pixmaps/demo.png")
            level, msg = desktop_icon_report(appdir, desk)[0]
            self.assertEqual(level, "warning")
            self.assertIn("absolute path", msg)

    def test_theme_copies(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, desk = self._appdir(td)
            level, msg = desktop_icon_report(appdir, desk)[0]
            self.assertEqual(level, "info")
            self.assertIn("no copy in usr/share/icons/hicolor", msg)
            small = appdir / "usr/share/icons/hicolor/48x48/apps"
            small.mkdir(parents=True)
            (small / "demo.png").write_bytes(b"png")
            self.assertIn("48x48", desktop_icon_report(appdir, desk)[0][1])
            big = appdir / "usr/share/icons/hicolor/256x256/apps"
            big.mkdir(parents=True)
            (big / "demo.png").write_bytes(b"png")
            self.assertEqual(desktop_icon_report(appdir, desk), [])
            shutil.rmtree(big)
            scal = appdir / "usr/share/icons/hicolor/scalable/apps"
            scal.mkdir(parents=True)
            (scal / "demo.svg").write_text("<svg/>")
            self.assertEqual(desktop_icon_report(appdir, desk), [])


class TestWindowLog(unittest.TestCase):
    def _log(self, res):
        with self.assertLogs("pydeb2ai.smoketest", level="INFO") as cm:
            log_smoke_result(res)
        return "\n".join(cm.output)

    def test_no_window(self):
        text = self._log(SmokeResult(still_running=True, window_checked=True))
        self.assertIn("WARNING:pydeb2ai.smoketest:Smoke test: the app kept running for 10 s but showed no window", text)

    def test_mismatch_and_name_only(self):
        win = _win("demo-bin", "Demo-bin", icon=True)
        res = SmokeResult(still_running=True, window_checked=True, windows={(win.wm_class, "t"): win},
                          first_window_after=1.5, desktop_id="org.demo.App", startup_wm_class="")
        text = self._log(res)
        self.assertIn("window(s) shown after 1.5 s", text)
        self.assertIn("WARNING:pydeb2ai.smoketest:Smoke test: no window matches org.demo.App.desktop", text)
        self.assertIn("`startup_wm_class: Demo-bin`", text)
        self.assertIn("the window's own icon", text)
        res.desktop_id = "demo-bin"
        text = self._log(res)
        self.assertIn("only by file name", text)
        self.assertNotIn("WARNING", text)
        res.startup_wm_class = "Demo-bin"
        self.assertIn("matches demo-bin.desktop (StartupWMClass=Demo-bin)", self._log(res))

    def test_display_error_is_info(self):
        text = self._log(SmokeResult(still_running=True, window_check_error="refused"))
        self.assertIn("could not ask the test display for windows (refused)", text)
        self.assertNotIn("WARNING", text)


@unittest.skipUnless(shutil.which("Xvfb") and shutil.which("xterm"), "needs Xvfb and xterm")
class TestLiveWindowCheck(unittest.TestCase):
    def test_xterm_window_class_and_screenshot(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            appdir = tdp / "Demo.AppDir"
            appdir.mkdir()
            (appdir / "AppRun").write_text("#!/bin/sh\nexec xterm -class DemoTerm -T Demo\n")
            (appdir / "AppRun").chmod(0o755)
            (appdir / "demoterm.desktop").write_text(_DESKTOP)
            res = run_smoke_test(appdir, tdp, seconds=3)
            self.assertTrue(res.window_checked, res.window_check_error)
            classes = {w.wm_class[1] for w in res.windows.values()}
            self.assertIn("DemoTerm", classes)
            self.assertEqual(window_match(res.windows.values(), res.desktop_id, res.startup_wm_class)[0], "name")
            self.assertIsNotNone(res.screenshot)
            self.assertTrue(res.screenshot.read_bytes().startswith(b"\x89PNG"))


class TestPinnedRuntime(unittest.TestCase):
    def test_pins(self):
        for arch in ("x86_64", "aarch64"):
            pin = PINNED_TOOLS[runtime_name(arch)]
            self.assertIn("/AppImage/type2-runtime/releases/download/2025", pin.url)
            self.assertNotIn("continuous", pin.url)
            self.assertEqual(len(pin.sha256), 64)

    def test_env_override(self):
        with tempfile.TemporaryDirectory() as td:
            own = Path(td) / "rt"
            own.write_bytes(b"x")
            with mock.patch.dict(os.environ, {"PYDEB2AI_RUNTIME_FILE": str(own)}):
                self.assertEqual(ensure_runtime_file("x86_64", Path(td)), own.resolve())
            with mock.patch.dict(os.environ, {"PYDEB2AI_RUNTIME_FILE": str(own) + ".none"}):
                with self.assertRaises(RuntimeError):
                    ensure_runtime_file("x86_64", Path(td))
            with mock.patch.dict(os.environ, {"PYDEB2AI_RUNTIME_FILE": ""}), \
                 mock.patch("pydeb2ai.packager.fetch_pinned_tool", return_value=Path("/x")) as fetch:
                self.assertEqual(ensure_runtime_file("aarch64", Path(td)), Path("/x"))
                fetch.assert_called_once_with(runtime_name("aarch64"), Path(td))


if __name__ == "__main__":
    unittest.main()
