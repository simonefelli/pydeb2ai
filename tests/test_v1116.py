"""v1.1.16: lessons from the real first try of v1.1.15 on 90 new apps (trixie host)."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_v1115 import _draft, _pkg, _write  # noqa: E402

from pydeb2ai.appdir import (  # noqa: E402
    build_aspell_hashes,
    link_bin_share,
    patch_perl_diagnostics,
    path_env_defaults,
)
from pydeb2ai.apprun import host_env_var_names, render_libc_apprun, render_native_apprun  # noqa: E402
from pydeb2ai.drafter import _HARDCODED_USR_SCRIPT_RE  # noqa: E402


class AppRunDataPaths(unittest.TestCase):
    """JNI dirs, /etc/xdg and aspell (Jameica, Luakit, Lios)."""

    def test_both_appruns_have_the_block_and_parse(self):
        for text in (render_libc_apprun(), render_native_apprun()):
            self.assertIn('"$HERE/usr/lib/jni"', text)
            self.assertIn('XDG_CONFIG_DIRS="${XDG_CONFIG_DIRS:-/etc/xdg}:$HERE/etc/xdg"', text)
            self.assertIn("dict-dir $HERE/usr/lib/aspell", text)
            with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
                f.write(text)
            try:
                subprocess.run(["sh", "-n", f.name], check=True)
            finally:
                os.unlink(f.name)

    def test_host_programs_get_these_back(self):
        names = host_env_var_names()
        self.assertIn("XDG_CONFIG_DIRS", names)
        self.assertIn("ASPELL_CONF", names)

    def test_block_runs(self):
        block = render_libc_apprun()
        start = block.index('if [ -d "$HERE/usr/lib/jvm" ]')
        end = block.index("fi\n", block.index('if [ -d "$HERE/usr/lib/aspell" ]')) + 3
        with tempfile.TemporaryDirectory() as td:
            for d in ("usr/lib/jvm", "usr/lib/jni", "usr/lib/x86_64-linux-gnu/jni", "etc/xdg", "usr/lib/aspell"):
                (Path(td) / d).mkdir(parents=True)
            script = f'HERE="{td}"\nunset LD_LIBRARY_PATH XDG_CONFIG_DIRS ASPELL_CONF\n' + block[start:end] + \
                'echo "$LD_LIBRARY_PATH|$XDG_CONFIG_DIRS|$ASPELL_CONF"\n'
            out = subprocess.run(["sh", "-c", script], stdout=subprocess.PIPE, check=True, text=True).stdout.strip()
        ld, xdg, aspell = out.split("|")
        self.assertEqual(ld, f"{td}/usr/lib/x86_64-linux-gnu/jni:{td}/usr/lib/jni")
        self.assertEqual(xdg, f"/etc/xdg:{td}/etc/xdg")
        self.assertEqual(aspell, f"data-dir {td}/usr/lib/aspell;dict-dir {td}/usr/lib/aspell")


class PathEnvDefaults(unittest.TestCase):
    def test_tessdata_and_tcl_modules(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _write(app / "usr/share/tesseract-ocr/5/tessdata/eng.traineddata", "x")
            _write(app / "usr/share/tcltk/tcl8.6/tcl8/msgcat-1.6.1.tm", "x")
            env = path_env_defaults(app)
        self.assertEqual(env["TESSDATA_PREFIX"], "$HERE/usr/share/tesseract-ocr/5/tessdata")
        self.assertEqual(env["TCL8_6_TM_PATH"], "$HERE/usr/share/tcltk/tcl8.6/tcl8")


class BinShareLink(unittest.TestCase):
    def test_link_made_once(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            (app / "usr/bin").mkdir(parents=True)
            (app / "usr/share/games/hedgewars").mkdir(parents=True)
            self.assertTrue(link_bin_share(app))
            self.assertTrue((app / "usr/bin/share/games/hedgewars").is_dir())
            self.assertFalse(link_bin_share(app))


class PerlDiagnostics(unittest.TestCase):
    def test_privlib_from_own_dir(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            pm = app / "usr/share/perl/5.40.1/diagnostics.pm"
            _write(pm, "use Config;\nmy $privlib = $Config{privlibexp};\nmy @trypod = ();\n")
            self.assertEqual(patch_perl_diagnostics(app), ["usr/share/perl/5.40.1/diagnostics.pm"])
            text = pm.read_text()
            self.assertIn("File::Basename::dirname(__FILE__)", text)
            self.assertNotIn("$Config{privlibexp}", text)
            self.assertEqual(patch_perl_diagnostics(app), [])


class AspellHashes(unittest.TestCase):
    def test_missing_rws_built_with_bundled_tools(self):
        import gzip
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _write(app / "usr/bin/precat", "#!/bin/sh\ncat\n", 0o755)
            # A fake `aspell ... create master OUT` that writes its input to OUT.
            _write(app / "usr/bin/aspell", '#!/bin/sh\nfor a; do out="$a"; done\ncat > "$out"\n', 0o755)
            share = app / "usr/share/aspell"
            share.mkdir(parents=True)
            (share / "en-common.cwl.gz").write_bytes(gzip.compress(b"hello\nworld\n"))
            lib = app / "usr/lib/aspell"
            lib.mkdir(parents=True)
            (lib / "en-common.rws").symlink_to("/var/lib/aspell/en-common.rws")
            (lib / "en-other.rws").symlink_to("/var/lib/aspell/en-other.rws")  # no .cwl.gz
            self.assertEqual(build_aspell_hashes(app), ["en-common"])
            rws = lib / "en-common.rws"
            self.assertFalse(rws.is_symlink())
            self.assertEqual(rws.read_bytes(), b"hello\nworld\n")
            self.assertTrue((lib / "en-other.rws").is_symlink())


class DraftShellPrefix(unittest.TestCase):
    def test_bare_prefix_usr_counts(self):
        coot = b'#!/bin/sh\nprefix=/usr\nexec_prefix=${prefix}\n${exec_prefix}/libexec/coot-1 "$@"\n'
        self.assertEqual([m.group() for m in _HARDCODED_USR_SCRIPT_RE.finditer(coot)], [b"/usr"])
        self.assertTrue(_HARDCODED_USR_SCRIPT_RE.search(b'#!/bin/sh\nprefix="/usr"\n'))
        self.assertFalse(_HARDCODED_USR_SCRIPT_RE.search(b"#!/bin/sh\nexec /usr/bin/foo\n"))
        self.assertFalse(_HARDCODED_USR_SCRIPT_RE.search(b"#!/bin/sh\nPATH=/usr/bin:$PATH\n"))


class GweatherLocations(unittest.TestCase):
    def test_added_with_libgweather4(self):
        text = (_pkg("picplanner", "libgtk-4-1, libgweather-4-0t64") + _pkg("libgtk-4-1")
                + _pkg("libgweather-4-0t64", "libgweather-4-common") + _pkg("libgweather-4-common")
                + _pkg("gweather-locations"))
        res, recipe = _draft(text, "picplanner", dist="resolute")
        self.assertIn("gweather-locations", recipe.ingredients.packages)

    def test_not_added_without_it(self):
        text = _pkg("app", "libgtk-4-1") + _pkg("libgtk-4-1") + _pkg("gweather-locations")
        _res, recipe = _draft(text, "app")
        self.assertNotIn("gweather-locations", recipe.ingredients.packages)


if __name__ == "__main__":
    unittest.main()


class LinkSiblingProgramsTest(unittest.TestCase):
    def test_links_helpers_next_to_real_program(self):
        from pydeb2ai.appdir import link_sibling_programs
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            real = a / "usr/lib/hw/bin"
            real.mkdir(parents=True)
            for n in ("hw", "hwengine", "hwengine.bin", "data.txt"):
                (real / n).write_text("x")
                if n != "data.txt":
                    os.chmod(real / n, 0o755)
            (a / "usr/games").mkdir(parents=True)
            (a / "usr/bin").mkdir(parents=True)
            (a / "usr/games/hw").symlink_to("../lib/hw/bin/hw")
            (a / "usr/bin/hwengine-taken").write_text("y")
            made = link_sibling_programs(a)
            self.assertEqual(made, ["hw", "hwengine"])
            self.assertEqual(os.readlink(a / "usr/bin/hwengine"), "../lib/hw/bin/hwengine")
            self.assertFalse((a / "usr/bin/data.txt").exists())
            self.assertEqual(link_sibling_programs(a), [])

