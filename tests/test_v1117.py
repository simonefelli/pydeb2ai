"""v1.1.17: lessons from the real first try of v1.1.16 on a third set of 90 new apps."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_v1115 import _draft, _elf, _pkg, _write  # noqa: E402

from pydeb2ai.appdir import (  # noqa: E402
    _binpatch_bytes,
    clean_exec_value,
    install_wrap_bins_shims,
    relocate_tcl_pkgindex,
)
from pydeb2ai.drafter import python_literal_script_lines  # noqa: E402
from pydeb2ai.report import host_library_report  # noqa: E402


class WrapPatternSkipsLibraries(unittest.TestCase):
    """KLayout: `wrap_bins: usr/lib/klayout/*` must not wrap executable .so files."""

    def test_library_left_alone_program_wrapped(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            d = a / "usr/lib/kl"
            d.mkdir(parents=True)
            _elf(d / "klayout", [3, 1, 2])           # PT_INTERP: a program
            _elf(d / "libkl.so.0", [1, 2])           # no PT_INTERP: a library
            for n in ("klayout", "libkl.so.0"):
                os.chmod(d / n, 0o755)
            install_wrap_bins_shims(a, ["usr/lib/kl/*"], bundle_libc=True)
            self.assertTrue((d / "klayout.bin").exists())
            self.assertFalse((d / "libkl.so.0.bin").exists())
            self.assertTrue((d / "libkl.so.0").read_bytes().startswith(b"\x7fELF"))


class PythonPathsFromRealFile(unittest.TestCase):
    """Ghextris: a module started through a usr/games link finds its data."""

    def test_realpath(self):
        cmds = python_literal_script_lines("usr/share/games/g/g.py", ["/usr/share/games/g"])
        self.assertTrue(cmds)
        self.assertIn("realpath(__file__)", cmds[0])
        self.assertNotIn("abspath(__file__)", cmds[0])


class TclPkgIndex(unittest.TestCase):
    """Scid: Tk's pkgIndex.tcl loads libtk by its /usr path."""

    def test_rewritten_relative_to_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            _write(a / "usr/lib/x86_64-linux-gnu/libtk8.6.so", "x")
            idx = a / "usr/lib/tcltk/x86_64-linux-gnu/tk8.6/pkgIndex.tcl"
            _write(idx, "package ifneeded Tk 8.6 [list load [file normalize "
                        "[file join /usr/lib/x86_64-linux-gnu libtk8.6.so]]]\n"
                        "# comment /usr/lib\n"
                        "package ifneeded X 1 {load /usr/lib/x86_64-linux-gnu/libtk8.6.so}\n"
                        "package ifneeded Y 1 [list load /usr/lib/nothere.so]\n")
            self.assertEqual(relocate_tcl_pkgindex(a), [idx.relative_to(a).as_posix()])
            text = idx.read_text()
            self.assertIn("[file join $dir/../../../../lib/x86_64-linux-gnu libtk8.6.so]", text)
            self.assertIn("# comment /usr/lib", text)
            self.assertIn("{load /usr/lib/x86_64-linux-gnu/libtk8.6.so}", text)
            self.assertIn("/usr/lib/nothere.so", text)


class PythonCtypesHostLibraries(unittest.TestCase):
    """SC Controller: python-usb1 opens libusb-1.0.so.0 with ctypes."""

    def test_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            _write(a / "usr/lib/python3/dist-packages/usb1/_libusb1.py",
                   "libusb_list = ['libusb-1.0.so.0', 'libusb-1.0.so']\n")
            rep = host_library_report(a, {"libusb-1.0.so.0"}, {"libusb-1.0-0"})
            self.assertEqual(rep.host_provided.get("libusb-1.0.so.0"), "libusb-1.0-0")
            rep2 = host_library_report(a, set(), {"libusb-1.0-0"})
            self.assertNotIn("libusb-1.0.so.0", rep2.host_provided)


class ShCExecWithAssignments(unittest.TestCase):
    """Netgen: `sh -c 'VAR=/usr/... /usr/bin/netgen'`."""

    def test_usr_assignments_dropped(self):
        v = "sh -c 'LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu/netgen NETGENDIR=/usr/share/netgen /usr/bin/netgen'"
        self.assertEqual(clean_exec_value(v), "netgen")

    def test_other_assignments_become_env(self):
        self.assertEqual(clean_exec_value("sh -c 'FOO=1 /usr/bin/x %F'"), "env FOO=1 x %F")

    def test_double_quotes_unchanged(self):
        self.assertEqual(clean_exec_value('sh -c "wesnoth-1.18 >/dev/null 2>&1"'), "wesnoth-1.18")


class NoDependsAddsRecommends(unittest.TestCase):
    """FreeDM: a data package that only recommends its engine."""

    def test_added(self):
        text = ("Package: freedm\nVersion: 1-1\nFilename: pool/main/f/freedm_all.deb\n"
                "Recommends: dsda-doom | doom-engine\n\n" + _pkg("dsda-doom"))
        _res, recipe = _draft(text, "freedm")
        self.assertIn("dsda-doom", recipe.ingredients.packages)

    def test_not_added_with_depends(self):
        text = ("Package: app\nVersion: 1-1\nFilename: pool/main/a/app_amd64.deb\n"
                "Depends: libc6\nRecommends: extra\n\n" + _pkg("libc6") + _pkg("extra"))
        _res, recipe = _draft(text, "app")
        self.assertNotIn("extra", recipe.ingredients.packages)


class Utf16Binpatch(unittest.TestCase):
    """Lomiri Clock: QStringLiteral("/usr/share/lomiri-clock-app")."""

    def test_bundled_target_relocated_host_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp)
            (a / "usr/share/clock").mkdir(parents=True)
            data = (b"\0\0" + "/usr/share/clock".encode("utf-16-le") + b"\0\0"
                    + "/usr/share/hostonly".encode("utf-16-le") + b"\0\0")
            out = _binpatch_bytes(data, a)
            self.assertEqual(len(out), len(data))
            self.assertIn("././/share/clock".encode("utf-16-le"), out)
            self.assertIn("/usr/share/hostonly".encode("utf-16-le"), out)
            self.assertEqual(_binpatch_bytes(data, None), data)


if __name__ == "__main__":
    unittest.main()
