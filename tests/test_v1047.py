"""v1.0.47: auto-wrapping named helpers, .deb SHA256 checks, warning recap, optional plugins."""
import hashlib
import io
import logging
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai import apt as apt_mod
from pydeb2ai import cli
from pydeb2ai.apt import AptIndex, AptResolver, ChecksumMismatchError, parse_packages_text
from pydeb2ai.appdir import auto_wrap_named_helpers
from pydeb2ai.report import (
    ElfInfo,
    host_library_report,
    log_host_library_report,
    log_unwrapped_helpers,
    unwrapped_helpers,
)

_SAMPLE = next((p for p in ("/bin/ls", "/usr/bin/ls", "/bin/true", "/usr/bin/true") if os.path.isfile(p)), None)


@unittest.skipUnless(_SAMPLE, "needs a dynamic host program")
class TestAutoWrapNamedHelpers(unittest.TestCase):
    def _appdir(self, td):
        appdir = Path(td)
        for rel in ("usr/bin/app", "usr/lib/x86_64-linux-gnu/libexec/kf6/kioworker",
                    "usr/lib/udev/tool", "usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders"):
            (appdir / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(_SAMPLE, appdir / rel)
            os.chmod(appdir / rel, 0o755)
        # A library naming kioworker and the build-time pixbuf tool, but not the udev tool.
        (appdir / "usr/lib/x86_64-linux-gnu/libKF6KIOCore.so.6").write_bytes(
            Path(_SAMPLE).read_bytes()
            + b"\x00/usr/lib/x86_64-linux-gnu/libexec/kf6/kioworker\x00gdk-pixbuf-query-loaders\x00")
        return appdir

    def test_wraps_only_named_helpers(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            wrapped = auto_wrap_named_helpers(appdir, bundle_libc=True, extra_lib_dirs=[])
            self.assertEqual(wrapped, ["usr/lib/x86_64-linux-gnu/libexec/kf6/kioworker"])
            worker = appdir / "usr/lib/x86_64-linux-gnu/libexec/kf6/kioworker"
            self.assertTrue(worker.read_text().startswith("#!/bin/sh"))
            self.assertTrue(worker.with_name("kioworker.bin").is_file())
            # The unnamed udev tool and the build-time tool stay ELF.
            self.assertEqual((appdir / "usr/lib/udev/tool").read_bytes()[:4], b"\x7fELF")
            # Nothing named is left, so the report has no WARNING.
            with self.assertLogs("pydeb2ai.report", level="INFO") as logs:
                log_unwrapped_helpers(appdir, unwrapped_helpers(appdir), named_wrapped=True)
            self.assertFalse([m for m in logs.output if m.startswith("WARNING")])
            # A second run changes nothing.
            self.assertEqual(auto_wrap_named_helpers(appdir, bundle_libc=True, extra_lib_dirs=[]), [])

    def test_nothing_without_bundle_libc(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            self.assertEqual(auto_wrap_named_helpers(appdir, bundle_libc=False), [])
            self.assertFalse((appdir / "usr/lib/x86_64-linux-gnu/libexec/kf6/kioworker.bin").exists())


_GOOD = b"good deb contents"
_SHA = hashlib.sha256(_GOOD).hexdigest()
_INDEX = f"""Package: app
Version: 1.0-1
Filename: pool/main/a/app/app_1.0-1_amd64.deb
SHA256: {_SHA.upper()}

"""


def _fake_download(payload):
    def fake(url, dest, timeout=120):
        Path(dest).write_bytes(payload)
        return Path(dest)
    return fake


class TestDebChecksums(unittest.TestCase):
    def _resolver(self, td):
        idx = AptIndex()
        idx.add_entries(parse_packages_text(_INDEX, base_url="http://example.org/debian"))
        return AptResolver(idx, Path(td), excluded=set())

    def test_parses_sha256_lowercase(self):
        entry = parse_packages_text(_INDEX)[0]
        self.assertEqual(entry.sha256, _SHA)

    def test_good_download_is_counted(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td)
            with mock.patch.object(apt_mod, "download_file", side_effect=_fake_download(_GOOD)):
                res.resolve_and_download("app")
                res.download_pending()
            self.assertEqual(res.verified, 1)
            self.assertEqual(res.active_debs, ["app_1.0-1_amd64.deb"])

    def test_bad_download_stops_and_is_removed(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td)
            with mock.patch.object(apt_mod, "download_file", side_effect=_fake_download(b"tampered")):
                res.resolve_and_download("app")
                with self.assertRaises(ChecksumMismatchError):
                    res.download_pending()
            self.assertFalse((Path(td) / "app_1.0-1_amd64.deb").exists())

    def test_bad_cached_file_is_downloaded_again(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "app_1.0-1_amd64.deb").write_bytes(b"truncated")
            res = self._resolver(td)
            with mock.patch.object(apt_mod, "download_file", side_effect=_fake_download(_GOOD)) as dl:
                with self.assertLogs("pydeb2ai.apt", level="WARNING"):
                    res.resolve_and_download("app")
                res.download_pending()
            dl.assert_called_once()
            self.assertEqual((Path(td) / "app_1.0-1_amd64.deb").read_bytes(), _GOOD)

    def test_good_cached_file_is_not_downloaded(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "app_1.0-1_amd64.deb").write_bytes(_GOOD)
            res = self._resolver(td)
            with mock.patch.object(apt_mod, "download_file") as dl:
                res.resolve_and_download("app")
                self.assertEqual(res.download_pending(), 0)
            dl.assert_not_called()
            self.assertEqual(res.verified, 1)


class TestWarningRecap(unittest.TestCase):
    def tearDown(self):
        logger = logging.getLogger("pydeb2ai")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    def test_recap_repeats_warnings_shortened(self):
        cli._setup_logging(None, verbose=False, stream=io.StringIO())
        logging.getLogger("pydeb2ai.report").warning("first %s", "problem")
        logging.getLogger("pydeb2ai.apt").warning("x" * 400)
        with self.assertLogs("pydeb2ai", level="INFO") as logs:
            cli._log_warning_recap()
        text = "\n".join(logs.output)
        self.assertIn("Warnings  : 2", text)
        self.assertIn("- first problem", text)
        self.assertIn("...", text)
        self.assertNotIn("x" * 200, text)

    def test_recap_without_warnings(self):
        cli._setup_logging(None, verbose=False, stream=io.StringIO())
        with self.assertLogs("pydeb2ai", level="INFO") as logs:
            cli._log_warning_recap()
        self.assertIn("Warnings  : none", logs.output[0])


class TestOptionalPluginLibraries(unittest.TestCase):
    def test_caca_gl_plugin_is_info_only(self):
        files = [
            (Path("/a/usr/lib/x86_64-linux-gnu/caca/libgl_plugin.so.0.0.0"),
             ElfInfo(needed=["libGLU.so.1", "libglut.so.3"])),
            (Path("/a/usr/bin/app"), ElfInfo(has_interp=True, needed=["libreal.so.1"])),
        ]
        with mock.patch("pydeb2ai.report.iter_elf_files", return_value=files), \
                mock.patch.object(Path, "rglob", return_value=[]):
            report = host_library_report(Path("/a"), excluded_libs=set())
        self.assertEqual(sorted(report.optional_missing), ["libGLU.so.1", "libglut.so.3"])
        self.assertEqual(list(report.missing), ["libreal.so.1"])
        with self.assertLogs("pydeb2ai.report", level="INFO") as logs:
            log_host_library_report(report)
        warn = [m for m in logs.output if m.startswith("WARNING")]
        self.assertEqual(len(warn), 1)
        self.assertNotIn("libGLU", warn[0])

    def test_regular_file_needing_it_keeps_the_warning(self):
        files = [
            (Path("/a/usr/lib/x86_64-linux-gnu/caca/libgl_plugin.so.0"), ElfInfo(needed=["libGLU.so.1"])),
            (Path("/a/usr/bin/viewer"), ElfInfo(has_interp=True, needed=["libGLU.so.1"])),
        ]
        with mock.patch("pydeb2ai.report.iter_elf_files", return_value=files), \
                mock.patch.object(Path, "rglob", return_value=[]):
            report = host_library_report(Path("/a"), excluded_libs=set())
        self.assertEqual(report.missing, {"libGLU.so.1": "usr/bin/viewer"})
        self.assertEqual(report.optional_missing, {})


if __name__ == "__main__":
    unittest.main()
