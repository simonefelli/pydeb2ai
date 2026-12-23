"""v1.0.60: bundled kioexec linked where KIO looks first, UTF-16 strings in the build reports."""
import os
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import link_kf_kioexec
from pydeb2ai.report import compiled_usr_paths, helpers_named_in_binaries, utf16_usr_strings

T = "x86_64-linux-gnu"
KF6 = f"/usr/lib/{T}/libexec/kf6"


def _elf(strings: bytes) -> bytes:
    """A file `read_elf_info` accepts (a minimal ELF64 header, no dynamic section) with `strings`."""
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2  # ELFCLASS64
    header[5] = 1  # little endian
    header[6] = 1
    return bytes(header) + b"\0" + strings + b"\0"


def _u16(text: str) -> bytes:
    """`text` as a NUL-terminated QStringLiteral (UTF-16LE)."""
    return text.encode("utf-16-le") + b"\0\0"


def _write(path: Path, data: bytes, mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)
    return path


class LinkKioexecTests(unittest.TestCase):
    def _make(self, root: Path, loader_in_lib: bool) -> Path:
        kioexec = _write(root / "usr/lib" / T / "libexec/kf6/kioexec", b"#!/bin/sh\n", 0o755)
        (root / "usr/bin").mkdir(parents=True)
        if loader_in_lib:
            # bundle_libc: lib64/ld-linux -> usr/lib/<triplet>/ld-linux (the real file).
            _write(root / "usr/lib" / T / "ld-linux-x86-64.so.2", _elf(b""), 0o755)
            (root / "lib64").mkdir()
            (root / "lib64/ld-linux-x86-64.so.2").symlink_to(f"../usr/lib/{T}/ld-linux-x86-64.so.2")
        return kioexec

    def test_links_into_bin_and_loader_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kioexec = self._make(root, loader_in_lib=True)
            linked = link_kf_kioexec(root)
            self.assertEqual(linked, ["usr/bin/kioexec", f"usr/lib/{T}/kioexec"])
            self.assertEqual(os.readlink(root / "usr/bin/kioexec"), f"../lib/{T}/libexec/kf6/kioexec")
            self.assertEqual(os.readlink(root / "usr/lib" / T / "kioexec"), "libexec/kf6/kioexec")
            self.assertEqual((root / "usr/bin/kioexec").resolve(), kioexec.resolve())
            # Idempotent.
            self.assertEqual(link_kf_kioexec(root), [])

    def test_native_and_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make(root, loader_in_lib=False)
            _write(root / "usr/bin/kioexec", b"own", 0o755)
            self.assertEqual(link_kf_kioexec(root), [])
            self.assertEqual((root / "usr/bin/kioexec").read_bytes(), b"own")

    def test_no_kioexec_no_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/lib" / T).mkdir(parents=True)
            self.assertEqual(link_kf_kioexec(root), [])
            self.assertFalse((root / "usr/bin").exists())


class Utf16ReportTests(unittest.TestCase):
    def test_utf16_usr_strings(self):
        data = b"ab" + _u16(KF6) + b"zz" + "/usr/share/locale".encode("utf-16-le") + b"\x01"
        self.assertEqual(utf16_usr_strings(data), [KF6.encode(), b"/usr/share/locale"])
        self.assertEqual(utf16_usr_strings(b"/usr/share/locale\0"), [])

    def test_compiled_usr_paths_sees_utf16(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/lib" / T / "qca-qt6").mkdir(parents=True)
            _write(root / "usr/lib" / T / "libqca-qt6.so.2", _elf(_u16(f"/usr/lib/{T}/qca-qt6")))
            found = compiled_usr_paths(root)
            self.assertEqual(found, {f"usr/lib/{T}/qca-qt6": [f"usr/lib/{T}/libqca-qt6.so.2"]})

    def test_kde_frameworks_libexec_left_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/lib" / T / "libexec/kf6").mkdir(parents=True)
            _write(root / "usr/lib" / T / "libKF6Purpose.so.6.32.0", _elf(_u16(KF6)))
            _write(root / "usr/bin/kded6.bin", _elf(_u16(KF6 + "/kconf_update")))
            self.assertEqual(compiled_usr_paths(root), {})
            # Any other file naming the dir keeps the line.
            _write(root / "usr/lib" / T / "libfoo.so.1", _elf(f"/usr/lib/{T}/libexec/foo".encode()))
            self.assertEqual(sorted(compiled_usr_paths(root)[f"usr/lib/{T}/libexec"]), [
                "usr/bin/kded6.bin", f"usr/lib/{T}/libKF6Purpose.so.6.32.0", f"usr/lib/{T}/libfoo.so.1"])

    def test_helper_named_in_utf16(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            helper = f"usr/lib/{T}/libexec/kf6/purposeprocess"
            _write(root / helper, _elf(b"x"), 0o755)
            _write(root / "usr/lib" / T / "libKF6Purpose.so.6", _elf(_u16("purposeprocess")))
            self.assertEqual(helpers_named_in_binaries(root, [helper]), [helper])


if __name__ == "__main__":
    unittest.main()
