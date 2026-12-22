"""v1.0.35: ELF reading, host-library and package-size reports, auto-wrapping helpers."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import auto_wrap_path_bins, install_wrap_bins_shims, media_env_defaults
from pydeb2ai.report import host_library_report, largest_debs, read_elf_info, soname_package

# Any dynamically linked host program works as a sample ELF executable.
_SAMPLE = next((p for p in ("/bin/ls", "/usr/bin/ls", "/bin/true", "/usr/bin/true") if os.path.isfile(p)), None)


def _sample_info():
    return read_elf_info(Path(_SAMPLE)) if _SAMPLE else None


@unittest.skipUnless(_SAMPLE and _sample_info() and _sample_info().has_interp, "needs a dynamic host program")
class TestElfReading(unittest.TestCase):
    def test_reads_interp_and_needed(self):
        info = read_elf_info(Path(_SAMPLE))
        self.assertTrue(info.has_interp)
        self.assertIn("libc.so.6", info.needed)

    def test_non_elf_and_truncated_files(self):
        with tempfile.TemporaryDirectory() as td:
            text = Path(td) / "script"
            text.write_text("#!/bin/sh\necho hi\n")
            self.assertIsNone(read_elf_info(text))
            cut = Path(td) / "cut"
            cut.write_bytes(Path(_SAMPLE).read_bytes()[:40])
            info = read_elf_info(cut)  # no exception, nothing readable
            self.assertEqual(info.needed, [])

    def test_host_library_report_splits_excluded_and_missing(self):
        needed = [n for n in read_elf_info(Path(_SAMPLE)).needed if n != "libc.so.6"]
        if not needed:
            self.skipTest("sample program needs only libc")
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/bin").mkdir(parents=True)
            shutil.copy2(_SAMPLE, appdir / "usr/bin/tool")
            excluded, missing = needed[0], needed[1:]
            report = host_library_report(appdir, {excluded}, package_names=set())
            self.assertIn(excluded, report.host_provided)
            for soname in missing:
                self.assertEqual(report.missing[soname], "usr/bin/tool")
            # glibc is never reported, and a bundled library is not missing.
            self.assertNotIn("libc.so.6", report.missing)
            if missing:
                (appdir / "usr/lib").mkdir()
                (appdir / "usr/lib" / missing[0]).write_bytes(b"")
                self.assertNotIn(missing[0], host_library_report(appdir, {excluded}).missing)


class TestReportHelpers(unittest.TestCase):
    def test_soname_package(self):
        names = {"libopengl0", "libfoo2-3", "libbar1t64"}
        self.assertEqual(soname_package(names, "libOpenGL.so.0"), "libopengl0")
        self.assertEqual(soname_package(names, "libfoo2.so.3"), "libfoo2-3")
        self.assertEqual(soname_package(names, "libbar.so.1"), "libbar1t64")
        self.assertEqual(soname_package(names, "libjack.so.0"), "")

    def test_largest_debs(self):
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for name, size in (("small", 10), ("breeze-wallpaper", 300), ("mid", 100)):
                p = Path(td) / f"{name}_1.0_all.deb"
                p.write_bytes(b"x" * size)
                paths.append(p)
            self.assertEqual(largest_debs(paths, top=2), [("breeze-wallpaper", 300), ("mid", 100)])

    def test_media_env_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            self.assertEqual(media_env_defaults(appdir), {})
            (appdir / "usr/lib/x86_64-linux-gnu/mlt-7").mkdir(parents=True)
            (appdir / "usr/share/mlt-7/profiles").mkdir(parents=True)
            (appdir / "usr/lib/frei0r-1").mkdir(parents=True)
            (appdir / "usr/lib/frei0r-1/glow.so").write_bytes(b"")
            (appdir / "usr/lib/ladspa").mkdir(parents=True)  # empty: not set
            env = media_env_defaults(appdir)
            self.assertEqual(env["MLT_REPOSITORY"], "$HERE/usr/lib/x86_64-linux-gnu/mlt-7")
            self.assertEqual(env["MLT_PROFILES_PATH"], "$HERE/usr/share/mlt-7/profiles")
            self.assertNotIn("MLT_PRESETS_PATH", env)
            self.assertEqual(env["FREI0R_PATH"], "$HERE/usr/lib/frei0r-1")
            self.assertNotIn("LADSPA_PATH", env)


@unittest.skipUnless(_SAMPLE and _sample_info() and _sample_info().has_interp, "needs a dynamic host program")
class TestAutoWrap(unittest.TestCase):
    def _appdir(self, td):
        appdir = Path(td)
        bindir = appdir / "usr/bin"
        bindir.mkdir(parents=True)
        (appdir / "app.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=App\nExec=env FOO=1 app %F\nIcon=app\n")
        for name in ("app", "melt-7", "ffprobe"):
            shutil.copy2(_SAMPLE, bindir / name)
        (bindir / "melt").symlink_to("melt-7")
        (bindir / "launcher").write_text("#!/bin/sh\nexec app\n")
        os.chmod(bindir / "launcher", 0o755)
        return appdir, bindir

    def test_wraps_helpers_but_not_the_entrypoint(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, bindir = self._appdir(td)
            wrapped = auto_wrap_path_bins(appdir, bundle_libc=True, extra_lib_dirs=[])
            self.assertEqual(sorted(wrapped), ["usr/bin/ffprobe", "usr/bin/melt-7"])
            self.assertTrue((bindir / "melt-7.bin").is_file())
            self.assertTrue((bindir / "melt-7").read_text().startswith("#!/bin/sh"))
            # The entrypoint stays ELF; the symlink and the script are left alone.
            self.assertEqual((bindir / "app").read_bytes()[:4], b"\x7fELF")
            self.assertTrue((bindir / "melt").is_symlink())
            self.assertFalse((bindir / "launcher.bin").exists())
            # Running it again changes nothing.
            self.assertEqual(auto_wrap_path_bins(appdir, bundle_libc=True, extra_lib_dirs=[]), [])

    def test_nothing_without_bundle_libc(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, bindir = self._appdir(td)
            self.assertEqual(auto_wrap_path_bins(appdir, bundle_libc=False), [])
            self.assertFalse((bindir / "ffprobe.bin").exists())

    def test_wrap_bins_symlink_wraps_its_target(self):
        with tempfile.TemporaryDirectory() as td:
            appdir, bindir = self._appdir(td)
            self.assertEqual(install_wrap_bins_shims(appdir, ["melt"], bundle_libc=True, extra_lib_dirs=[]), 1)
            self.assertTrue((bindir / "melt").is_symlink())
            self.assertTrue((bindir / "melt-7.bin").is_file())


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(_SAMPLE and _sample_info() and _sample_info().has_interp, "needs a dynamic host program")
class TestUnwrappedHelpersV1039(unittest.TestCase):
    def test_reports_named_helpers_as_warnings(self):
        from pydeb2ai.report import helpers_named_in_binaries, log_unwrapped_helpers, unwrapped_helpers
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            for rel in ("usr/bin/app", "usr/lib/x86_64-linux-gnu/app/mux", "usr/lib/udev/tool",
                        "usr/lib/x86_64-linux-gnu/libc.so.6"):
                (appdir / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(_SAMPLE, appdir / rel)
                os.chmod(appdir / rel, 0o755)
            # A non-executable .bin backup and a library naming the helper.
            shutil.copy(_SAMPLE, appdir / "usr/lib/x86_64-linux-gnu/app/old.bin")
            os.chmod(appdir / "usr/lib/x86_64-linux-gnu/app/old.bin", 0o644)
            (appdir / "usr/lib/x86_64-linux-gnu/libapp.so.1").write_bytes(
                Path(_SAMPLE).read_bytes() + b"\x00/usr/lib/x86_64-linux-gnu/app/mux\x00")
            helpers = unwrapped_helpers(appdir)
            self.assertEqual(helpers, ["usr/lib/udev/tool", "usr/lib/x86_64-linux-gnu/app/mux"])
            self.assertEqual(helpers_named_in_binaries(appdir, helpers), ["usr/lib/x86_64-linux-gnu/app/mux"])
            with self.assertLogs("pydeb2ai.report", level="INFO") as logs:
                log_unwrapped_helpers(appdir, helpers)
        warn = [m for m in logs.output if m.startswith("WARNING")]
        self.assertEqual(len(warn), 1)
        self.assertIn("app/mux", warn[0])
        self.assertNotIn("udev", warn[0])

    def test_binpatch_log_names_paths(self):
        from pydeb2ai.appdir import _describe_usr_strings
        self.assertEqual(
            _describe_usr_strings(b"\x00/usr/share/obs/libobs/\x00/usr/lib/debug/.dwz/x\x00/usr/bin/env\x00"),
            "/usr/share/obs")
        self.assertEqual(_describe_usr_strings(b"nothing"), "no path strings")


class TestPythonAndLinkReportsV1042(unittest.TestCase):
    """v1.0.42: missing Python modules, links out of the bundle, quieter gst-ptp-helper."""

    def _appdir(self, td):
        root = Path(td)
        files = {
            "usr/lib/python3.14/os.py": "",
            "usr/lib/python3.14/lib-dynload/_zstd.cpython-314-x86_64-linux-gnu.so": "",
            "usr/lib/python3/dist-packages/numpy/__init__.py": "import yaml\n",
            "usr/lib/python3/dist-packages/fast.cpython-314-x86_64-linux-gnu.so": "",
            "usr/lib/blender/scripts/exp.py": "import numpy\nimport fast\nimport pyparsing\nfrom . import own\n",
            "usr/lib/blender/scripts/own.py": "def f():\n    import PIL\n    import numpy\n",
            "usr/lib/blender/scripts/tests/test_x.py": "import pytest\n",
        }
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return root

    def test_missing_python_modules(self):
        from pydeb2ai.report import missing_python_modules
        with tempfile.TemporaryDirectory() as td:
            always, optional = missing_python_modules(self._appdir(td))
        # yaml (imported inside numpy) and pytest (tests) are not the app's own imports.
        self.assertEqual(always, {"pyparsing": "usr/lib/blender/scripts/exp.py"})
        self.assertEqual(optional, {"PIL": "usr/lib/blender/scripts/own.py"})

    def test_no_bundled_python_no_report(self):
        from pydeb2ai.report import missing_python_modules
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/share/app").mkdir(parents=True)
            (root / "usr/share/app/x.py").write_text("import numpy\n")
            self.assertEqual(missing_python_modules(root), ({}, {}))

    @unittest.skipUnless(_SAMPLE, "needs a host ELF program")
    def test_log_missing_python_modules(self):
        from pydeb2ai.report import log_missing_python_modules
        with tempfile.TemporaryDirectory() as td:
            root = self._appdir(td)
            (root / "usr/lib/blender/scripts/exp.py").write_text(
                "import numpy\nimport scribus\nimport pyparsing as pp\nimport bl_math\n"
                '"""Docstring prose: import it into the drawing."""\n')
            # Blender builds bl_math into its own executable.
            (root / "usr/bin").mkdir()
            (root / "usr/bin/blender").write_bytes(Path(_SAMPLE).read_bytes() + b"\x00bl_math\x00")
            with self.assertLogs("pydeb2ai.report", level="INFO") as cm:
                log_missing_python_modules(root, {"python3-pyparsing", "python3-pil"})
        warnings = [m for m in cm.output if m.startswith("WARNING")]
        self.assertEqual(len(warnings), 1, cm.output)
        self.assertIn("python3-pyparsing (pyparsing, imported by usr/lib/blender/scripts/exp.py)", warnings[0])
        text = "\n".join(cm.output)
        self.assertIn("no package provides them: scribus", text)
        self.assertIn("optionally are not bundled: python3-pil (usr/lib/blender/scripts/own.py)", text)
        self.assertNotIn("bl_math", text)
        self.assertNotIn(" it ", text)

    def test_outside_links(self):
        from pydeb2ai.report import outside_links
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/lib/ssl").mkdir(parents=True)
            (root / "usr/lib/ssl/certs").symlink_to("/etc/ssl/certs")
            (root / "usr/lib/ssl/rel").symlink_to("certs")
            self.assertEqual(outside_links(root), [("usr/lib/ssl/certs", "/etc/ssl/certs")])

    def test_gst_ptp_helper_is_info(self):
        from unittest import mock
        from pydeb2ai import report
        helpers = ["usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper",
                   "usr/lib/x86_64-linux-gnu/app/tool"]
        with mock.patch.object(report, "helpers_named_in_binaries", return_value=helpers):
            with self.assertLogs("pydeb2ai.report", level="INFO") as cm:
                report.log_unwrapped_helpers(Path("/nonexistent"), helpers)
        warning = [m for m in cm.output if m.startswith("WARNING")]
        self.assertEqual(len(warning), 1)
        self.assertIn("app/tool", warning[0])
        self.assertNotIn("gst-ptp-helper", warning[0])
        self.assertTrue(any(m.startswith("INFO") and "gst-ptp-helper" in m for m in cm.output))
