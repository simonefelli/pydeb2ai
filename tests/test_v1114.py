"""v1.1.14: lessons from 30 random resolute and forky apps on a trixie host: Java
runtimes and java-wrappers (Jaxe, BaseX), Qt5's qt.conf under bundle_libc (Lomiri
Audio Recorder), gjs entry modules without `#!` (GNOME Extensions), wrong-case
booleans in .desktop files (SPIM), sibling programs named by full path (xvier),
OpenMW's /etc config (OpenMW-CS) and DTK's style plugin (Deepin Log Viewer)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import (
    configure_qt_conf,
    fix_desktop_file,
    link_java_runtime,
    relocate_gjs_package_init,
    relocate_java_wrappers,
    relocate_openmw_config,
)
from pydeb2ai.drafter import inspect_extracted_deb

T = "x86_64-linux-gnu"


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


class JavaRuntime(unittest.TestCase):
    def test_java_is_linked_into_usr_bin(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            home = app / "usr/lib/jvm/java-25-openjdk-amd64"
            _write(home / "bin/java", "#!/bin/sh\necho JAVA\n", 0o755)
            _write(home / "bin/java.bin", "\x7fELF", 0o755)
            (app / "usr/lib/jvm/default-java").symlink_to("java-25-openjdk-amd64")
            _write(app / "etc/java-25-openjdk/security/java.security", "x")
            (home / "conf").mkdir()
            (home / "conf/security").symlink_to("/etc/java-25-openjdk/security")
            (home / "lib/security").mkdir(parents=True)
            (home / "lib/security/cacerts").symlink_to("/etc/ssl/certs/java/cacerts")
            made = link_java_runtime(app)
            self.assertEqual(os.readlink(home / "conf/security"), "../../../../../etc/java-25-openjdk/security")
            self.assertTrue((home / "conf/security/java.security").is_file())
            self.assertEqual(os.readlink(home / "lib/security/cacerts"), "/etc/ssl/certs/java/cacerts")
            self.assertEqual(made, ["usr/bin/java"])
            link = app / "usr/bin/java"
            self.assertEqual(os.readlink(link), "../lib/jvm/default-java/bin/java")
            self.assertEqual(subprocess.run([str(link)], capture_output=True, text=True).stdout, "JAVA\n")
            self.assertEqual(link_java_runtime(app), [])

    def test_no_runtime_no_links(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(link_java_runtime(Path(td)), [])

    def test_java_wrappers_paths_follow_the_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            # Debian's files are links into usr/share/java-wrappers.
            share = app / "usr/share/java-wrappers"
            _write(share / "java-wrappers.sh", ". /usr/lib/java-wrappers/jvm-list.sh\n"
                   'echo "$__jvm_default"\n')
            _write(share / "jvm-list.sh", '__jvm_default="/usr/lib/jvm/default-java"\n')
            jw = app / "usr/lib/java-wrappers"
            jw.mkdir(parents=True)
            for name in ("java-wrappers.sh", "jvm-list.sh"):
                (jw / name).symlink_to(f"../../share/java-wrappers/{name}")
            (app / "usr/lib/jvm/default-java").mkdir(parents=True)
            _write(app / "usr/bin/launcher", "#!/bin/sh\n. ${_pydeb2ai_usr}/lib/java-wrappers/java-wrappers.sh\n", 0o755)
            changed = relocate_java_wrappers(app)
            self.assertEqual(sorted(changed), ["usr/share/java-wrappers/java-wrappers.sh",
                                               "usr/share/java-wrappers/jvm-list.sh"])
            text = (jw / "java-wrappers.sh").read_text()
            self.assertNotIn("#!", text)
            self.assertIn(". ${_pydeb2ai_usr}/lib/java-wrappers/jvm-list.sh", text)
            # Sourced from a launcher in usr/bin, outside AppRun: paths are the AppDir's.
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            launcher = app / "usr/bin/launcher"
            launcher.write_text("#!/bin/sh\n_pydeb2ai_usr=x\n. \"$(dirname \"$0\")/../lib/java-wrappers/java-wrappers.sh\"\n")
            out = subprocess.run(["sh", str(launcher)], capture_output=True, text=True, env=env).stdout.strip()
            self.assertEqual(Path(out).resolve(), (app / "usr/lib/jvm/default-java").resolve())


class Qt5ConfNextToLoader(unittest.TestCase):
    def test_qt_conf_written_beside_the_loader(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            (app / f"usr/lib/{T}/qt5/qml/QtSystemInfo").mkdir(parents=True)
            _write(app / f"usr/lib/{T}/ld-linux-x86-64.so.2", "\x7fELF", 0o755)
            (app / "lib64").mkdir(parents=True)
            (app / "lib64/ld-linux-x86-64.so.2").symlink_to(f"../usr/lib/{T}/ld-linux-x86-64.so.2")
            configure_qt_conf(app)
            self.assertEqual((app / "usr/bin/qt.conf").read_text(), f"[Paths]\nPrefix = ../lib/{T}/qt5\n")
            self.assertEqual((app / f"usr/lib/{T}/qt.conf").read_text(), "[Paths]\nPrefix = qt5\n")


class GjsEntryWithoutShebang(unittest.TestCase):
    def test_module_in_usr_share_app_is_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            entry = app / "usr/share/gnome-extensions-app/org.gnome.Extensions"
            _write(entry, "import {programArgs} from 'system';\n"
                   "imports.package.init({\n    name: 'x',\n    prefix: '/usr',\n});\n")
            other = app / "usr/share/doc/notes"
            _write(other, "imports.package.init({ prefix: '/usr' });\n")
            self.assertEqual(relocate_gjs_package_init(app),
                             ["usr/share/gnome-extensions-app/org.gnome.Extensions"])
            self.assertIn('prefix: (imports.gi.GLib.getenv("APPDIR") || "") + "/usr"', entry.read_text())


class DesktopBooleans(unittest.TestCase):
    def test_wrong_case_boolean_is_lowered(self):
        with tempfile.TemporaryDirectory() as td:
            desk = Path(td) / "a.desktop"
            desk.write_text("[Desktop Entry]\nName=A\nExec=a\nStartupNotify=True\nTerminal=FALSE\nNoDisplay=false\n")
            fix_desktop_file(desk)
            text = desk.read_text()
            self.assertIn("StartupNotify=true\n", text)
            self.assertIn("Terminal=false\n", text)
            self.assertIn("NoDisplay=false\n", text)


class SiblingProgramPath(unittest.TestCase):
    def test_binary_naming_its_own_helper_is_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "usr/games/xvier_prog", "x")
            (root / "usr/games/xvier").write_bytes(b"\x7fELF...\x00/usr/games/xvier_prog\x00/usr/bin/xdg-open\x00")
            (root / "usr/games/other").write_bytes(b"\x7fELF...\x00/usr/games/other\x00")
            insp = inspect_extracted_deb(root, "xvier")
            self.assertEqual(insp.hardcoded_usr_paths, ["usr/games/xvier"])
            self.assertEqual(insp.usr_strings["usr/games/xvier"], ["/usr/games/xvier_prog"])


class OpenmwConfig(unittest.TestCase):
    def test_config_copied_next_to_the_program(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "A.AppDir"
            _write(app / "etc/openmw/openmw.cfg",
                   "data-local=\"?userdata?data\"\nresources=/usr/share/games/openmw/resources\n")
            _write(app / "etc/openmw/defaults-cs.bin", "")
            _write(app / f"usr/lib/{T}/ld-linux-x86-64.so.2", "\x7fELF", 0o755)
            (app / "lib64").mkdir(parents=True)
            (app / "lib64/ld-linux-x86-64.so.2").symlink_to(f"../usr/lib/{T}/ld-linux-x86-64.so.2")
            written = relocate_openmw_config(app)
            self.assertIn("usr/bin/openmw.cfg", written)
            self.assertIn(f"usr/lib/{T}/defaults-cs.bin", written)
            self.assertIn("resources=?local?../share/games/openmw/resources\n",
                          (app / "usr/bin/openmw.cfg").read_text())
            self.assertIn("resources=?local?../../share/games/openmw/resources\n",
                          (app / f"usr/lib/{T}/openmw.cfg").read_text())
            self.assertIn('data-local="?userdata?data"', (app / "usr/bin/openmw.cfg").read_text())

    def test_nothing_without_openmw(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(relocate_openmw_config(Path(td)), [])


if __name__ == "__main__":
    unittest.main()
