"""v1.1.13: lessons from 30 hard Debian forky apps on a trixie host: `#!/bin/sh`
launchers under bundle_libc (GPU-Viewer), `Implements=` (Nextcloud), `gapplication
launch` and gjs `imports.package.init` paths (GNOME Maps), and D-Bus daemons the app
needs from the host (GNOME Contacts)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import fix_desktop_file, gapplication_exec, path_env_defaults, relocate_gjs_package_init
from pydeb2ai.apprun import render_libc_apprun
from pydeb2ai.drafter import dbus_daemon_note, guess_startup_wm_class


def _write_exec(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class HostShellLauncher(unittest.TestCase):
    """A launcher whose interpreter is not bundled is exec'd, not given to ld-linux."""

    def _run(self, launcher: str) -> str:
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "App.AppDir"
            _write_exec(appdir / "lib64/ld-linux-x86-64.so.2", '#!/bin/sh\necho "LOADER $*"\n')
            _write_exec(appdir / "usr/bin/tool", '#!/bin/sh\necho "TOOL $*"\n')
            _write_exec(appdir / "usr/bin/app", launcher)
            (appdir / "app.desktop").write_text("[Desktop Entry]\nExec=app %F\n")
            _write_exec(appdir / "AppRun", render_libc_apprun())
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            res = subprocess.run([str(appdir / "AppRun"), "x"], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout.strip()

    def test_sh_launcher_runs_and_finds_bundled_programs(self):
        # GPU-Viewer: `#!/bin/sh` ... `exec python3 gpu_viewer.py`; sh is not bundled.
        self.assertEqual(self._run('#!/bin/sh\nexec tool "$@"\n'), "TOOL x")

    def test_elf_entrypoint_still_goes_through_loader(self):
        self.assertTrue(self._run("\x7fELF\n").startswith("LOADER "))


class ImplementsKey(unittest.TestCase):
    def _fix(self, line: str) -> str:
        with tempfile.TemporaryDirectory() as td:
            desk = Path(td) / "a.desktop"
            desk.write_text(f"[Desktop Entry]\nName=A\nExec=a\nCategories=Network\n{line}\n")
            fix_desktop_file(desk)
            return desk.read_text()

    def test_no_semicolon_added_and_trailing_one_removed(self):
        self.assertIn("Implements=org.freedesktop.CloudProviders\n",
                      self._fix("Implements=org.freedesktop.CloudProviders"))
        self.assertIn("Implements=org.freedesktop.CloudProviders\n",
                      self._fix("Implements=org.freedesktop.CloudProviders;"))
        self.assertIn("Categories=Network;\n", self._fix("Implements=x.y"))


class GapplicationLaunch(unittest.TestCase):
    def _appdir(self, td: str) -> Path:
        appdir = Path(td) / "M.AppDir"
        prog = appdir / "usr/share/gnome-maps/org.gnome.Maps"
        _write_exec(prog, "#!/usr/bin/gjs\n")
        (appdir / "usr/bin").mkdir(parents=True)
        (appdir / "usr/bin/gnome-maps").symlink_to("../share/gnome-maps/org.gnome.Maps")
        svc = appdir / "usr/share/dbus-1/services/org.gnome.Maps.service"
        svc.parent.mkdir(parents=True)
        svc.write_text("[D-BUS Service]\nName=org.gnome.Maps\n"
                       "Exec=/usr/share/gnome-maps/org.gnome.Maps --gapplication-service\n")
        return appdir

    def test_exec_uses_the_service_program(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            self.assertEqual(gapplication_exec(appdir, "gapplication launch org.gnome.Maps %U"),
                             "gnome-maps %U")
            (appdir / "usr/bin/gnome-maps").unlink()
            self.assertEqual(gapplication_exec(appdir, "gapplication launch org.gnome.Maps"),
                             "usr/share/gnome-maps/org.gnome.Maps")
            self.assertIsNone(gapplication_exec(appdir, "gapplication launch org.other.App"))
            self.assertIsNone(gapplication_exec(appdir, "gnome-maps %U"))

    def test_draft_does_not_guess_gapplication_as_wm_class(self):
        with tempfile.TemporaryDirectory() as td:
            desk = Path(td) / "usr/share/applications/org.gnome.Maps.desktop"
            desk.parent.mkdir(parents=True)
            desk.write_text("[Desktop Entry]\nExec=gapplication launch org.gnome.Maps %U\n")
            self.assertEqual(guess_startup_wm_class(
                Path(td), ["usr/share/applications/org.gnome.Maps.desktop"], "gnome-maps"), "")


class GjsPackageInit(unittest.TestCase):
    def test_prefix_and_libdir_follow_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "M.AppDir"
            prog = appdir / "usr/share/gnome-maps/org.gnome.Maps"
            _write_exec(prog, '#!/usr/bin/gjs\nimports.package.init({ name: "gnome-maps",\n'
                              '  prefix: "/usr",\n  libdir: "/usr/lib/x86_64-linux-gnu" });\n')
            (appdir / "usr/bin").mkdir(parents=True)
            (appdir / "usr/bin/gnome-maps").symlink_to("../share/gnome-maps/org.gnome.Maps")
            other = appdir / "usr/bin/other"
            _write_exec(other, '#!/bin/sh\n# prefix: "/usr"\n')
            changed = relocate_gjs_package_init(appdir)
            text = prog.read_text()
            self.assertEqual(changed, ["usr/share/gnome-maps/org.gnome.Maps"])
            self.assertIn('prefix: (imports.gi.GLib.getenv("APPDIR") || "") + "/usr",', text)
            self.assertIn('libdir: (imports.gi.GLib.getenv("APPDIR") || "") + "/usr/lib/x86_64-linux-gnu"', text)
            self.assertIn('prefix: "/usr"', other.read_text())
            self.assertEqual(relocate_gjs_package_init(appdir), [])


class GweatherLocations(unittest.TestCase):
    def test_bundled_database_is_pointed_at(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            self.assertNotIn("LIBGWEATHER_LOCATIONS_PATH", path_env_defaults(appdir))
            db = appdir / "usr/lib/x86_64-linux-gnu/gweather-locations/Locations.bin"
            db.parent.mkdir(parents=True)
            db.write_bytes(b"x")
            self.assertEqual(path_env_defaults(appdir)["LIBGWEATHER_LOCATIONS_PATH"],
                             "$HERE/usr/lib/x86_64-linux-gnu/gweather-locations/Locations.bin")


class DbusDaemonNote(unittest.TestCase):
    def test_note_names_daemon_packages(self):
        note = dbus_daemon_note({"gnome-contacts", "evolution-data-server", "libc6"})
        self.assertIn("evolution-data-server (contacts and calendars)", note)
        self.assertEqual(dbus_daemon_note({"gnome-calendar", "libc6"}), "")


if __name__ == "__main__":
    unittest.main()
