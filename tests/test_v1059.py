"""v1.0.59: Qt6 qt.conf, Qt6 and plugin/data-dir AppRun defaults, compiled-in /usr report."""
import os
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import (
    configure_qt_conf,
    path_env_defaults,
    qt6_conf_dirs,
    qt6_env_defaults,
)
import logging

from pydeb2ai.report import compiled_usr_paths, env_covered_paths, log_compiled_usr_paths

T = "x86_64-linux-gnu"


def _touch(path: Path, data: bytes = b"") -> Path:
    """Create `path` (and its parents) holding `data`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _elf(strings: bytes) -> bytes:
    """A file `read_elf_info` accepts (a minimal ELF64 header, no dynamic section) with `strings`."""
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2  # ELFCLASS64
    header[5] = 1  # little endian
    header[6] = 1
    return bytes(header) + b"\0" + strings + b"\0"


def _conf(path: Path) -> dict:
    """The [Paths] keys of a qt.conf."""
    out = {}
    for line in path.read_text().splitlines():
        if " = " in line:
            k, v = line.split(" = ", 1)
            out[k] = v
    return out


class TestQt6Conf(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = Path(self._tmp.name) / "X.AppDir"
        _touch(self.app / f"usr/lib/{T}/libQt6Core.so.6")
        _touch(self.app / f"usr/lib/{T}/qt6/plugins/platforms/libqxcb.so")
        # Debian layout: the real loader in usr/lib/<triplet>, lib64 holds a symlink.
        _touch(self.app / f"usr/lib/{T}/ld-linux-x86-64.so.2")
        (self.app / "lib64").mkdir()
        os.symlink(f"../usr/lib/{T}/ld-linux-x86-64.so.2", self.app / "lib64/ld-linux-x86-64.so.2")

    def tearDown(self):
        self._tmp.cleanup()

    def test_written_in_usr_bin_and_next_to_the_real_loader(self):
        dirs = qt6_conf_dirs(self.app)
        self.assertEqual([d.relative_to(self.app).as_posix() for d in dirs], ["usr/bin", f"usr/lib/{T}"])
        configure_qt_conf(self.app)
        self.assertEqual(_conf(self.app / "usr/bin/qt.conf")["Prefix"], "..")
        self.assertEqual(_conf(self.app / f"usr/lib/{T}/qt.conf")["Prefix"], "../..")
        self.assertFalse((self.app / "lib64/qt.conf").exists())

    def test_keys_point_into_bundle_only_when_it_has_the_dir(self):
        _touch(self.app / "usr/lib/qt6/libexec/QtWebEngineProcess")
        _touch(self.app / "usr/share/qt6/resources/qtwebengine_resources.pak")
        # Only WebEngine's locales: Qt's own catalogues stay the host's.
        _touch(self.app / "usr/share/qt6/translations/qtwebengine_locales/it.pak")
        configure_qt_conf(self.app)
        conf = _conf(self.app / "usr/bin/qt.conf")
        self.assertEqual(conf["LibraryExecutables"], "lib/qt6/libexec")
        self.assertEqual(conf["Data"], "share/qt6")
        self.assertEqual(conf["Translations"], "/usr/share/qt6/translations")
        self.assertEqual(conf["Binaries"], "/usr/lib/qt6/bin")
        # Plugins and QML keep the host dirs as a fallback; the bundle's come from env.
        self.assertEqual(conf["Plugins"], f"/usr/lib/{T}/qt6/plugins")
        self.assertEqual(conf["QmlImports"], f"/usr/lib/{T}/qt6/qml")
        _touch(self.app / "usr/share/qt6/translations/qtbase_it.qm")
        configure_qt_conf(self.app)
        self.assertEqual(_conf(self.app / "usr/bin/qt.conf")["Translations"], "share/qt6/translations")

    def test_env_defaults(self):
        env = qt6_env_defaults(self.app)
        self.assertEqual(env, {"QT_PLUGIN_PATH": f"$HERE/usr/lib/{T}/qt6/plugins"})
        _touch(self.app / f"usr/lib/{T}/qt6/qml/QtQuick/qmldir")
        _touch(self.app / "usr/share/qt6/translations/qtwebengine_locales/it.pak")
        env = qt6_env_defaults(self.app)
        self.assertEqual(env["QML_IMPORT_PATH"], f"$HERE/usr/lib/{T}/qt6/qml")
        self.assertEqual(env["QTWEBENGINE_LOCALES_PATH"], "$HERE/usr/share/qt6/translations/qtwebengine_locales")

    def test_qt5_only_keeps_the_old_prefix_file(self):
        (self.app / f"usr/lib/{T}/libQt6Core.so.6").unlink()
        (self.app / f"usr/lib/{T}/qt5").mkdir(parents=True)
        configure_qt_conf(self.app)
        self.assertEqual((self.app / "usr/bin/qt.conf").read_text(), f"[Paths]\nPrefix = ../lib/{T}/qt5\n")
        # v1.1.14: and next to the bundled loader, which Qt5 sees as its executable.
        self.assertEqual((self.app / f"usr/lib/{T}/qt.conf").read_text(), "[Paths]\nPrefix = qt5\n")
        self.assertEqual(qt6_env_defaults(self.app), {})


class TestPathEnvDefaults(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = Path(self._tmp.name) / "X.AppDir"

    def tearDown(self):
        self._tmp.cleanup()

    def test_only_bundled_non_empty_dirs(self):
        self.assertEqual(path_env_defaults(self.app), {})
        _touch(self.app / f"usr/lib/{T}/gegl-0.4/common.so")
        _touch(self.app / f"usr/lib/{T}/babl-0.1/x86-64-v2/a.so")
        (self.app / f"usr/lib/{T}/libdecor/plugins-1").mkdir(parents=True)  # empty: skipped
        _touch(self.app / "usr/share/tcltk/tcl8.6/init.tcl")
        env = path_env_defaults(self.app)
        self.assertEqual(env["GEGL_PATH"], f"$HERE/usr/lib/{T}/gegl-0.4")
        self.assertEqual(env["BABL_PATH"], f"$HERE/usr/lib/{T}/babl-0.1")
        self.assertEqual(env["TCL_LIBRARY"], "$HERE/usr/share/tcltk/tcl8.6")
        self.assertNotIn("LIBDECOR_PLUGIN_DIR", env)

    def test_magic_needs_a_bundled_libmagic(self):
        _touch(self.app / "usr/lib/file/magic.mgc")
        self.assertNotIn("MAGIC", path_env_defaults(self.app))
        _touch(self.app / f"usr/lib/{T}/libmagic.so.1.0.0")
        self.assertEqual(path_env_defaults(self.app)["MAGIC"], "$HERE/usr/lib/file/magic.mgc")


class TestCompiledUsrPaths(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.app = Path(self._tmp.name) / "X.AppDir"
        _touch(self.app / f"usr/lib/{T}/gegl-0.4/common.so")
        _touch(self.app / "usr/share/locale/it/LC_MESSAGES/foo.mo")
        _touch(self.app / "usr/share/icons/hicolor/index.theme")
        _touch(self.app / f"usr/lib/{T}/libfoo.so.1", _elf(
            f"/usr/lib/{T}/gegl-0.4\0/usr/share/locale\0/usr/share/icons\0/usr/share/nothere\0"
            f"/usr/lib/{T}\0".encode()))
        _touch(self.app / "usr/bin/bar", _elf(b"/usr/share/locale\0"))
        # Patched by binpatch: never matches.
        _touch(self.app / "usr/bin/baz", _elf(b"././share/locale\0"))

    def tearDown(self):
        self._tmp.cleanup()

    def test_reports_bundled_dirs_known_only_by_host_path(self):
        found = compiled_usr_paths(self.app)
        self.assertEqual(sorted(found), [f"usr/lib/{T}/gegl-0.4", "usr/share/locale"])
        self.assertEqual(sorted(found["usr/share/locale"]), ["usr/bin/bar", f"usr/lib/{T}/libfoo.so.1"])

    def test_env_covered_dirs_left_out(self):
        covered = env_covered_paths({"GEGL_PATH": f"$HERE/usr/lib/{T}/gegl-0.4",
                                     "X": "${HERE}/usr/share/locale/:$HOME/x"})
        self.assertEqual(covered, [f"usr/lib/{T}/gegl-0.4", "usr/share/locale"])
        self.assertEqual(compiled_usr_paths(self.app, covered), {})

    def test_log_splits_by_what_the_host_has(self):
        host = Path(self._tmp.name) / "host"
        (host / "usr/share/locale").mkdir(parents=True)
        with self.assertLogs("pydeb2ai.report", logging.INFO) as cm:
            log_compiled_usr_paths(compiled_usr_paths(self.app), host_root=host)
        text = "\n".join(cm.output)
        self.assertIn("this host lacks them", text)
        self.assertIn(f"/usr/lib/{T}/gegl-0.4: libfoo.so.1", text)
        self.assertIn("so the host's copy is used: /usr/share/locale", text)


if __name__ == "__main__":
    unittest.main()
