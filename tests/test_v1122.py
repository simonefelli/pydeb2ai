"""v1.1.22: fixes from the seventh fresh set of 90 apps (v1.1.21 first try)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pydeb2ai.appdir import (  # noqa: E402
    _binpatch_bytes,
    _is_wrap_backup,
    apply_binpatch_files,
    bypass_qtchooser,
    configure_qt_conf,
    fix_desktop_file,
    link_share_in_chdir_dirs,
    relocate_named_config_files,
)
from pydeb2ai.apprun import _SH_PARSE_EXEC  # noqa: E402
from pydeb2ai.drafter import _SELF_EXE_RE, _java_launchers  # noqa: E402


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


class DesktopFixes(unittest.TestCase):
    def _fix(self, name, text):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / name
            p.write_text(text)
            fix_desktop_file(p)
            return p.read_text()

    def test_type_case(self):
        out = self._fix("gearhead2-sdl.desktop", "[Desktop Entry]\nType=application\nName=G\nExec=g\n")
        self.assertIn("Type=Application\n", out)

    def test_dbus_activatable_dropped_without_app_id_name(self):
        out = self._fix("mystiq.desktop", "[Desktop Entry]\nType=Application\nDBusActivatable=true\nExec=m\n")
        self.assertNotIn("DBusActivatable", out)

    def test_dbus_activatable_kept_with_app_id_name(self):
        out = self._fix("org.gnome.Notes.desktop",
                        "[Desktop Entry]\nType=Application\nDBusActivatable=true\nExec=n\n")
        self.assertIn("DBusActivatable=true", out)


class WrapBackups(unittest.TestCase):
    def test_real_bin_program_is_not_a_backup(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            _touch(d / "kodi.bin", b"\x7fELF" + b"\0" * 60, 0o755)
            self.assertFalse(_is_wrap_backup(d / "kodi.bin"))
            _touch(d / "tool", "#!/bin/sh\nexec ld-linux tool.bin\n", 0o755)
            _touch(d / "tool.bin", b"\x7fELF" + b"\0" * 60, 0o755)
            self.assertTrue(_is_wrap_backup(d / "tool.bin"))


class ExecArgs(unittest.TestCase):
    def test_usr_exec_argument_points_into_appimage(self):
        with tempfile.TemporaryDirectory() as td:
            here = Path(td)
            (here / "usr/share/scummvm/drascula/en").mkdir(parents=True)
            (here / "a.desktop").write_text(
                "[Desktop Entry]\nExec=scummvm -m 128 -p /usr/share/scummvm/drascula/en /usr/share/none drascula\n")
            script = f'HERE="{here}"\n_EXEC_ENV=""\n' + _SH_PARSE_EXEC + 'echo "$BIN_ARGS"\n'
            out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout
            self.assertIn(f"-p {here}/usr/share/scummvm/drascula/en /usr/share/none drascula", out)
        self.assertEqual(subprocess.run(["sh", "-n", "-c", _SH_PARSE_EXEC]).returncode, 0)


class QtTools(unittest.TestCase):
    def test_qtchooser_links_replaced(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/lib/qt5/bin/qmlscene", b"\x7fELF", 0o755)
            _touch(a / "usr/bin/qtchooser", b"\x7fELF", 0o755)
            (a / "usr/bin/qmlscene").symlink_to("qtchooser")
            (a / "usr/bin/moc").symlink_to("qtchooser")
            self.assertEqual(bypass_qtchooser(a), ["qmlscene"])
            self.assertEqual(os.readlink(a / "usr/bin/qmlscene"), "../lib/qt5/bin/qmlscene")
            self.assertEqual(os.readlink(a / "usr/bin/moc"), "qtchooser")

    def test_qt_conf_prefix_prefers_tree_with_qml(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/lib/qt5/bin").mkdir(parents=True)
            (a / "usr/lib/x86_64-linux-gnu/qt5/qml").mkdir(parents=True)
            (a / "usr/bin").mkdir(parents=True)
            configure_qt_conf(a)
            self.assertIn("Prefix = ../lib/x86_64-linux-gnu/qt5", (a / "usr/bin/qt.conf").read_text())


class Utf32(unittest.TestCase):
    def test_wide_usr_path_relocated_when_bundled(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/share/qutemol/image").mkdir(parents=True)
            data = (b"\x7fELF" + "/usr/share/qutemol/".encode("utf-32-le") + b"\0\0\0\0"
                    + "/usr/share/host/".encode("utf-32-le"))
            out = _binpatch_bytes(data, a)
            self.assertIn("././/share/qutemol/".encode("utf-32-le"), out)
            self.assertIn("/usr/share/host/".encode("utf-32-le"), out)
            self.assertEqual(len(out), len(data))


class ChdirGames(unittest.TestCase):
    def test_share_link_in_data_dir(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/share/games/asylum").mkdir(parents=True)
            made = link_share_in_chdir_dirs(a, b"\0././/share/games/asylum\0", "usr/games/asylum")
            self.assertIn("usr/share/games/asylum/share", made)
            link = a / "usr/share/games/asylum/share"
            self.assertEqual(os.readlink(link), "../..")
            # From inside the data dir the same relative path reaches it again.
            self.assertTrue((a / "usr/share/games/asylum" / "././/share/games/asylum").resolve()
                            == (a / "usr/share/games/asylum").resolve())

    def test_config_file_in_named_dir_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/share/projectM/presets").mkdir(parents=True)
            _touch(a / "usr/share/projectM/config.inp", "Preset Path = /usr/share/projectM/presets # x\n")
            changed = relocate_named_config_files(a, b"\0././/share/projectM\0", "usr/bin/projectM-pulseaudio")
            self.assertEqual(changed, ["usr/share/projectM/config.inp"])
            self.assertIn("Preset Path = ././/share/projectM/presets",
                          (a / "usr/share/projectM/config.inp").read_text())

    def test_binpatch_files_links_for_programs_only(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/share/games/asylum").mkdir(parents=True)
            _touch(a / "usr/games/asylum", b"\x7fELF\0chdir\0/usr/share/games/asylum\0", 0o755)
            _touch(a / "usr/lib/libx.so.1", b"\x7fELF\0chdir\0/usr/share/games/asylum\0", 0o644)
            apply_binpatch_files(a, ["usr/lib/libx.so.1"])
            self.assertFalse((a / "usr/share/games/asylum/share").is_symlink())
            apply_binpatch_files(a, ["usr/games/asylum"])
            self.assertTrue((a / "usr/share/games/asylum/share").is_symlink())


class Drafts(unittest.TestCase):
    def test_sdl_base_path_is_self_exe(self):
        self.assertTrue(_SELF_EXE_RE.search(b"\0SDL_GetBasePath\0"))

    def test_java_launchers(self):
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            _touch(r / "usr/bin/DoseUtility", "#!/bin/sh\ncd x\njava -Xmx1g -jar a.jar \"$@\"\n", 0o755)
            _touch(r / "usr/bin/other", "#!/bin/sh\nexec \"$JAVA\" -jar a.jar\n", 0o755)
            _touch(r / "usr/bin/elf", b"\x7fELFjava ", 0o755)
            self.assertEqual(_java_launchers(r), ["usr/bin/DoseUtility"])

    def test_kodi_bin_home(self):
        from pydeb2ai.drafter import _BIN_HOME_APPS
        env, _why = _BIN_HOME_APPS["kodi"]
        self.assertEqual(env["KODI_BIN_HOME"].format(triplet="x86_64-linux-gnu"),
                         "$HERE/usr/lib/x86_64-linux-gnu/kodi")


if __name__ == "__main__":
    unittest.main()
