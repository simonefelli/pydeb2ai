"""v1.1.25: fixes from the 270-app first try of v1.1.24 (Ubuntu from stonking)."""

import os
import shutil
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pydeb2ai.appdir import (  # noqa: E402
    _binpatch_file_bytes,
    _drop_undefined_actions,
    binpatch_shell_script,
    fix_desktop_file,
    fix_dpkg_architecture_calls,
    install_gnustep_app_loaders,
    own_etc_entry,
    relocate_bundled_shell_scripts,
    relocate_python_usr_literals,
    relocate_tcl_script_paths,
)
from pydeb2ai.apprun import absolute_runpath_dirs, render_libc_apprun  # noqa: E402
from pydeb2ai.drafter import _runtime_library_packages  # noqa: E402


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


class ShellOwnEtc(unittest.TestCase):
    def test_own_etc_path_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "etc/gnumed/gnumed-client.conf", "x")
            data = (b'#!/bin/bash\nSYSCONF="/etc/gnumed/gnumed-client.conf"\n'
                    b'[ -r /etc/gnumed/local.sh ] && . /etc/gnumed/local.sh\n'
                    b"echo '/etc/gnumed/x'\ncat /etc/passwd\n")
            out = binpatch_shell_script(data, "usr/bin/gnumed", a)
            self.assertIn(b'SYSCONF="${_pydeb2ai_usr}/../etc/gnumed/gnumed-client.conf"', out)
            self.assertIn(b"[ -r ${_pydeb2ai_usr}/../etc/gnumed/local.sh ]", out)
            self.assertIn(b"echo '/etc/gnumed/x'", out)  # single quotes stay
            self.assertIn(b"cat /etc/passwd", out)  # not the app's own
            self.assertIn(b"_pydeb2ai_usr=", out)

    def test_shared_etc_names_stay(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "etc/xdg/foo.conf", "x")
            _touch(a / "etc/pfm.conf", "x")
            self.assertFalse(own_etc_entry(a, "xdg"))
            self.assertTrue(own_etc_entry(a, "pfm.conf"))
            self.assertFalse(own_etc_entry(a, "missing"))

    def test_etc_only_script_not_otherwise_relocatable(self):
        # OpenRefine's refine: a host-only /usr path, but its own /etc ini file.
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "etc/openrefine/refine.ini", "x")
            _touch(a / "usr/share/openrefine/refine",
                   "#!/usr/bin/env bash\nREFINE_INI_PATH=/etc/openrefine/refine.ini\n"
                   "export JAVA_HOME=$(/usr/libexec/java_home)\n", 0o755)
            changed = relocate_bundled_shell_scripts(a, host_root=a / "nohost")
            self.assertEqual(changed, ["usr/share/openrefine/refine"])
            text = (a / "usr/share/openrefine/refine").read_text()
            self.assertIn("REFINE_INI_PATH=${_pydeb2ai_usr}/../etc/openrefine/refine.ini", text)
            self.assertIn("$(/usr/libexec/java_home)", text)


