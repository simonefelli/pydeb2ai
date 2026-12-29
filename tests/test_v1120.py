"""v1.1.20: lessons from the real first try of v1.1.19 on a sixth set of 90 new apps."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pydeb2ai.appdir import (  # noqa: E402
    _PY_BARE_USR_SHARE_LITERAL_RE,
    _PY_USR_DATA_LITERAL_RE,
    env_python_shebangs,
    relocate_python_usr_literals,
)
from pydeb2ai.apprun import (  # noqa: E402
    PERL_SELF_MODULE,
    _SH_PERL5LIB,
    HOST_ENV_BASE_VARS,
    install_perl_self_module,
)
from pydeb2ai.packager import _desktop_name_value, safe_file_name  # noqa: E402


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


class TripleQuotedPaths(unittest.TestCase):
    """IDJC: `sys.path.insert(0, \"\"\"/usr/lib/idjc/site-packages\"\"\")`."""

    def test_regex_takes_triple_quotes(self):
        self.assertTrue(_PY_USR_DATA_LITERAL_RE.match('"""/usr/lib/idjc/site-packages"""'))
        self.assertTrue(_PY_USR_DATA_LITERAL_RE.match("'''/usr/share/x'''"))
        self.assertTrue(_PY_BARE_USR_SHARE_LITERAL_RE.match('"""/usr/share"""'))
        self.assertFalse(_PY_USR_DATA_LITERAL_RE.match('"/usr/share/x\''))

    def test_launcher_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            (appdir / "usr/lib/idjc/site-packages/idjc").mkdir(parents=True)
            _touch(appdir / "usr/bin/idjc",
                   '#!/usr/bin/python3\nimport sys\nsys.path.insert(0, """/usr/lib/idjc/site-packages""")\n',
                   0o755)
            relocate_python_usr_literals(appdir)
            text = (appdir / "usr/bin/idjc").read_text()
            self.assertNotIn('"""/usr/lib/idjc', text)
            compile(text, "idjc", "exec")


class SlashInName(unittest.TestCase):
    """HelpMan: "Helpman Manuals / Guides / Tutorials"."""

    def test_name_value_and_safe_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            _touch(Path(tmp) / "helpman.desktop", "[Desktop Entry]\nName=Helpman Manuals / Guides\nExec=x\n")
            raw = _desktop_name_value(Path(tmp))
            self.assertEqual(raw, "Helpman Manuals / Guides")
            self.assertEqual(safe_file_name(raw.replace("/", " ")), "Helpman_Manuals_Guides")


class EnvPythonShebangs(unittest.TestCase):
    """system-config-printer's launcher execs a bundled .py by its path."""

    def test_rewritten_when_python_bundled(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            _touch(appdir / "usr/bin/python3", b"\x7fELF", 0o755)
            _touch(appdir / "usr/share/scp/scp.py", "#! /usr/bin/python3\nprint(1)\n", 0o755)
            _touch(appdir / "usr/share/scp/args.py", "#!/usr/bin/python3 -s\nprint(1)\n", 0o755)
            _touch(appdir / "usr/share/scp/mod.py", "#!/usr/bin/python3\nprint(1)\n", 0o644)
            _touch(appdir / "usr/lib/python3.14/x.py", "#!/usr/bin/python3\n", 0o755)
            changed = env_python_shebangs(appdir)
            self.assertEqual(changed, ["usr/share/scp/scp.py"])
            self.assertTrue((appdir / "usr/share/scp/scp.py").read_text().startswith("#!/usr/bin/env python3\n"))
            self.assertTrue(os.access(appdir / "usr/share/scp/scp.py", os.X_OK))

    def test_untouched_without_bundled_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            _touch(appdir / "usr/share/a.py", "#!/usr/bin/python3\n", 0o755)
            self.assertEqual(env_python_shebangs(appdir), [])


class PerlSelf(unittest.TestCase):
    """Auto Multiple Choice runs `exec($^X, $script)`; $^X was the bundled loader."""

    def test_module_written_only_with_perl(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            self.assertFalse(install_perl_self_module(appdir))
            _touch(appdir / "usr/bin/perl", "#!/bin/sh\n", 0o755)
            self.assertTrue(install_perl_self_module(appdir))
            mod = appdir / "usr/lib/pydeb2ai/perl" / (PERL_SELF_MODULE + ".pm")
            self.assertIn("$^X = $ENV{PYDEB2AI_PERL}", mod.read_text())

    def test_apprun_snippet(self):
        self.assertIn("PERL5OPT", _SH_PERL5LIB)
        self.assertIn("PERL5OPT", HOST_ENV_BASE_VARS)
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as fh:
            fh.write(_SH_PERL5LIB)
        try:
            subprocess.run(["sh", "-n", fh.name], check=True)
        finally:
            os.unlink(fh.name)

    @unittest.skipUnless(Path("/usr/bin/perl").exists(), "needs perl")
    def test_module_sets_x(self):
        with tempfile.TemporaryDirectory() as tmp:
            appdir = Path(tmp)
            _touch(appdir / "usr/bin/perl", "#!/bin/sh\n", 0o755)
            install_perl_self_module(appdir)
            env = dict(os.environ, PERL5LIB=str(appdir / "usr/lib/pydeb2ai/perl"),
                       PERL5OPT="-M" + PERL_SELF_MODULE, PYDEB2AI_PERL=str(appdir / "usr/bin/perl"))
            out = subprocess.run(["perl", "-e", "print $^X"], env=env, capture_output=True, text=True, check=True)
            self.assertEqual(out.stdout, str(appdir / "usr/bin/perl"))


class DraftTripleQuotes(unittest.TestCase):
    """IDJC's draft sed lines had left `""__import__(...)""` behind."""

    def test_sed_lines_handle_all_quote_styles(self):
        from pydeb2ai.drafter import python_literal_script_lines
        with tempfile.TemporaryDirectory() as tmp:
            mod = Path(tmp) / "usr/lib/x/m.py"
            q3, s3 = '"' * 3, "'" * 3
            _touch(mod, f'A = {q3}/usr/lib/idjc{q3}\nB = {s3}/usr/lib/idjc{s3}\n'
                        'C = "/usr/lib/idjc"\nD = r\'/usr/lib/idjc\'\n')
            for cmd in python_literal_script_lines("usr/lib/x/m.py", ["/usr/lib/idjc"]):
                subprocess.run(["sh", "-c", cmd], cwd=tmp, check=True)
            text = mod.read_text()
            self.assertNotIn("/usr/lib/idjc", text)
            self.assertNotIn('""__import__', text)
            compile(text, str(mod), "exec")


if __name__ == "__main__":
    unittest.main()
