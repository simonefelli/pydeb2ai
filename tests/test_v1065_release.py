"""v1.0.65: signed APT indexes (InRelease signature with sqv/gpgv, Packages SHA256)."""
import hashlib
import lzma
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from pydeb2ai import apt as apt_mod
from pydeb2ai import release
from pydeb2ai.apt import AptIndex, read_index_dir
from pydeb2ai.cli import build_parser
from pydeb2ai.release import (
    ReleaseInfo,
    ReleaseVerificationError,
    dearmor,
    expected_index_sums,
    fetch_release,
    host_keyrings,
    parse_release,
    release_dir,
    signed_by,
    verify_inrelease,
)

PACKAGES = b"Package: demo\nVersion: 1.0-1\nFilename: pool/main/d/demo/demo_1.0-1_amd64.deb\nSHA256: aa\n\n"
BASE = "https://mirror.example/debian"


def _release_text(packages_xz: bytes, valid_until: str = "") -> str:
    """A Release file listing main/binary-amd64/Packages.xz."""
    vu = f"Valid-Until: {valid_until}\n" if valid_until else ""
    return (f"Origin: Test\nSuite: testing\nCodename: demo\n{vu}SHA256:\n"
            f" {hashlib.sha256(packages_xz).hexdigest()} {len(packages_xz)} main/binary-amd64/Packages.xz\n"
            f" {'0' * 64} 10 main/binary-amd64/Release\n")


class TestParsing(unittest.TestCase):
    def test_parse_release_and_sums(self):
        fields, sums = parse_release(_release_text(b"x", "Sat, 01 Jan 2000 00:00:00 UTC"))
        self.assertEqual(fields["Suite"], "testing")
        self.assertEqual(fields["Valid-Until"], "Sat, 01 Jan 2000 00:00:00 UTC")
        self.assertEqual(sums["main/binary-amd64/Packages.xz"], hashlib.sha256(b"x").hexdigest())

    def test_dirs_and_signed_by(self):
        self.assertEqual(release_dir(BASE + "/", "trixie"), BASE + "/dists/trixie")
        self.assertEqual(release_dir("https://flat.example/repo/", "/"), "https://flat.example/repo")
        self.assertEqual(signed_by("deb [arch=amd64 signed-by=/a.gpg,/b.asc] https://x y main"),
                         ["/a.gpg", "/b.asc"])
        self.assertEqual(signed_by("deb https://x y main"), [])

    def test_expected_sums(self):
        info = ReleaseInfo(url=f"{BASE}/dists/demo/InRelease", verified=True,
                           sha256={"main/binary-amd64/Packages.xz": "11", "contrib/binary-amd64/Packages": "22"})
        got = expected_index_sums(info, [f"{BASE}/dists/demo/main/binary-amd64", f"{BASE}/dists/demo/contrib/binary-amd64"])
        self.assertEqual(got, {f"{BASE}/dists/demo/main/binary-amd64/Packages.xz": "11",
                               f"{BASE}/dists/demo/contrib/binary-amd64/Packages": "22"})
        flat = ReleaseInfo(url="https://flat.example/repo/InRelease", verified=True, sha256={"Packages.gz": "33"})
        self.assertEqual(expected_index_sums(flat, ["https://flat.example/repo"]),
                         {"https://flat.example/repo/Packages.gz": "33"})

    def test_host_keyrings_skip_removed(self):
        with tempfile.TemporaryDirectory() as td:
            for name in ("debian-archive-keyring.gpg", "debian-archive-removed-keys.gpg", "x.asc"):
                (Path(td) / name).write_bytes(b"k")
            with mock.patch.object(release, "KEYRING_GLOBS", ((td, "*.gpg"), (td, "*.asc"))):
                self.assertEqual([p.name for p in host_keyrings()], ["debian-archive-keyring.gpg", "x.asc"])
            self.assertEqual(host_keyrings([str(Path(td) / "x.asc"), "/no/such.gpg"]), [Path(td) / "x.asc"])

    def test_no_verify_option(self):
        self.assertTrue(build_parser().parse_args(["r.yml", "--no-verify-release"]).no_verify_release)


class TestIndexChecksum(unittest.TestCase):
    def test_signed_sum_must_match(self):
        xz = lzma.compress(PACKAGES)
        idx = f"{BASE}/dists/demo/main/binary-amd64"
        urls = []

        def fake_get(url, timeout=60, errors=None):
            urls.append(url)
            return xz if url.endswith("Packages.xz") else None

        with mock.patch.object(apt_mod, "_http_get_bytes", fake_get):
            entries, _ = read_index_dir(idx, BASE + "/", {f"{idx}/Packages.xz": hashlib.sha256(xz).hexdigest()})
            self.assertEqual([e.name for e in entries], ["demo"])
            with self.assertRaises(ReleaseVerificationError):
                read_index_dir(idx, BASE + "/", {f"{idx}/Packages.xz": "0" * 64})
            # Only the file the signed list names is tried.
            urls.clear()
            entries, reason = read_index_dir(idx, BASE + "/", {f"{idx}/Packages.gz": "0" * 64})
            self.assertIsNone(entries)
            self.assertEqual(urls, [f"{idx}/Packages.gz"])


@unittest.skipUnless(shutil.which("gpg") and (shutil.which("gpgv") or shutil.which("sqv")),
                     "needs gpg and gpgv or sqv")
class TestSignatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._td.name)
        cls.keys = {}
        for name in ("archive", "other"):
            home = cls.tmp / name
            home.mkdir(mode=0o700)
            env = dict(os.environ, GNUPGHOME=str(home))
            subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                            "--quick-gen-key", f"{name} <{name}@example.invalid>", "ed25519", "sign", "never"],
                           env=env, check=True, capture_output=True)
            ring = cls.tmp / f"{name}.gpg"
            ring.write_bytes(subprocess.run(["gpg", "--export"], env=env, check=True, capture_output=True).stdout)
            asc = cls.tmp / f"{name}.asc"
            asc.write_bytes(subprocess.run(["gpg", "--export", "--armor"], env=env, check=True,
                                           capture_output=True).stdout)
            cls.keys[name] = (env, ring, asc)

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def _sign(self, text: str, who: str = "archive") -> bytes:
        env = self.keys[who][0]
        return subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                               "--clearsign"], input=text.encode(), env=env, check=True,
                              capture_output=True).stdout

    def _tools(self):
        return [(k, shutil.which(k)) for k in ("sqv", "gpgv") if shutil.which(k)]

    def test_dearmor_matches_binary_export(self):
        _env, ring, asc = self.keys["archive"]
        self.assertEqual(dearmor(asc.read_text()), ring.read_bytes())

    def test_good_bad_nokey_unsigned(self):
        text = _release_text(b"x")
        signed = self._sign(text)
        archive, other = self.keys["archive"][1], self.keys["other"][1]
        for kind, tool in self._tools():
            with self.subTest(kind=kind):
                status, out, key = verify_inrelease(signed, [other, archive], tool, kind)
                self.assertEqual(status, "good")
                self.assertIn("Suite: testing", out)
                self.assertTrue(key)
                # The armored key works too (gpgv gets it converted).
                self.assertEqual(verify_inrelease(signed, [self.keys["archive"][2]], tool, kind)[0], "good")
                tampered = signed.replace(b"Suite: testing", b"Suite: testinG")
                self.assertEqual(verify_inrelease(tampered, [archive], tool, kind)[0], "bad")
                self.assertEqual(verify_inrelease(signed, [other], tool, kind)[0], "nokey")
                self.assertEqual(verify_inrelease(text.encode(), [archive], tool, kind)[0], "unsigned")

    def test_fetch_release_and_update_from_sources(self):
        xz = lzma.compress(PACKAGES)
        good = self._sign(_release_text(xz))
        archive = self.keys["archive"][1]
        line = f"deb [signed-by={archive}] {BASE} demo main"
        served = {"InRelease": good, "Packages.xz": xz}

        def fake_get(url, timeout=60, errors=None):
            return served.get(url.rsplit("/", 1)[-1])

        info = fetch_release(line, BASE, "demo", fake_get)
        self.assertTrue(info.verified, info.reason)
        self.assertEqual(info.suite, "testing")
        with mock.patch.object(apt_mod, "_http_get_bytes", fake_get), \
             mock.patch.dict(os.environ, {"PYDEB2AI_NO_VERIFY_RELEASE": ""}):
            idx = AptIndex()
            with self.assertLogs("pydeb2ai.apt", level="INFO") as cm:
                self.assertEqual(idx.update_from_sources([line], "amd64"), 1)
            self.assertIn("InRelease signature OK for 1 of 1", "\n".join(cm.output))
            # A Packages file other than the signed one stops the build.
            served["Packages.xz"] = lzma.compress(PACKAGES + PACKAGES.replace(b"demo", b"evil"))
            with self.assertRaises(ReleaseVerificationError):
                AptIndex().update_from_sources([line], "amd64")
            # A tampered InRelease stops it too.
            served["InRelease"] = good.replace(b"Suite: testing", b"Suite: testinG")
            with self.assertRaises(ReleaseVerificationError):
                AptIndex().update_from_sources([line], "amd64")
            # verify=False reads the index as before.
            self.assertEqual(AptIndex().update_from_sources([line], "amd64", verify=False), 2)

    def test_not_verified_reasons(self):
        archive, other = self.keys["archive"][1], self.keys["other"][1]
        expired = self._sign(_release_text(b"x", "Sat, 01 Jan 2000 00:00:00 UTC"))
        info = fetch_release(f"deb [signed-by={archive}] {BASE} demo main", BASE, "demo", lambda u: expired,
                             now=datetime(2026, 12, 23, tzinfo=timezone.utc))
        self.assertFalse(info.verified)
        self.assertIn("Valid-Until", info.reason)
        info = fetch_release(f"deb [signed-by={other}] https://ppa.launchpadcontent.net/a/b/ubuntu x main",
                             "https://ppa.launchpadcontent.net/a/b/ubuntu", "x", lambda u: expired)
        self.assertIn("no key", info.reason)
        info = fetch_release(f"deb {BASE} demo main", BASE, "demo", lambda u: None)
        self.assertEqual(info.reason, "no InRelease file")
        with mock.patch.object(release, "find_verifier", return_value=("", "")):
            self.assertIn("neither sqv nor gpgv", fetch_release(f"deb {BASE} d main", BASE, "d", lambda u: b"").reason)
        with mock.patch.dict(os.environ, {"PYDEB2AI_NO_VERIFY_RELEASE": ""}), \
             mock.patch.object(apt_mod, "_http_get_bytes", lambda u, timeout=60, errors=None: None), \
             self.assertLogs("pydeb2ai.apt", level="INFO") as cm:
            with self.assertRaises(apt_mod.SourceUnreachableError):
                AptIndex().update_from_sources([f"deb {BASE} demo main"], "amd64")
        self.assertIn("Signed indexes: not verified, no InRelease file", "\n".join(cm.output))


if __name__ == "__main__":
    unittest.main()
