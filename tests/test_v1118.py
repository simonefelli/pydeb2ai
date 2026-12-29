"""v1.1.18: lessons from the real first try of v1.1.17 on a fourth set of 90 new apps."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_v1115 import _write  # noqa: E402

from pydeb2ai.appdir import (  # noqa: E402
    _link_exec_program,
    binpatch_tcl_in_sh,
    link_games_share,
    relocate_python_usr_literals,
)
from pydeb2ai.drafter import inspect_extracted_deb, python_literal_script_lines  # noqa: E402


class RawStringSedLines(unittest.TestCase):
    """eric: the draft's sed turned `r"/usr/..."` into `r__import__(...)`."""

    def test_raw_and_plain_literals_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod = Path(tmp) / "usr/lib/python3/dist-packages/m.py"
            _write(mod, 'A = "/usr/share/x"\nB = r"/usr/share/x"\nC = R\'/usr/share/x\'\n')
            for cmd in python_literal_script_lines("usr/lib/python3/dist-packages/m.py", ["/usr/share/x"]):
                subprocess.run(["sh", "-c", cmd], cwd=tmp, check=True)
            text = mod.read_text()
            self.assertNotIn("/usr/share/x", text)
            self.assertNotIn("r__import__", text)
            self.assertNotIn("R__import__", text)
            compile(text, str(mod), "exec")


class BareUsrShare(unittest.TestCase):
    """Hamster: `DATA_DIR = "/usr/share"` next to `PACKAGE = "hamster"`."""

    def test_relocated_only_with_own_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            (a / "usr/share/hamster").mkdir(parents=True)
            own = a / "usr/lib/python3/dist-packages/hamster/defs.py"
            other = a / "usr/lib/python3/dist-packages/other.py"
            _write(own, 'DATA_DIR = "/usr/share"\nPACKAGE = "hamster"\n')
            _write(other, 'X = "/usr/share"\nY = "foo"\n')
            relocate_python_usr_literals(a)
            self.assertNotIn('"/usr/share"', own.read_text())
            self.assertIn('"/usr/share"', other.read_text())
            ns = {"__file__": str(own)}
            exec(own.read_text(), ns)
            self.assertEqual(os.path.normpath(ns["DATA_DIR"]), str((a / "usr/share").resolve()))


class SplitUsrJoin(unittest.TestCase):
    """Bookletimposer: `os.path.join("/", "usr", "share", "bookletimposer")`."""

    def test_split_join_points_into_appdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            (a / "usr/share/bookletimposer").mkdir(parents=True)
            cfg = a / "usr/lib/python3/dist-packages/bookletimposer/config.py"
            _write(cfg, 'import os\nD = os.path.join("/", "usr", "share", "bookletimposer")\n')
            relocate_python_usr_literals(a)
            ns = {"__file__": str(cfg)}
            exec(cfg.read_text(), ns)
            self.assertEqual(ns["D"], str((a / "usr/share/bookletimposer").resolve()))


class PythonLauncherNotBinpatched(unittest.TestCase):
    """Video Downloader: `'.' + "/usr/share/x"` became "/.././/share/x" after binpatch."""

    def test_python_launcher_left_to_literal_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/share/vd").mkdir(parents=True)
            _write(root / "usr/bin/vd", '#!/usr/bin/python3\np = "." + "/usr/share/vd"\n', 0o755)
            insp = inspect_extracted_deb(root, "vd")
            self.assertNotIn("usr/bin/vd", insp.hardcoded_usr_paths)
            a = root
            relocate_python_usr_literals(a)
            self.assertNotIn('"/usr/share/vd"', (root / "usr/bin/vd").read_text())


