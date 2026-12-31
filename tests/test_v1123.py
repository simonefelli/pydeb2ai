"""v1.1.23: fixes from the 270-app first try of v1.1.22."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pydeb2ai.appdir import (  # noqa: E402
    binpatch_tcl_in_sh,
    elf_named_doc_dirs,
    fix_desktop_file,
    link_top_share_for_lib_programs,
    prune_doc_dirs,
    relocate_bundled_shell_scripts,
    relocate_ogre_plugin_folders,
    relocate_python_usr_literals,
)
from pydeb2ai.drafter import _utf32_usr_paths  # noqa: E402


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


class DesktopRepairs(unittest.TestCase):
    def _fix(self, text, name="app.desktop"):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / name
            p.write_text(text)
            fix_desktop_file(p)
            return p.read_text()

    def test_action_group_drops_unknown_keys(self):
        out = self._fix("[Desktop Entry]\nType=Application\nName=A\nExec=a\nActions=x;\n\n"
                        "[Desktop Action x]\nName=X\nExec=a -x\nTerminal=false\n")
        self.assertNotIn("Terminal=false", out)
        self.assertIn("Exec=a -x", out)

    def test_single_quoted_exec(self):
        out = self._fix("[Desktop Entry]\nType=Application\nName=C\nExec='/usr/bin/cycle'\n")
        self.assertIn("Exec=/usr/bin/cycle\n", out)

    def test_localized_without_base(self):
        out = self._fix("[Desktop Entry]\nType=Application\nName=G\nExec=g\nGenericName[en_US]=RTS\n")
        self.assertIn("GenericName=RTS\n", out)

    def test_missing_type(self):
        out = self._fix("[Desktop Entry]\nName=T\nExec=t\n")
        self.assertIn("Type=Application\n", out)

    def test_pkexec_env_exec(self):
        out = self._fix("[Desktop Entry]\nType=Application\nName=K\n"
                        "Exec=pkexec env DISPLAY=$DISPLAY XAUTHORITY=$XAUTHORITY ksystemlog\n")
        self.assertIn("Exec=ksystemlog\n", out)


class ShellLaunchers(unittest.TestCase):
    def test_games_launcher_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/games/darkplaces", b"\x7fELF", 0o755)
            _touch(app / "usr/share/games/nexuiz/data/x", "x")
            _touch(app / "usr/games/nexuiz",
                   '#!/bin/sh\nENGINE="/usr/games/${DP}"\nexec $ENGINE -basedir /usr/share/games/nexuiz "$@"\n',
                   0o755)
            changed = relocate_bundled_shell_scripts(app, host_root=app / "nohost")
            self.assertEqual(changed, ["usr/games/nexuiz"])
            text = (app / "usr/games/nexuiz").read_text()
            self.assertIn('"${_pydeb2ai_usr}/games/${DP}"', text)
            self.assertIn("${_pydeb2ai_usr}/share/games/nexuiz", text)

    def test_host_only_path_keeps_script(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            host = app / "host"
            _touch(host / "usr/share/zoneinfo/UTC", "x")
            _touch(app / "usr/share/foo/data", "x")
            _touch(app / "usr/bin/foo", "#!/bin/sh\ncat /usr/share/foo/data /usr/share/zoneinfo/UTC\n", 0o755)
            self.assertEqual(relocate_bundled_shell_scripts(app, host_root=host), [])

    def test_shared_dir_keeps_script(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/share/foo/data", "x")
            _touch(app / "usr/bin/foo",
                   "#!/bin/sh\nXDG_DATA_DIRS=/usr/share\ncat /usr/share/foo/data\n", 0o755)
            self.assertEqual(relocate_bundled_shell_scripts(app, host_root=app / "nohost"), [])

    def test_java_alternatives(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/lib/jvm/java-25/bin/java", b"\x7fELF", 0o755)
            _touch(app / "usr/share/j/j.jar", "x")
            _touch(app / "usr/bin/j", "#!/bin/sh\nA=`ls -l /etc/alternatives/java|grep jdk`\n"
                   "exec java -jar /usr/share/j/j.jar\n", 0o755)
            self.assertEqual(relocate_bundled_shell_scripts(app, host_root=app / "nohost"), ["usr/bin/j"])
            text = (app / "usr/bin/j").read_text()
            self.assertIn("ls -l ${_pydeb2ai_usr}/lib/jvm/java-25/bin/java", text)
            self.assertNotIn("/etc/alternatives", text)

    def test_tcl_hybrid_sh_lines(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/lib/wordnet/wishwn", b"\x7fELF", 0o755)
            data = (b'#!/bin/sh\n# by sh, not tcl \\\n/usr/lib/wordnet/wishwn "$0" "$@" &\n'
                    b"# by sh, not tcl \\\nexec true\nset x 1\n")
            out = binpatch_tcl_in_sh(data, "usr/share/wordnet/bin/wnb", app)
            self.assertIsNotNone(out)
            self.assertIn(b'"${PYDEB2AI_USR:-$(dirname "$(readlink -f "$0")")/../../../../usr}"/lib/wordnet/wishwn',
                          out)
            self.assertTrue(out.endswith(b"exec true\nset x 1\n"))


class Docs(unittest.TestCase):
    def test_elf_named_doc_dir_kept(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/bin/massxpert3", b"\x7fELF\x00/share/doc/massxpert3\x00", 0o755)
            _touch(app / "usr/share/doc/massxpert3/README", "x")
            _touch(app / "usr/share/doc/other/README", "x")
            _touch(app / "usr/bin/bwrap", b"\x7fELF\x00share/doc/other\x00", 0o755)
            self.assertEqual(elf_named_doc_dirs(app), ["massxpert3"])
            prune_doc_dirs(app)
            self.assertTrue((app / "usr/share/doc/massxpert3/README").exists())
            self.assertFalse((app / "usr/share/doc/other").exists())


class Misc(unittest.TestCase):
    def test_utf32_paths(self):
        data = b"\x00" + "/usr/share/einstein/res".encode("utf-32-le") + b"\x00\x00\x00\x00"
        self.assertEqual(_utf32_usr_paths(data), {"/usr/share/einstein/res"})

    def test_top_share_link(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/lib/notepadqq/notepadqq-bin", b"\x7fELF", 0o755)
            _touch(app / "usr/share/notepadqq/x", "x")
            _touch(app / "usr/lib/udev/helper", b"\x7fELF", 0o755)
            _touch(app / "usr/bin/other", "#!/bin/sh\nexec /usr/lib/udev/x\n", 0o755)
            self.assertFalse(link_top_share_for_lib_programs(app))
            _touch(app / "usr/lib/notepadqq/notepadqq.sh", "#!/bin/sh\nexec notepadqq-bin\n", 0o755)
            (app / "usr/bin/notepadqq").symlink_to("../lib/notepadqq/notepadqq.sh")
            self.assertTrue(link_top_share_for_lib_programs(app))
            self.assertEqual(os.readlink(app / "share"), "usr/share")

    def test_ogre_plugin_folder(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            (app / "usr/lib/x86_64-linux-gnu/OGRE-14.6").mkdir(parents=True)
            _touch(app / "usr/share/games/f/plugins.cfg",
                   "PluginFolder=/usr/lib/x86_64-linux-gnu/OGRE-14.6/\nPlugin=RenderSystem_GL\n")
            self.assertEqual(relocate_ogre_plugin_folders(app), ["usr/share/games/f/plugins.cfg"])
            self.assertIn("PluginFolder=../../../lib/x86_64-linux-gnu/OGRE-14.6/",
                          (app / "usr/share/games/f/plugins.cfg").read_text())

    def test_own_locale_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/share/locale/de/LC_MESSAGES/loook.mo", "x")
            _touch(app / "usr/bin/loook", '#!/usr/bin/python3\n_localepath = "/usr/share/locale/"\n', 0o755)
            relocate_python_usr_literals(app)
            self.assertNotIn('"/usr/share/locale/"', (app / "usr/bin/loook").read_text())


if __name__ == "__main__":
    unittest.main()
