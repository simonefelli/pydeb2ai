"""v1.0.56: .debs and APT indexes are downloaded several at a time."""
import contextlib
import hashlib
import io
import lzma
import random
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from pydeb2ai import apt as apt_mod
from pydeb2ai.apt import (
    DEFAULT_DOWNLOAD_JOBS,
    AptIndex,
    AptResolver,
    ChecksumMismatchError,
    SourceUnreachableError,
    parse_packages_text,
)
from pydeb2ai.cli import build_parser, main


def _payload(name):
    """Contents of the fake .deb of package `name`."""
    return f"deb of {name}".encode()


def _index_text(names, bad=()):
    """A Packages index where each package depends on the next one; `bad` get a wrong SHA256."""
    stanzas = []
    for i, name in enumerate(names):
        sha = hashlib.sha256(b"other" if name in bad else _payload(name)).hexdigest()
        dep = f"Depends: {names[i + 1]}\n" if i + 1 < len(names) else ""
        stanzas.append(
            f"Package: {name}\nVersion: 1.0-1\nFilename: pool/main/{name}_1.0-1_amd64.deb\n"
            f"{dep}Size: {len(_payload(name))}\nSHA256: {sha}\n"
        )
    return "\n".join(stanzas) + "\n"


class _FakeDownloads:
    """Stands in for download_file(): writes the payload after a short delay and records
    how many downloads ran at the same time."""

    def __init__(self, delay=0.02, fail=None):
        self.delay = delay
        self.fail = fail or {}
        self.lock = threading.Lock()
        self.running = 0
        self.max_running = 0
        self.calls = []

    def __call__(self, url, dest, timeout=120):
        """Write the fake .deb for `url` to `dest`."""
        name = Path(url).name.split("_", 1)[0]
        with self.lock:
            self.calls.append(name)
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        try:
            time.sleep(self.delay)
            left = self.fail.get(name, 0)
            if left:
                self.fail[name] = left - 1
                raise ConnectionResetError("reset by peer")
            Path(dest).write_bytes(_payload(name))
            return Path(dest)
        finally:
            with self.lock:
                self.running -= 1


NAMES = [f"pkg{i:02d}" for i in range(20)]


class TestParallelDebDownloads(unittest.TestCase):
    def _resolver(self, td, bad=(), dry_run=False):
        idx = AptIndex()
        idx.add_entries(parse_packages_text(_index_text(NAMES, bad), base_url="http://mirror.example/debian"))
        return AptResolver(idx, Path(td), excluded=set(), dry_run=dry_run)

    def test_resolving_queues_and_download_pending_fetches_all(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td)
            fake = _FakeDownloads()
            with mock.patch.object(apt_mod, "download_file", side_effect=fake):
                res.resolve_and_download(NAMES[0])
                self.assertEqual(fake.calls, [], "resolving must not download")
                self.assertEqual(len(res.pending), 20)
                with self.assertLogs("pydeb2ai.apt", level="INFO") as logs:
                    self.assertEqual(res.download_pending(jobs=4), 20)
            self.assertEqual(sorted(fake.calls), NAMES)
            self.assertGreater(fake.max_running, 1)
            self.assertLessEqual(fake.max_running, 4)
            # Order of the build's .debs is the resolution order, not the download order.
            self.assertEqual(res.active_debs, [f"{n}_1.0-1_amd64.deb" for n in NAMES])
            self.assertEqual(res.verified, 20)
            for name in NAMES:
                self.assertEqual((Path(td) / f"{name}_1.0-1_amd64.deb").read_bytes(), _payload(name))
            text = "\n".join(logs.output)
            self.assertIn("Downloading 20 .deb(s)", text)
            self.assertIn("4 at a time", text)
            self.assertIn("DOWNLOADED [20/20]", text)
            self.assertEqual(res.pending, [])
            # Nothing is left to do the second time.
            self.assertEqual(res.download_pending(), 0)

    def test_jobs_1_downloads_one_by_one_in_order(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td)
            fake = _FakeDownloads(delay=0)
            with mock.patch.object(apt_mod, "download_file", side_effect=fake):
                res.resolve_and_download(NAMES[0])
                res.download_pending(jobs=1)
            self.assertEqual(fake.calls, NAMES)
            self.assertEqual(fake.max_running, 1)

    def test_checksum_mismatch_stops_and_removes_file(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td, bad={"pkg03"})
            fake = _FakeDownloads(delay=0)
            with mock.patch.object(apt_mod, "download_file", side_effect=fake):
                res.resolve_and_download(NAMES[0])
                with self.assertRaises(ChecksumMismatchError) as ctx:
                    res.download_pending(jobs=1)
            self.assertIn("pkg03_1.0-1_amd64.deb", str(ctx.exception))
            self.assertFalse((Path(td) / "pkg03_1.0-1_amd64.deb").exists())
            # The queue stopped: later files were not started.
            self.assertEqual(fake.calls, NAMES[:4])

    def test_checksum_mismatch_stops_parallel_queue(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td, bad={"pkg01"})
            fake = _FakeDownloads(delay=0.02)
            with mock.patch.object(apt_mod, "download_file", side_effect=fake):
                res.resolve_and_download(NAMES[0])
                with self.assertRaises(ChecksumMismatchError):
                    res.download_pending(jobs=3)
            self.assertFalse((Path(td) / "pkg01_1.0-1_amd64.deb").exists())
            self.assertLess(len(fake.calls), 20)
            # No partial files are left behind.
            self.assertEqual(list(Path(td).glob("*.part")), [])

    def test_network_error_is_retried(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td)
            fake = _FakeDownloads(delay=0, fail={"pkg05": 2})
            with mock.patch.object(apt_mod, "download_file", side_effect=fake), \
                    mock.patch.object(apt_mod.time, "sleep"):
                res.resolve_and_download(NAMES[0])
                with self.assertLogs("pydeb2ai.apt", level="WARNING") as logs:
                    res.download_pending(jobs=3)
            self.assertEqual(fake.calls.count("pkg05"), 3)
            self.assertIn("trying again", "\n".join(logs.output))
            self.assertTrue((Path(td) / "pkg05_1.0-1_amd64.deb").is_file())

    def test_persistent_network_error_stops(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td)
            fake = _FakeDownloads(delay=0, fail={"pkg02": 99})
            with mock.patch.object(apt_mod, "download_file", side_effect=fake), \
                    mock.patch.object(apt_mod.time, "sleep"):
                res.resolve_and_download(NAMES[0])
                with self.assertLogs("pydeb2ai.apt", level="WARNING"):
                    with self.assertRaises(ConnectionResetError):
                        res.download_pending(jobs=2)
            self.assertEqual(fake.calls.count("pkg02"), 1 + apt_mod.DOWNLOAD_RETRIES)

    def test_cached_files_are_not_queued(self):
        with tempfile.TemporaryDirectory() as td:
            for name in NAMES[:15]:
                (Path(td) / f"{name}_1.0-1_amd64.deb").write_bytes(_payload(name))
            res = self._resolver(td)
            fake = _FakeDownloads(delay=0)
            with mock.patch.object(apt_mod, "download_file", side_effect=fake):
                res.resolve_and_download(NAMES[0])
                self.assertEqual(res.download_pending(), 5)
            self.assertEqual(sorted(fake.calls), NAMES[15:])
            self.assertEqual(res.verified, 20)

    def test_dry_run_queues_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            res = self._resolver(td, dry_run=True)
            with mock.patch.object(apt_mod, "download_file") as dl:
                res.resolve_and_download(NAMES[0])
                self.assertEqual(res.download_pending(), 0)
            dl.assert_not_called()
            self.assertEqual(len(res.active_debs), 20)

    def test_size_is_parsed(self):
        entry = parse_packages_text(_index_text(["abc"]))[0]
        self.assertEqual(entry.size, len(_payload("abc")))
        self.assertEqual(parse_packages_text("Package: x\nFilename: x.deb\nSize: n/a\n\n")[0].size, 0)


