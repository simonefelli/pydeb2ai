"""v1.1.19: lessons from the real first try of v1.1.18 on a fifth set of 90 new apps."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_v118 import _draft, _pkg  # noqa: E402

from pydeb2ai.appdir import (  # noqa: E402
    _desktop_rank,
    _drop_undefined_actions,
    _relocate_own_etc,
    apply_binpatch_files,
    link_bundled_java,
    link_usr_etc,
)
from pydeb2ai.apprun import bundled_dbus_services, sh_start_dbus_services  # noqa: E402
from pydeb2ai.drafter import inspect_extracted_deb  # noqa: E402
from pydeb2ai.recipe import load_recipe_text  # noqa: E402


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


class VersionedDesktopName(unittest.TestCase):
    """KMail: `org.kde.kmail2.desktop` must beat `org.kde.ktnef.desktop`."""

    def test_versioned_name_ranks_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            apps = Path(tmp) / "usr/share/applications"
            for n in ("org.kde.ktnef", "org.kde.kmail2"):
                _touch(apps / f"{n}.desktop", f"[Desktop Entry]\nType=Application\nName={n}\nExec={n}\n")
            files = sorted(apps.glob("*.desktop"), key=lambda p: _desktop_rank(p, "kmail"))
            self.assertEqual(files[0].name, "org.kde.kmail2.desktop")

    def test_other_digits_do_not_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            apps = Path(tmp) / "usr/share/applications"
            _touch(apps / "kmailx.desktop", "[Desktop Entry]\nType=Application\nName=x\nExec=x\n")
            _touch(apps / "kmail.desktop", "[Desktop Entry]\nType=Application\nName=k\nExec=k\n")
            files = sorted(apps.glob("*.desktop"), key=lambda p: _desktop_rank(p, "kmail"))
            self.assertEqual(files[0].name, "kmail.desktop")


class UndefinedActions(unittest.TestCase):
    """Kylin Burner: `Actions=` names a group the file lacks."""

    def test_drops_missing_and_keeps_defined(self):
        lines = ["[Desktop Entry]", "Name=B", "Actions=Video;Data;",
                 "", "[Desktop Action Data]", "Name=D", "Exec=b --data"]
        out = _drop_undefined_actions(lines, "b.desktop")
        self.assertIn("Actions=Data;", out)
        self.assertIn("[Desktop Action Data]", out)

    def test_removes_key_when_none_left(self):
        out = _drop_undefined_actions(["[Desktop Entry]", "Name=B", "Actions=Video;"], "b.desktop")
        self.assertFalse(any(ln.startswith("Actions=") for ln in out))

    def test_untouched_when_all_defined(self):
        lines = ["[Desktop Entry]", "Actions=A;", "[Desktop Action A]", "Exec=a"]
        self.assertEqual(_drop_undefined_actions(lines, "a.desktop"), lines)


class OwnEtc(unittest.TestCase):
    """Amphetamine reads /etc/amphetamine/amph.conf, which only the AppImage ships."""

    def test_relocates_only_bundled_dirs_missing_on_host(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as host:
            appdir = Path(tmp)
            (appdir / "etc/amphetamine").mkdir(parents=True)
            (appdir / "etc/fonts").mkdir(parents=True)
            (Path(host) / "etc/fonts").mkdir(parents=True)
            data = b"\x7fELF\0/etc/amphetaminerb\0/etc/fonts/x\0/etc/other/y\0/etc/amphetamine/a\0"
            out = _relocate_own_etc(data, appdir, Path(host))
            self.assertEqual(len(out), len(data))
            self.assertIn(b"etc//amphetaminerb\0", out)
            self.assertIn(b"etc//amphetamine/a\0", out)
            self.assertIn(b"/etc/fonts/x", out)
            self.assertIn(b"/etc/other/y", out)

    def test_not_elf_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "etc/a").mkdir(parents=True)
            self.assertEqual(_relocate_own_etc(b"#!/bin/sh\n/etc/a/x\n", Path(tmp), Path(tmp) / "h"),
                             b"#!/bin/sh\n/etc/a/x\n")

    def test_usr_etc_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            (appdir / "etc/amphetamine").mkdir(parents=True)
            (appdir / "usr").mkdir()
            self.assertTrue(link_usr_etc(appdir))
            self.assertEqual(os.readlink(appdir / "usr/etc"), "../etc")
            self.assertTrue((appdir / "usr/etc/amphetamine").is_dir())
            self.assertFalse(link_usr_etc(appdir))


class ShellLaunchers(unittest.TestCase):
    """DavMail: davmail runs /usr/bin/davmail-server, which runs /usr/bin/java."""

    def test_draft_counts_sibling_program_in_shell_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch(root / "usr/bin/davmail", "#!/bin/sh\nexec /usr/bin/davmail-server \"$@\"\n", 0o755)
            insp = inspect_extracted_deb(root, "davmail")
            self.assertIn("usr/bin/davmail", insp.hardcoded_usr_paths)

    def test_python_launcher_keeps_old_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch(root / "usr/bin/app", "#!/usr/bin/python3\nimport os\nos.execv('/usr/bin/other', [])\n",
                   0o755)
            insp = inspect_extracted_deb(root, "app")
            self.assertNotIn("usr/bin/app", insp.hardcoded_usr_paths)

    def test_binpatch_follows_bundled_shell_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            _touch(appdir / "usr/bin/davmail", "#!/bin/sh\nexec /usr/bin/davmail-server \"$@\"\n", 0o755)
            _touch(appdir / "usr/bin/davmail-server",
                   "#!/bin/sh\nexec /usr/bin/java -jar /usr/share/davmail/davmail.jar\n", 0o755)
            _touch(appdir / "usr/share/davmail/davmail.jar", b"PK")
            apply_binpatch_files(appdir, ["usr/bin/davmail"])
            server = (appdir / "usr/bin/davmail-server").read_text()
            self.assertNotIn("/usr/share/davmail", server)
            for name in ("davmail", "davmail-server"):
                subprocess.run(["sh", "-n", str(appdir / "usr/bin" / name)], check=True)

    def test_bundled_java_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            _touch(appdir / "usr/lib/jvm/java-21-openjdk-amd64/bin/java", b"\x7fELF", 0o755)
            self.assertEqual(link_bundled_java(appdir), "../lib/jvm/java-21-openjdk-amd64/bin/java")
            self.assertTrue((appdir / "usr/bin/java").is_file())
            self.assertIsNone(link_bundled_java(appdir))

    def test_no_java_no_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(link_bundled_java(Path(tmp)))
            self.assertFalse((Path(tmp) / "usr/bin/java").exists())


class LibraryPlugins(unittest.TestCase):
    """Kontact: libgrantleetheme recommends its own plugins package."""

    TEXT = (_pkg("kontact", depends="libtheme6") + _pkg("libtheme6", source="theme")
            .replace("\n\n", "\nRecommends: libtheme-plugins, other-plugins\n\n")
            + _pkg("libtheme-plugins", source="theme") + _pkg("other-plugins", source="other"))

    def test_same_source_plugins_added(self):
        res, recipe = _draft(self.TEXT, "kontact")
        self.assertIn("    - libtheme-plugins\n", res.yaml_text)
        self.assertNotIn("    - other-plugins\n", res.yaml_text)


class DbusServices(unittest.TestCase):
    """GNOME Notes needs evolution-data-server's bundled session services."""

    def _appdir(self, tmp):
        appdir = Path(tmp)
        svc = appdir / "usr/share/dbus-1/services"
        _touch(svc / "org.gnome.evolution.dataserver.Sources5.service",
               "[D-BUS Service]\nName=org.gnome.evolution.dataserver.Sources5\n"
               "Exec=/usr/libexec/evolution-source-registry\n")
        _touch(svc / "org.gnome.Terminal.service",
               "[D-BUS Service]\nName=org.gnome.Terminal\nExec=/usr/libexec/gnome-terminal-server\n")
        _touch(svc / "org.freedesktop.portal.Desktop.service",
               "[D-BUS Service]\nName=org.freedesktop.portal.Desktop\nExec=/usr/libexec/xdg-desktop-portal\n")
        _touch(svc / "ca.desrt.dconf.service", "[D-BUS Service]\nName=ca.desrt.dconf\nExec=/usr/libexec/dconf-service\n")
        _touch(appdir / "usr/libexec/dconf-service", b"\x7fELF", 0o755)
        _touch(svc / "org.gnome.Missing.service",
               "[D-BUS Service]\nName=org.gnome.Missing\nExec=/usr/libexec/missing\n")
        _touch(svc / "org.gnome.App.service", "[D-BUS Service]\nName=org.gnome.App\nExec=/usr/bin/app --gapp\n")
        for p in ("usr/libexec/evolution-source-registry", "usr/libexec/gnome-terminal-server",
                  "usr/libexec/xdg-desktop-portal", "usr/bin/app"):
            _touch(appdir / p, b"\x7fELF", 0o755)
        _touch(appdir / "org.gnome.Terminal.desktop", "[Desktop Entry]\nExec=gnome-terminal\n")
        _touch(appdir / "usr/share/applications/org.gnome.App.desktop", "[Desktop Entry]\nExec=app %U\n")
        return appdir

    def test_services_listed_and_filtered(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = dict(bundled_dbus_services(self._appdir(tmp)))
            self.assertEqual(out.get("org.gnome.evolution.dataserver.Sources5"),
                             "usr/libexec/evolution-source-registry")
            self.assertEqual(out.get("+org.gnome.Terminal"), "usr/libexec/gnome-terminal-server")
            self.assertNotIn("org.freedesktop.portal.Desktop", out)
            self.assertNotIn("org.gnome.Missing", out)
            self.assertNotIn("ca.desrt.dconf", out)
            self.assertNotIn("org.gnome.App", out)
            self.assertNotIn("+org.gnome.App", out)

    def test_snippet_is_valid_sh(self):
        snippet = sh_start_dbus_services([("org.a.B", "usr/libexec/b --x"),
                                          ("+org.gnome.Terminal", "usr/libexec/gnome-terminal-server")])
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as fh:
            fh.write(snippet)
        try:
            subprocess.run(["sh", "-n", fh.name], check=True)
        finally:
            os.unlink(fh.name)
        self.assertIn("ListActivatableNames", snippet)
        self.assertEqual(sh_start_dbus_services([]), "")


class DataBesideExe(unittest.TestCase):
    """Endless Sky looks for credits.txt from its own executable's folder up."""

    def test_draft_links_data_into_usr(self):
        res, recipe = _draft(_pkg("endless-sky"), "endless-sky")
        self.assertEqual(len(recipe.script), 1)
        with tempfile.TemporaryDirectory() as tmp:
            _touch(Path(tmp) / "usr/share/games/endless-sky/credits.txt", b"x")
            (Path(tmp) / "usr/share/games/endless-sky/data").mkdir()
            subprocess.run(["bash", "-ec", recipe.script[0]], cwd=tmp, check=True)
            self.assertTrue((Path(tmp) / "usr/credits.txt").is_file())
            self.assertTrue((Path(tmp) / "usr/data").is_dir())


class ChdirUsrSet(unittest.TestCase):
    def test_flag_records_explicit_key(self):
        base = ("app: a\ningredients:\n  dist: trixie\n  sources:\n"
                "    - deb https://deb.debian.org/debian trixie main\n  packages:\n    - a\n")
        self.assertFalse(load_recipe_text(base).chdir_usr_set)
        self.assertTrue(load_recipe_text("chdir_usr: false\n" + base).chdir_usr_set)


if __name__ == "__main__":
    unittest.main()
