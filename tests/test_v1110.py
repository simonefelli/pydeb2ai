"""v1.1.10: lessons from 30 more hard Anylinux apps drafted with a plain --draft:
the main package's .desktop file wins (Extension Manager), Qt5 apps next to Qt6 find
their QML modules (KTouch), the draft's Python path rewrite skips pruned doc files
(Hatari), the smoke test reports error dialogs and QML errors, and drafts set
startup_wm_class from the Exec= program."""
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import (_desktop_rank, copy_desktop_files, main_package_desktop_names,
                             normalize_and_validate_desktop, qt6_conf_text)
from pydeb2ai.drafter import guess_startup_wm_class, inspect_extracted_deb
from pydeb2ai.smoketest import SmokeResult, _QML_ERROR_RE, error_dialog_warnings, small_window_note
from pydeb2ai.x11 import WindowInfo


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _desktop(name: str, exec_line: str, extra: str = "") -> str:
    return f"[Desktop Entry]\nType=Application\nName={name}\nExec={exec_line}\nIcon=x\n{extra}"


class MainPackageDesktop(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.appdir = Path(self._td.name) / "app.AppDir"
        apps = self.appdir / "usr/share/applications"
        self.own = _write(apps / "com.mattjakeman.ExtensionManager.desktop",
                          _desktop("Extension Manager", "extension-manager %U"))
        self.dep = _write(apps / "org.gnome.Settings.desktop", _desktop("Settings", "gnome-control-center"))
        for prog in ("extension-manager", "gnome-control-center"):
            _write(self.appdir / "usr/bin" / prog, "#!/bin/sh\n")

    def test_dependency_file_won_without_preferred(self):
        # The v1.1.9 behaviour: the shorter dependency file wins the tie.
        ranked = sorted([self.own, self.dep], key=lambda p: _desktop_rank(p, "gnome-shell-extension-manager", self.appdir))
        self.assertEqual(ranked[0], self.dep)

    def test_main_package_file_wins(self):
        preferred = frozenset({"com.mattjakeman.ExtensionManager.desktop"})
        desktop = normalize_and_validate_desktop(self.appdir, "gnome-shell-extension-manager", preferred)
        self.assertEqual(desktop.name, "com.mattjakeman.ExtensionManager.desktop")

    def test_copy_keeps_only_own_matches(self):
        apps = self.appdir / "usr/share/applications"
        _write(apps / "foo.desktop", _desktop("Foo", "extension-manager"))
        _write(apps / "org.other.foo.desktop", _desktop("Other", "gnome-control-center"))
        copy_desktop_files(self.appdir, "foo", frozenset({"foo.desktop"}))
        self.assertTrue((self.appdir / "foo.desktop").is_file())
        self.assertFalse((self.appdir / "org.other.foo.desktop").exists())

    def test_copy_without_own_match_unchanged(self):
        apps = self.appdir / "usr/share/applications"
        _write(apps / "org.other.foo.desktop", _desktop("Other", "gnome-control-center"))
        copy_desktop_files(self.appdir, "foo", frozenset({"bar.desktop"}))
        self.assertTrue((self.appdir / "org.other.foo.desktop").is_file())

    def test_main_package_names_need_its_deb(self):
        self.assertEqual(main_package_desktop_names([Path("/nonexistent/other_1_amd64.deb")], "app"), frozenset())
        self.assertEqual(main_package_desktop_names([], ""), frozenset())


class Qt5QmlNextToQt6(unittest.TestCase):
    def test_qml2imports_for_bundled_qt5_qml(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            lib = appdir / "usr/lib/x86_64-linux-gnu"
            (lib / "qt6/plugins").mkdir(parents=True)
            _write(lib / "qt5/qml/QtQml/qmldir", "module QtQml\n")
            text = qt6_conf_text(appdir, appdir / "usr/bin", "x86_64-linux-gnu")
            self.assertIn("Qml2Imports = lib/x86_64-linux-gnu/qt5/qml", text)
            self.assertIn("QmlImports = /usr/lib/x86_64-linux-gnu/qt6/qml", text)

    def test_no_qml2imports_without_qt5_qml(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/lib/x86_64-linux-gnu/qt6/plugins").mkdir(parents=True)
            self.assertNotIn("Qml2Imports", qt6_conf_text(appdir, appdir / "usr/bin", "x86_64-linux-gnu"))


class PythonConstantsSkipDocs(unittest.TestCase):
    def test_doc_example_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/share/hatari/hconsole").mkdir(parents=True)
            _write(root / "usr/share/doc/hatari/hconsole/example.py",
                   'sys.path.append("/usr/share/hatari/hconsole")\n')
            _write(root / "usr/share/hatari/hconsole/hconsole.py",
                   'DATA = "/usr/share/hatari/hconsole"\n')
            found = inspect_extracted_deb(root, "hatari").python_data_paths
            self.assertNotIn("usr/share/doc/hatari/hconsole/example.py", found)
            self.assertIn("usr/share/hatari/hconsole/hconsole.py", found)


def _win(w, h, title="", cls=("app", "App")):
    return WindowInfo(1, w, h, cls, title, False)


class ErrorDialogs(unittest.TestCase):
    def _result(self, *wins, running=True, terminal=False):
        r = SmokeResult(still_running=running, terminal_app=terminal, window_checked=True)
        for i, w in enumerate(wins):
            r.windows[((str(i), ""), w.title)] = w
        return r

    def test_error_title(self):
        reasons = error_dialog_warnings(self._result(_win(544, 140, "PrusaSlicer - Switching language failed")))
        self.assertTrue(any("Switching language failed" in r for r in reasons))

    def test_small_only_window_is_a_note(self):
        result = self._result(_win(500, 87, "Typewriting Trainer"))
        self.assertEqual(error_dialog_warnings(result), [])
        self.assertIn("500x87", small_window_note(result))

    def test_main_window_is_fine(self):
        result = self._result(_win(1024, 640, "Sayonara 1.11"), _win(5, 5))
        self.assertEqual(error_dialog_warnings(result), [])
        self.assertEqual(small_window_note(result), "")

    def test_terminal_app_skipped(self):
        self.assertEqual(error_dialog_warnings(self._result(_win(300, 50, "Error"), terminal=True)), [])

    def test_qml_error_lines(self):
        self.assertTrue(_QML_ERROR_RE.search("qrc:/ktouch/qml/main.qml:38:5: QtObject is not a type "))
        self.assertTrue(_QML_ERROR_RE.search('file:///a/b.qml:3:1: module "org.kde.desktop" is not installed'))
        self.assertFalse(_QML_ERROR_RE.search("qrc:/ktouch/qml/keyboard/KeyItem.qml:193: TypeError: Cannot read property"))


class StartupWmClassGuess(unittest.TestCase):
    def _guess(self, name, text, pkg="app"):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "usr/share/applications" / name, text)
            return guess_startup_wm_class(root, [f"usr/share/applications/{name}"], pkg)

    def test_program_name_when_file_name_differs(self):
        self.assertEqual(self._guess("org.kde.ktouch.desktop", _desktop("KTouch", "ktouch")), "ktouch")
        self.assertEqual(self._guess("org.clementine_player.Clementine.desktop",
                                     _desktop("Clementine", "/usr/bin/clementine %U")), "clementine")

    def test_left_alone(self):
        self.assertEqual(self._guess("spek.desktop", _desktop("Spek", "spek %F")), "")
        self.assertEqual(self._guess("org.mixxx.Mixxx.desktop",
                                     _desktop("Mixxx", "mixxx", "StartupWMClass=org.mixxx.mixxx\n")), "")
        self.assertEqual(self._guess("org.x.Tool.desktop", _desktop("Tool", "tool", "Terminal=true\n")), "")
        self.assertEqual(self._guess("org.x.Tool.desktop", _desktop("Tool", "sh -c 'tool'")), "")
        self.assertEqual(self._guess("org.x.Tool.desktop", _desktop("Tool", "python3 /usr/share/tool/main.py")), "")
        self.assertEqual(self._guess("org.x.Tool.desktop", _desktop("Tool", "env A=1 tool")), "")

    def test_action_exec_ignored(self):
        text = _desktop("Tool", "tool") + "\n[Desktop Action New]\nExec=other --new\nStartupWMClass=X\n"
        self.assertEqual(self._guess("org.x.Tool.desktop", text), "tool")


if __name__ == "__main__":
    unittest.main()