class TestParallelIndexes(unittest.TestCase):
    SOURCES = [
        "deb https://a.example/debian trixie main contrib non-free",
        "deb https://b.example/debian trixie-updates main contrib",
        "deb https://c.example/repo/ /",
    ]

    @staticmethod
    def _fake_get(missing=()):
        """A _http_get_bytes() answering with one package per index dir, after a random delay."""
        rnd = random.Random(7)

        def fake(url, timeout=60, errors=None):
            time.sleep(rnd.random() * 0.02)
            idx_dir = url.rsplit("/", 1)[0]
            if any(m in url for m in missing) or not url.endswith(".xz"):
                if errors is not None:
                    errors.append("HTTP Error 404: Not Found")
                return None
            # Same package and version everywhere: which entry wins depends on the order
            # the indexes were added in.
            stanza = f"Package: same\nVersion: 1\nFilename: pool/{abs(hash(idx_dir))}.deb\n\n"
            return lzma.compress(stanza.encode())
        return fake

    def _entries(self, jobs, missing=()):
        index = AptIndex()
        with mock.patch.object(apt_mod, "_http_get_bytes", side_effect=self._fake_get(missing)):
            total = index.update_from_sources(self.SOURCES, deb_arch="amd64", jobs=jobs)
        return index, total

    def test_parallel_result_matches_sequential(self):
        seq, total_seq = self._entries(1)
        par, total_par = self._entries(DEFAULT_DOWNLOAD_JOBS)
        self.assertEqual(total_seq, 6)
        self.assertEqual(total_par, 6)
        self.assertEqual([e.filename for e in seq.by_name["same"]], [e.filename for e in par.by_name["same"]])
        self.assertEqual(seq.select_best("same")[0].filename, par.select_best("same")[0].filename)

    def test_unreachable_source_still_stops_and_partial_still_warns(self):
        with self.assertRaises(SourceUnreachableError) as ctx:
            self._entries(4, missing=("b.example",))
        self.assertIn("b.example", str(ctx.exception))
        self.assertNotIn("a.example", str(ctx.exception))
        with self.assertLogs("pydeb2ai.apt", level="WARNING") as logs:
            _index, total = self._entries(4, missing=("non-free",))
        self.assertEqual(total, 5)
        self.assertIn("non-free", "\n".join(logs.output))


class TestJobsOption(unittest.TestCase):
    def test_default_and_override(self):
        self.assertEqual(build_parser().parse_args(["x.yml"]).jobs, DEFAULT_DOWNLOAD_JOBS)
        self.assertEqual(build_parser().parse_args(["-j", "1", "x.yml"]).jobs, 1)
        self.assertEqual(build_parser().parse_args(["--jobs", "12", "x.yml"]).jobs, 12)

    def test_zero_is_refused(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["--jobs", "0", "x.yml"])


if __name__ == "__main__":
    unittest.main()
