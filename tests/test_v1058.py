"""v1.0.58: the smoke test expects what host plugins and modules need from the host."""
import unittest
from unittest import mock

from pydeb2ai.report import ElfInfo
from pydeb2ai.smoketest import classify_host_libs

# path -> (DT_SONAME, DT_NEEDED): a Font Manager run on a desktop with fcitx5 and ibus.
_FILES = {
    "/usr/lib/x86_64-linux-gnu/gtk-4.0/4.0.0/immodules/libim-fcitx5.so": ("", ["libFcitx5GClient.so.2"]),
    "/usr/lib/x86_64-linux-gnu/libFcitx5GClient.so.5.1.3": ("libFcitx5GClient.so.2", ["libfcitx5utils.so.2"]),
    "/usr/lib/x86_64-linux-gnu/libfcitx5utils.so.2": ("libfcitx5utils.so.2", ["libc.so.6"]),
    "/usr/lib/x86_64-linux-gnu/gtk-4.0/4.0.0/immodules/libim-ibus.so": ("", ["libibus-1.0.so.5"]),
    "/usr/lib/x86_64-linux-gnu/libibus-1.0.so.5.0.532": ("libibus-1.0.so.5", []),
    "/usr/lib/x86_64-linux-gnu/libc.so.6": ("libc.so.6", []),
    # Loaded by bundled code with dlopen(), needed by no host file: still a gap.
    "/usr/lib/x86_64-linux-gnu/libcanberra.so.0.2.5": ("libcanberra.so.0", []),
}


def _classify(bundle_libc):
    """classify_host_libs on the made-up files, with no exclude lists."""
    def fake(path):
        soname, needed = _FILES[str(path)]
        return ElfInfo(needed=needed, soname=soname)

    with mock.patch("pydeb2ai.smoketest.read_elf_info", side_effect=fake):
        return classify_host_libs(_FILES, "/app/X.AppDir/", set(), set(), set(), bundle_libc=bundle_libc)


class TestHostModuleNeeds(unittest.TestCase):
    def test_module_needs_are_expected_modules_stay_info(self):
        unexpected, expected = _classify(bundle_libc=False)
        self.assertEqual(set(unexpected), {"libim-fcitx5.so", "libim-ibus.so", "libcanberra.so.0"})
        for name in ("libFcitx5GClient.so.2", "libfcitx5utils.so.2", "libibus-1.0.so.5", "libc.so.6"):
            self.assertIn(name, expected)

    def test_host_glibc_under_bundle_libc_stays_a_problem(self):
        unexpected, expected = _classify(bundle_libc=True)
        self.assertIn("libc.so.6", unexpected)
        self.assertIn("libFcitx5GClient.so.2", expected)


if __name__ == "__main__":
    unittest.main()
