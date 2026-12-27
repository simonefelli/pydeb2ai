"""v1.1.11: small leftovers from the second hard-app round: the desktop session is the
host's (Extension Manager), host lookup paths survive the binpatch and polkit apps get a
draft warning (Riseup VPN), and AppImage file names use portable characters (MAME)."""
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import _binpatch_bytes, binpatch_shell_script
from pydeb2ai.drafter import inspect_extracted_deb
from pydeb2ai.lists import parse_list_text
from pydeb2ai.packager import safe_file_name

REPO = Path(__file__).resolve().parent.parent


class SessionPackages(unittest.TestCase):
    def test_gnome_shell_left_to_host(self):
        sections = parse_list_text((REPO / "data/excludedeblist").read_text(encoding="utf-8"))
        self.assertIn("gnome-shell", sections.get("session", []))
        self.assertIn("gnome-session-bin", sections.get("session", []))


class HostLookupPaths(unittest.TestCase):
    def test_binary_keeps_local_and_polkit_agents(self):
        data = (b"/usr/local/sbin/bitmask-root\0/usr/lib/mate-polkit/agent\0"
                b"/usr/lib/kde4/libexec/polkit-kde-authentication-agent-1\0"
                b"/usr/lib/policykit-1-gnome/polkit-gnome-authentication-agent-1\0"
                b"/usr/share/app\0/usr/lib\0")
        with tempfile.TemporaryDirectory() as td:
            out = _binpatch_bytes(data, Path(td))
        self.assertEqual(len(out), len(data))
        self.assertEqual(out, data.replace(b"/usr/share/app", b"././/share/app").replace(b"/usr/lib\0", b"././/lib\0"))

    def test_bundled_polkit_dir_is_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/lib/polkit-1").mkdir(parents=True)
            self.assertEqual(_binpatch_bytes(b"/usr/lib/polkit-1/x", appdir), b"././/lib/polkit-1/x")

    def test_shell_script_keeps_usr_local(self):
        script = b"#!/bin/sh\nPATH=/usr/local/bin:$PATH\nexec /usr/share/app/run\n"
        out = binpatch_shell_script(script, "usr/bin/app").decode()
        self.assertIn("PATH=/usr/local/bin:$PATH", out)
        self.assertIn("${_pydeb2ai_usr}/share/app/run", out)


class PolkitDraftWarning(unittest.TestCase):
    def test_policy_files_found(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pol = root / "usr/share/polkit-1/actions"
            pol.mkdir(parents=True)
            (pol / "se.leap.bitmask.policy").write_text("<policyconfig/>", encoding="utf-8")
            self.assertEqual(inspect_extracted_deb(root, "riseup-vpn").polkit_actions,
                             ["se.leap.bitmask.policy"])


class FileNames(unittest.TestCase):
    def test_symbols_and_accents(self):
        self.assertEqual(safe_file_name("MAME™_Arcade_Emulator-0.276.1.glibc2.39-x86_64"),
                         "MAME_Arcade_Emulator-0.276.1.glibc2.39-x86_64")
        self.assertEqual(safe_file_name("Écran Café"), "Ecran_Cafe")
        self.assertEqual(safe_file_name("Foo® Bar"), "Foo_Bar")
        self.assertEqual(safe_file_name("KDE Partition Manager"), "KDE_Partition_Manager")

    def test_nothing_left(self):
        self.assertEqual(safe_file_name("日本-1.0-x86_64"), "App-1.0-x86_64")
        self.assertEqual(safe_file_name("™"), "App")


if __name__ == "__main__":
    unittest.main()