class TclScripts(unittest.TestCase):
    def test_magic_and_pfm(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/share/magic/bitmaps/up.gif", "x")
            _touch(a / "etc/pfm.conf", "x")
            w = a / "usr/lib/x86_64-linux-gnu/magic/tcl/wrapper.tcl"
            _touch(w, "# /usr/share/magic/bitmaps/up.gif\n"
                      "    image create photo stdglyph -file /usr/share/magic/bitmaps/up.gif\n"
                      "set x /usr/share/icons/hicolor\n"
                      "set y {/usr/share/magic/bitmaps/up.gif}x\n")
            c = a / "usr/share/pfm/config.tcl"
            _touch(c, "            set configFile {/etc/pfm.conf}\n"
                      "set initialdir {/usr/bin}\n")
            _touch(a / "usr/share/tcltk/tk8.6/x.tcl", "set a /usr/share/magic/bitmaps/up.gif\n")
            changed = relocate_tcl_script_paths(a)
            self.assertEqual(sorted(changed), ["usr/lib/x86_64-linux-gnu/magic/tcl/wrapper.tcl",
                                               "usr/share/pfm/config.tcl"])
            wt = w.read_text()
            self.assertIn("-file $::env(APPDIR)/usr/share/magic/bitmaps/up.gif\n", wt)
            self.assertTrue(wt.startswith("# /usr/share/magic"))
            self.assertIn("set x /usr/share/icons/hicolor", wt)
            self.assertIn("set y {/usr/share/magic/bitmaps/up.gif}x", wt)  # not a whole braced word
            ct = c.read_text()
            self.assertIn('set configFile "$::env(APPDIR)/etc/pfm.conf"\n', ct)
            self.assertIn("set initialdir {/usr/bin}", ct)

    def test_pfm_conf_values_relative(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/share/pfm/msgs/ROOT.msg", "x")
            _touch(a / "usr/share/doc/pfm/html/index.html", "x")
            _touch(a / "etc/pfm.conf", "# comment /usr/share/pfm/msgs\nlanguageDir /usr/share/pfm/msgs\n"
                                       "docDir /usr/share/doc/pfm/html\nexampleDir /usr/share/pfm/examples\n"
                                       "otherDir /usr/share/pfm/msgs\n")
            c = a / "usr/share/pfm/config.tcl"
            _touch(c, "    set installDir [file dirname [file normalize [info script]]]\n"
                      "        set configFile {/etc/pfm.conf}\n"
                      "        set languageDir [file join $installDir $languageDir]\n"
                      "        set docDir [file join $installDir $docDir]\n"
                      "        set exampleDir [file join $installDir $exampleDir]\n")
            changed = relocate_tcl_script_paths(a)
            self.assertEqual(changed, ["usr/share/pfm/config.tcl", "etc/pfm.conf"])
            conf = (a / "etc/pfm.conf").read_text()
            self.assertIn("languageDir msgs\n", conf)
            self.assertIn("docDir ../doc/pfm/html\n", conf)
            self.assertIn("exampleDir /usr/share/pfm/examples\n", conf)  # not bundled
            self.assertIn("otherDir /usr/share/pfm/msgs\n", conf)        # not joined by the script
            self.assertTrue(conf.startswith("# comment /usr/share/pfm/msgs"))


class PythonFormatPaths(unittest.TestCase):
    def test_inkcut_icon_format_path(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/share/icons/silk/16x16").mkdir(parents=True)
            (a / "usr/share/icons/hicolor/16x16").mkdir(parents=True)
            py = a / "usr/share/inkcut/inkcut/core/utils.py"
            _touch(py, 'def icon_path(name):\n'
                       '    return "/usr/share/icons/silk/16x16/%s.png" % name\n'
                       'H = "/usr/share/icons/hicolor/16x16/%s.png"\n')
            self.assertEqual(relocate_python_usr_literals(a), ["usr/share/inkcut/inkcut/core/utils.py"])
            text = py.read_text()
            self.assertIn("'../../../../share/icons/silk/16x16/%s.png') % name", text)
            self.assertIn('H = "/usr/share/icons/hicolor/16x16/%s.png"', text)


class LibraryLookup(unittest.TestCase):
    def test_absolute_runpath_dir(self):
        src = shutil.which("true")
        if not src:
            self.skipTest("no ELF to read")
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/lib/muse/modules/libmuse_core.so", "x")
            # No real ELF with that RUNPATH here: the dir is only found through one.
            self.assertEqual(absolute_runpath_dirs(a), [])

    def test_runtime_library_other_package_names(self):
        class Index:
            by_name = {"libmuparser2v5": 1, "libqhull-r8.0": 1, "libqhull8.0": 1, "libfoo1": 1}
        out = _runtime_library_packages(Index(), ["libmuparser.so.2", "libqhull_r.so.8", "libfoo.so.1"],
                                        set(), set(), set())
        self.assertEqual(out, ["libmuparser2v5", "libqhull-r8.0", "libfoo1"])

    def test_jna_library_path_in_apprun(self):
        text = render_libc_apprun(env={}) if "env" in render_libc_apprun.__code__.co_varnames else render_libc_apprun()
        self.assertIn("jna.library.path=", text)
        self.assertIn("JAVA_TOOL_OPTIONS", text)


class JnaDispatch(unittest.TestCase):
    def test_dispatch_library_added_to_debian_jar(self):
        import zipfile
        from pydeb2ai.appdir import add_jna_dispatch_to_jars
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/lib/x86_64-linux-gnu/jni/libjnidispatch.system.so", b"\x7fELFjni")
            jar = a / "usr/share/java/jna-5.18.1.jar"
            jar.parent.mkdir(parents=True)
            with zipfile.ZipFile(jar, "w") as z:
                z.writestr("com/sun/jna/Native.class", b"cafe")
            (a / "usr/share/java/jna.jar").symlink_to("jna-5.18.1.jar")
            with zipfile.ZipFile(a / "usr/share/java/jna-platform.jar", "w") as z:
                z.writestr("com/sun/jna/platform/X.class", b"cafe")
            self.assertEqual(add_jna_dispatch_to_jars(a), ["usr/share/java/jna-5.18.1.jar"])
            with zipfile.ZipFile(jar) as z:
                self.assertEqual(z.read("com/sun/jna/linux-x86-64/libjnidispatch.so"), b"\x7fELFjni")
            self.assertEqual(add_jna_dispatch_to_jars(a), [])  # already there


class ChangedFolder(unittest.TestCase):
    def test_bundled_program_string_becomes_bare_name(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/bin/unzip", "x", 0o755)
            data = (b"\x7fELF....\x00_ZN8QProcess19setWorkingDirectoryERK7QString\x00"
                    b"/usr/bin/unzip\x00/usr/bin/zip\x00/usr/share/vym/x\x00")
            out = _binpatch_file_bytes(data, "usr/bin/vym", a)
            self.assertEqual(len(out), len(data))
            self.assertIn(b"\x00unzip\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00", out)
            self.assertIn(b"\x00/usr/bin/zip\x00", out)  # not bundled: the host's
            self.assertIn(b"././/share/vym/x", out)
            self.assertEqual(os.readlink(a / "usr/unzip"), "bin/unzip")  # its exists() check from usr/
            self.assertFalse((a / "usr/zip").is_symlink())

    def test_without_working_dir_call_relative_path_stays(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/bin/unzip", "x", 0o755)
            out = _binpatch_file_bytes(b"\x7fELF\x00/usr/bin/unzip\x00", "usr/bin/x", a)
            self.assertIn(b"././/bin/unzip", out)


class DraftDetails(unittest.TestCase):
    def test_dpkg_architecture_call(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            (a / "usr/lib/x86_64-linux-gnu").mkdir(parents=True)
            p = a / "usr/bin/geotranz"
            _touch(p, '#!/bin/bash\nARCH="`dpkg-architecture -qDEB_HOST_MULTIARCH`"\n'
                      'A=$(dpkg-architecture -qDEB_HOST_ARCH)\n', 0o755)
            self.assertEqual(fix_dpkg_architecture_calls(a), ["usr/bin/geotranz"])
            text = p.read_text()
            self.assertIn('ARCH="x86_64-linux-gnu"', text)
            self.assertIn("A=amd64", text)
            self.assertTrue(os.access(p, os.X_OK))


class DesktopFiles(unittest.TestCase):
    def test_unregistered_category(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "kaces.desktop"
            p.write_text("[Desktop Entry]\nType=Application\nName=K\nExec=k\nCategories=Game;CardGame;Kgames;\n")
            fix_desktop_file(p)
            self.assertIn("Categories=Game;CardGame;X-Kgames;\n", p.read_text())

    def test_unlisted_action_group_dropped(self):
        lines = ["[Desktop Entry]", "Type=Application", "Name=M", "Exec=mcgui", "",
                 "[Desktop Action Help]", "Name=Help", "Exec=mcdoc"]
        out = _drop_undefined_actions(lines, "m.desktop")
        self.assertNotIn("[Desktop Action Help]", out)
        self.assertNotIn("Exec=mcdoc", out)
        self.assertIn("Exec=mcgui", out)


class GnustepLoaders(unittest.TestCase):
    def test_loader_copy_in_app_folder(self):
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2", b"\x7fELFloader", 0o755)
            app = a / "usr/lib/x86_64-linux-gnu/GNUstep/Applications/Gomoku.app"
            _touch(app / "Gomoku", b"\x7fELFprog", 0o755)
            _touch(a / "usr/lib/x86_64-linux-gnu/GNUstep/Applications/Data.app/readme", "x")
            made = install_gnustep_app_loaders(a, bundle_libc=True)
            self.assertEqual(made, ["usr/lib/x86_64-linux-gnu/GNUstep/Applications/Gomoku.app/gnu-gnu-gnu/Gomoku"])
            self.assertEqual((app / "gnu-gnu-gnu/Gomoku").read_bytes(), b"\x7fELFloader")
            self.assertEqual(install_gnustep_app_loaders(a, bundle_libc=False), [])

    def test_wrapped_app_shim_prefers_copy(self):
        from pydeb2ai.apprun import render_ld_shim
        with tempfile.TemporaryDirectory() as td:
            a = Path(td)
            _touch(a / "usr/bin/ld-linux-x86-64.so.2", b"\x7fELFloader", 0o755)
            app = a / "usr/lib/x86_64-linux-gnu/GNUstep/Applications/Terminal.app"
            _touch(app / "Terminal.bin", b"\x7fELFprog", 0o755)
            _touch(app / "Terminal", render_ld_shim(here_expr='$(cd "$SELF_DIR/../../../../../.." && pwd)',
                                                    target_expr='$SELF_DIR/Terminal.bin', argv0_expr="$0"), 0o755)
            made = install_gnustep_app_loaders(a, bundle_libc=True)
            self.assertEqual(made, ["usr/lib/x86_64-linux-gnu/GNUstep/Applications/Terminal.app/gnu-gnu-gnu/Terminal"])
            shim = (app / "Terminal").read_text()
            self.assertIn('for _LDSO in "$SELF_DIR"/gnu-gnu-gnu/Terminal "$HERE"/usr/bin/ld-linux*.so.[0-9]; do', shim)
            self.assertEqual(subprocess.run(["sh", "-n", str(app / "Terminal")]).returncode, 0)

    def test_apprun_uses_app_folder_loader(self):
        text = render_libc_apprun(env={}) if "env" in render_libc_apprun.__code__.co_varnames else render_libc_apprun()
        self.assertIn('*/*.app/*)', text)
        self.assertIn('_GS_LD="${_GS_REAL%/*}/gnu-gnu-gnu/${_GS_REAL##*/}"', text)
        self.assertIn('LOADER="$_GS_LD"; TARGET_BIN="$_GS_REAL"', text)


if __name__ == "__main__":
    unittest.main()