class LinkedShellLauncher(unittest.TestCase):
    """Kupfer: usr/bin/kupfer links to usr/share/kupfer/kupfer-activate.sh."""

    def test_linked_launcher_is_relocated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "usr/share/kupfer/kupfer-activate.sh",
                   '#!/bin/sh\nPYTHONDIR="/usr/share/kupfer"\nexec python3 "$PYTHONDIR/k.py"\n', 0o755)
            (root / "usr/bin").mkdir(parents=True)
            os.symlink("../share/kupfer/kupfer-activate.sh", root / "usr/bin/kupfer")
            insp = inspect_extracted_deb(root, "kupfer")
            self.assertIn("usr/share/kupfer/kupfer-activate.sh", insp.hardcoded_usr_paths)

    def test_desktop_exec_script_is_relocated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root / "usr/share/fx/run_fx", "#!/bin/sh\ncd /usr/share/fx\nexec python3 fx.py\n", 0o755)
            _write(root / "usr/share/applications/fx.desktop",
                   "[Desktop Entry]\nType=Application\nName=Fx\nExec=/usr/share/fx/run_fx\n")
            insp = inspect_extracted_deb(root, "fx")
            self.assertIn("usr/share/fx/run_fx", insp.hardcoded_usr_paths)


class ExecOutsideBin(unittest.TestCase):
    """Fracatux: `Exec=/usr/share/fracatux/run_fracatux` gets a usr/bin link."""

    def test_link_made_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            _write(a / "usr/share/fx/run_fx", "#!/bin/sh\n", 0o755)
            _link_exec_program(a, "/usr/share/fx/run_fx %f")
            link = a / "usr/bin/run_fx"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), (a / "usr/share/fx/run_fx").resolve())
            _link_exec_program(a, "/usr/bin/other")
            self.assertFalse((a / "usr/bin/other").exists())


class TclInSh(unittest.TestCase):
    """tkrev: the shell prelude on line 2 was read by Tcl too."""

    SCRIPT = (b'#!/bin/sh\n#-*-tcl-*-\n# the next line restarts using wish \\\n'
              b'    exec wish "$0" -- ${1+"$@"}\n\nset TclRoot /usr/share\nputs $TclRoot\n')

    def test_paths_use_env_and_prelude_after_exec(self):
        out = binpatch_tcl_in_sh(self.SCRIPT, "usr/bin/tkrev", None)
        self.assertIsNotNone(out)
        lines = out.decode().splitlines()
        self.assertTrue(lines[3].strip().startswith("exec wish"))
        self.assertIn("info exists ::env(PYDEB2AI_USR)", lines[4])
        self.assertIn("set TclRoot $::env(PYDEB2AI_USR)/share", out.decode())
        self.assertNotIn("_pydeb2ai_usr=", out.decode())

    def test_plain_shell_script_is_not_tcl(self):
        self.assertIsNone(binpatch_tcl_in_sh(b"#!/bin/sh\nexec /usr/bin/foo\n", "usr/bin/x", None))


class TclInShEtc(unittest.TestCase):
    """tkrev: `source /etc/tkrev/tkrev_def.tcl` holds its defaults."""

    def test_own_etc_file_relocated(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            _write(a / "etc/tkrev/tkrev_def.tcl", "set x 1\n")
            script = TclInSh.SCRIPT + b"source /etc/tkrev/tkrev_def.tcl\nsource /etc/other/x.tcl\n"
            out = binpatch_tcl_in_sh(script, "usr/bin/tkrev", a).decode()
            self.assertIn("source $::env(PYDEB2AI_USR)/../etc/tkrev/tkrev_def.tcl", out)
            self.assertIn("source /etc/other/x.tcl", out)


class AppImageAwareProgram(unittest.TestCase):
    """FreedroidRPG puts $APPDIR in front of its /usr paths itself."""

    def test_not_binpatched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/share/fd").mkdir(parents=True)
            fd = root / "usr/games/fd"
            fd.parent.mkdir(parents=True)
            fd.write_bytes(b"\x7fELF" + b"\x00" * 60 + b"\x00APPDIR\x00/usr/share/fd\x00")
            fd.chmod(0o755)
            insp = inspect_extracted_deb(root, "fd")
            self.assertNotIn("usr/games/fd", insp.hardcoded_usr_paths)


class GamesShareLink(unittest.TestCase):
    """FreedroidRPG changes into usr/games before it opens `././/share/freedroidrpg`."""

    def test_link_only_for_binpatched_games(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            (a / "usr/share").mkdir(parents=True)
            (a / "usr/games").mkdir(parents=True)
            self.assertFalse(link_games_share(a, ["usr/bin/x"]))
            self.assertTrue(link_games_share(a, ["usr/games/freedroidRPG"]))
            self.assertEqual(os.readlink(a / "usr/games/share"), "../share")


if __name__ == "__main__":
    unittest.main()
