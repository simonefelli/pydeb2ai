"""v1.1.9: lessons from 30 fresh random trixie apps drafted with a plain --draft:
shell launcher scripts relocated through their own AppImage (Fritzing), GNUstep apps
pointed at their bundled config (TextEdit.app), and draft warnings for config in /etc
(Srain) and state in /var/games (Slash'EM)."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apprun import HOST_ENV_BASE_VARS, render_libc_apprun, render_native_apprun
from pydeb2ai.appdir import (STABLE_USR_MARKER, apply_binpatch_files, binpatch_shell_script,
                             is_shell_script)
from pydeb2ai.drafter import _host_state_hits, inspect_extracted_deb

FRITZING = b"""#! /bin/sh

SHARED_PARTS_DIR=/usr/share/fritzing/parts
FRITZING_REAL=/usr/bin/fritzing.real
# Copied from /usr/share/fritzing, don't edit
for d in help sketches; do
    ln -s /usr/share/fritzing/$d "${HOME}/app"
done
sed -e 's|/usr/share/x|y|' file
cat <<EOF
docs in /usr/share/doc
EOF
cat <<'EOF'
literal /usr/share/doc
EOF
echo "$(/usr/bin/zenity --info)" ${DESTDIR}/usr/lib /usrlocal
exec /usr/bin/env FOO=1 "${FRITZING_REAL}" "$@"
"""


class ShellScriptRelocation(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.appdir = Path(self._td.name) / "Fritzing.AppDir"
        (self.appdir / "usr/bin").mkdir(parents=True)
        (self.appdir / "usr/bin/fritzing.real").write_bytes(b"\x7fELF")

    def _patched(self):
        return binpatch_shell_script(FRITZING, "usr/bin/fritzing", self.appdir).decode()

    def test_detects_shell_scripts_only(self):
        self.assertTrue(is_shell_script(b"#! /bin/sh\n"))
        self.assertTrue(is_shell_script(b"#!/usr/bin/env bash\n"))
        self.assertTrue(is_shell_script(b"#!/bin/dash -e\n"))
        self.assertFalse(is_shell_script(b"#!/usr/bin/python3\n"))
        self.assertFalse(is_shell_script(b"#!/bin/shell-thing\n"))
        self.assertFalse(is_shell_script(b"\x7fELF"))

    def test_paths_use_the_appimage_usr(self):
        out = self._patched()
        lines = out.splitlines()
        self.assertEqual(lines[0], "#! /bin/sh")
        self.assertTrue(lines[1].startswith(
            '_pydeb2ai_usr="${PYDEB2AI_USR:-$(dirname "$(readlink -f "$0")")/../../usr}"'))
        self.assertIn("SHARED_PARTS_DIR=${_pydeb2ai_usr}/share/fritzing/parts", out)
        self.assertIn("FRITZING_REAL=${_pydeb2ai_usr}/bin/fritzing.real", out)
        self.assertIn('ln -s ${_pydeb2ai_usr}/share/fritzing/$d "${HOME}/app"', out)
        self.assertIn("docs in ${_pydeb2ai_usr}/share/doc", out)

    def test_quoted_commented_and_host_paths(self):
        out = self._patched()
        # The comment is untouched, and its apostrophe does not start a quote.
        self.assertIn("# Copied from /usr/share/fritzing, don't edit", out)
        # Single quotes and a quoted heredoc keep the same-length patch.
        self.assertIn("sed -e 's|././/share/x|y|' file", out)
        self.assertIn("literal ././/share/doc", out)
        # An unbundled host command and env stay; ${DESTDIR}/usr is no path start.
        self.assertIn("$(/usr/bin/zenity --info)", out)
        self.assertIn("exec /usr/bin/env FOO=1", out)
        self.assertIn("${DESTDIR}././/lib", out)
        self.assertIn("/usrlocal", out)

    def test_patched_script_runs_from_its_dir_or_the_stable_link(self):
        script = self.appdir / "usr/bin/show"
        script.write_bytes(b"#!/bin/sh\necho /usr/share/data\n")
        os.chmod(script, 0o755)
        apply_binpatch_files(self.appdir, ["usr/bin/show"])
        marker = self.appdir / STABLE_USR_MARKER
        self.assertEqual(marker.read_text().strip(), "Fritzing")
        subprocess.run(["sh", "-n", str(script)], check=True)
        env = dict(os.environ)
        env.pop("PYDEB2AI_USR", None)
        out = subprocess.run([str(script)], capture_output=True, text=True, env=env, check=True).stdout
        self.assertEqual(os.path.normpath(out.strip()), str(self.appdir.resolve() / "usr/share/data"))
        env["PYDEB2AI_USR"] = "/stable/usr"
        out = subprocess.run([str(script)], capture_output=True, text=True, env=env, check=True).stdout
        self.assertEqual(out.strip(), "/stable/usr/share/data")

    def test_no_change_without_relocatable_paths(self):
        data = b"#!/bin/sh\nexec /usr/bin/env python3 \"$@\"\n"
        self.assertEqual(binpatch_shell_script(data, "usr/bin/x", self.appdir), data)


class AppRunBlocks(unittest.TestCase):
    def test_both_appruns_have_stable_usr_and_gnustep(self):
        for script in (render_native_apprun(), render_libc_apprun({})):
            self.assertIn("usr/lib/pydeb2ai/stable-usr", script)
            self.assertIn('ln -sfn "$HERE/usr"', script)
            self.assertIn("GNUSTEP_CONFIG_FILE", script)
        self.assertIn("GNUSTEP_CONFIG_FILE", HOST_ENV_BASE_VARS)

    def _run_setup_part(self, appdir, home):
        """Run the native AppRun up to where it picks the program, then print the variables."""
        script = render_native_apprun()
        cut = script.rfind("\n", 0, script.index("BIN_NAME")) + 1
        head = script[:cut].replace('HERE="$(dirname "$(readlink -f "$0")")"', f"HERE='{appdir}'")
        probe = Path(home) / "probe.sh"
        probe.write_text(head + 'echo "USR=${PYDEB2AI_USR:-}"\necho "GS=${GNUSTEP_CONFIG_FILE:-}"\n')
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "XDG_RUNTIME_DIR": home}
        out = subprocess.run(["sh", str(probe)], capture_output=True, text=True, env=env, check=True).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    @unittest.skipUnless(shutil.which("mktemp") and shutil.which("cksum"), "needs mktemp and cksum")
    def test_gnustep_conf_points_into_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "a|b&c.AppDir"
            (appdir / "etc/GNUstep").mkdir(parents=True)
            (appdir / "etc/GNUstep/GNUstep.conf").write_text(
                "GNUSTEP_SYSTEM_LIBRARY=/usr/lib/'${GS_MULTIARCH}'/GNUstep\n"
                "GNUSTEP_LOCAL_LIBRARY=/usr/local/lib/GNUstep\n")
            res = self._run_setup_part(appdir, td)
            conf = Path(res["GS"])
            text = conf.read_text()
            self.assertIn(f"GNUSTEP_SYSTEM_LIBRARY={appdir}/usr/lib/'${{GS_MULTIARCH}}'/GNUstep", text)
            self.assertIn("GNUSTEP_LOCAL_LIBRARY=/usr/local/lib/GNUstep", text)
            # GNUstep ignores a config file that others may write.
            self.assertEqual(conf.stat().st_mode & 0o022, 0)
            self.assertEqual(res["USR"], "")

    def test_stable_usr_link(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "X.AppDir"
            (appdir / "usr/lib/pydeb2ai").mkdir(parents=True)
            (appdir / STABLE_USR_MARKER).write_text("Fritzing\n")
            res = self._run_setup_part(appdir, td)
            link = Path(res["USR"])
            self.assertEqual(link, Path(td) / ".cache/pydeb2ai/stable/Fritzing/usr")
            self.assertEqual(os.readlink(link), f"{appdir}/usr")
            self.assertEqual(res["GS"], "")


class HostStateWarnings(unittest.TestCase):
    def test_etc_and_var_games_hits(self):
        data = b"\x7fELF\0/etc\0srain\0builtin.cfg\0/var/games/slashem\0"
        self.assertEqual(_host_state_hits(data, ["/etc/srain/builtin.cfg", "/etc/srain/other.cfg"]),
                         ["/var/games/slashem", "/etc/srain/builtin.cfg"])
        self.assertEqual(_host_state_hits(b"\x7fELF\0/etc/app/app.conf\0", ["/etc/app/app.conf"]),
                         ["/etc/app/app.conf"])
        self.assertEqual(_host_state_hits(b"\x7fELF\0builtin.cfg\0", ["/etc/srain/builtin.cfg"]), [])
        # A prefix the program extends is not listed next to the full name.
        self.assertEqual(_host_state_hits(b"/var/games/slash\0/var/games/slashem\0", []),
                         ["/var/games/slashem"])

    def test_inspection_collects_them(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/bin").mkdir(parents=True)
            (root / "etc/srain").mkdir(parents=True)
            (root / "etc/X11/app").mkdir(parents=True)
            (root / "etc/srain/builtin.cfg").write_text("x")
            (root / "etc/X11/app/conf").write_text("x")
            (root / "usr/bin/srain").write_bytes(b"\x7fELF\0/etc\0builtin.cfg\0conf\0/var/games/srain\0")
            ins = inspect_extracted_deb(root, "srain")
            self.assertEqual(ins.host_state_paths, {"/etc/srain/builtin.cfg": "usr/bin/srain",
                                                    "/var/games/srain": "usr/bin/srain"})


if __name__ == "__main__":
    unittest.main()
