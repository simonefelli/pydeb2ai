"""v1.0.65: several recipes in one run with a summary table, and `--lint`."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from pydeb2ai import cli
from pydeb2ai.cli import _smoke_summary, build_parser, expand_recipe_args, main
from pydeb2ai.lint import lint_recipe, run_lint
from pydeb2ai.smoketest import SmokeResult
from pydeb2ai.x11 import WindowInfo

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SRC = "  sources:\n    - deb https://deb.debian.org/debian trixie main\n"


def _write(td: Path, name: str, text: str) -> Path:
    """Write a recipe file and return its path."""
    path = td / name
    path.write_text(text, encoding="utf-8")
    return path


class TestBatch(unittest.TestCase):
    def test_expand_recipe_args(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            for name in ("B.yml", "a.yaml", "notes.txt"):
                (tdp / name).write_text("app: x\n")
            got = expand_recipe_args([str(tdp), str(tdp / "B.yml"), "missing.yml"])
            self.assertEqual([p.name for p in got], ["B.yml", "a.yaml", "missing.yml"])

    def test_short_duration(self):
        from pydeb2ai.cli import _short_duration
        self.assertEqual([_short_duration(x) for x in (28.26, 71.5, 3725)], ["28.3s", "1m12s", "1h02m"])

    def test_parser_takes_several_recipes(self):
        self.assertEqual(build_parser().parse_args(["a.yml", "b.yml"]).recipe, ["a.yml", "b.yml"])
        self.assertEqual(build_parser().parse_args([]).recipe, [])

    def test_smoke_summary(self):
        self.assertEqual(_smoke_summary(None), "-")
        self.assertEqual(_smoke_summary(SmokeResult(skipped="x")), "skipped")
        win = WindowInfo(1, 800, 600, ("demo", "Demo"), "Demo", False)
        res = SmokeResult(still_running=True, window_checked=True, windows={(win.wm_class, "Demo"): win},
                          desktop_id="org.demo.Demo", startup_wm_class="Demo")
        self.assertEqual(_smoke_summary(res), "running, window matches")
        res.startup_wm_class = ""
        self.assertEqual(_smoke_summary(res), "running, window does not match")
        self.assertEqual(_smoke_summary(SmokeResult(exit_code=-11, fatal_lines=["x"])),
                         "killed (signal 11), loader errors")
        self.assertEqual(_smoke_summary(SmokeResult(still_running=True, window_checked=True)),
                         "running, no window")

    def test_run_batch_builds_each_and_summarises(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a = _write(tdp, "A.yml", "app: A\n")
            b = _write(tdp, "B.yml", "app: B\n")
            out = tdp / "A-1.0-x86_64.AppImage"
            out.write_bytes(b"x" * 2048)
            seen = []

            def fake_build(args):
                seen.append(args.recipe)
                cli._build_info.clear()
                if args.recipe.endswith("A.yml"):
                    cli._build_info.update(outputs=[out], warnings=2,
                                           smoke=SmokeResult(still_running=True))
                    return 0
                cli._build_info["error"] = "Recipe validation failed: boom"
                return 1

            buf = io.StringIO()
            with mock.patch.object(cli, "run_build", side_effect=fake_build), redirect_stdout(buf):
                rc = main([str(a), str(b), "--no-log"])
            self.assertEqual(rc, 1)
            self.assertEqual(seen, [str(a), str(b)])
            text = buf.getvalue()
            self.assertIn("Summary of 2 builds", text)
            self.assertIn("1 ok, 1 failed", text)
            row_a = next(line for line in text.splitlines() if line.strip().startswith("A.yml"))
            self.assertIn("ok", row_a)
            self.assertIn("2.0K", row_a)
            self.assertIn("running", row_a)
            self.assertIn("FAILED", text)
            self.assertIn("Recipe validation failed: boom", text)

    def test_batch_rejects_log_file_and_output_file(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            a, b = _write(tdp, "A.yml", "app: A\n"), _write(tdp, "B.yml", "app: B\n")
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                main([str(a), str(b), "--log", "x.log"])
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                main([str(a), str(b), "-o", str(tdp / "One.AppImage")])

    def test_single_recipe_still_calls_run_build_once(self):
        with tempfile.TemporaryDirectory() as td:
            a = _write(Path(td), "A.yml", "app: A\n")
            with mock.patch.object(cli, "run_build", return_value=0) as rb:
                self.assertEqual(main([str(a)]), 0)
            self.assertEqual(rb.call_args[0][0].recipe, str(a))


class TestLint(unittest.TestCase):
    def _lint(self, text: str, appdir_files=()):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            path = _write(tdp, "R.yml", text)
            for rel in appdir_files:
                (tdp / rel).mkdir(parents=True, exist_ok=True)
                (tdp / rel / "x").write_text("x")
            return lint_recipe(path, DATA, tdp)

    def test_clean_recipe(self):
        self.assertEqual(self._lint(f"app: demo\ningredients:\n  dist: trixie\n{SRC}  packages:\n    - demo\n"), [])

    def test_errors(self):
        self.assertEqual(self._lint("app: demo\nbogus: 1\n")[0].level, "error")
        f = self._lint("app: demo\ningredients:\n  dist: trixie\n  packages:\n    - demo\n")
        self.assertEqual((f[0].level, f[0].line), ("error", 3))

    def test_include_lists(self):
        f = self._lint(f"app: demo\ningredients:\n  dist: trixie\n{SRC}  include_debs:\n    - python3\n"
                       "    - libcairo2\n    - mesa-libgallium\ninclude_libs:\n    - libnotthere.so.1\n")
        by_level = {(x.level, x.message.split(":")[1].strip()) for x in f}
        self.assertIn(("warning", "python3"), by_level)
        self.assertIn(("info", "libcairo2"), by_level)
        self.assertIn(("info", "mesa-libgallium"), by_level)
        self.assertIn(("warning", "libnotthere.so.1"), by_level)
        noop = next(x for x in f if "python3" in x.message)
        self.assertEqual(noop.line, 7)

    def test_keys_and_script(self):
        text = (f"app: demo\nwrap_bins: [mpv]\nloader_in_bin: true\nunion: true\nsmoke_test: false\n"
                f"ingredients:\n  dist: trixie\n{SRC}  packages:\n    - demo=1.0-1\n"
                "script:\n  - rm -rf usr/share/doc usr/share/man\n  - sed -i 's|/usr|././|g' usr/bin/demo\n"
                "  - sed -i 's/^StartupWMClass=.*/StartupWMClass=Demo/' *.desktop\n")
        msgs = " | ".join(f"{x.level}:{x.message}" for x in self._lint(text))
        for part in ("warning:wrap_bins: does nothing", "warning:loader_in_bin", "warning:union: true",
                     "info:smoke_test: false", "info:demo=1.0-1 is pinned", "prune_docs: true does it",
                     "relocates /usr in usr/bin/demo", "startup_wm_class: does it"):
            self.assertIn(part, msgs)

    def test_env_against_last_build(self):
        text = (f"app: demo\nenv:\n  GEGL_PATH: \"$HERE/usr/lib/x86_64-linux-gnu/gegl-0.4\"\n"
                f"  BABL_PATH: \"$HERE/elsewhere\"\n  OTHER: 1\ningredients:\n  dist: trixie\n{SRC}")
        f = self._lint(text, ["demo/demo.AppDir/usr/lib/x86_64-linux-gnu/gegl-0.4",
                              "demo/demo.AppDir/usr/lib/x86_64-linux-gnu/babl-0.1"])
        self.assertEqual([(x.level, x.line) for x in f], [("warning", 3), ("info", 4)])
        self.assertIn("exactly what the build sets", f[0].message)
        self.assertIn("overrides the build's own value $HERE/usr/lib/x86_64-linux-gnu/babl-0.1", f[1].message)
        # Without an earlier build, one note for all recipes from run_lint().
        self.assertEqual([x.level for x in self._lint(text)], ["env-unchecked"])

    def test_run_lint_and_cli(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            good = _write(tdp, "Good.yml", f"app: good\nenv:\n  X: 1\ningredients:\n  dist: trixie\n{SRC}")
            bad = _write(tdp, "Bad.yml", "app: bad\nnope: 1\n")
            with self.assertLogs("pydeb2ai.lint", level="INFO") as cm:
                self.assertEqual(run_lint([good, bad], DATA, tdp), 1)
            text = "\n".join(cm.output)
            self.assertIn("Good.yml: nothing to report", text)
            self.assertIn("env: of 1 recipe(s) not compared", text)
            self.assertIn("2 recipe(s), 1 error(s)", text)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--lint", str(good)]), 0)
                self.assertEqual(main(["--lint", str(tdp)]), 1)

    def test_verified_recipes_have_no_lint_warnings(self):
        paths = sorted((ROOT / "verified_yml").glob("*/*.yml"))
        bad = [(p.name, f.message) for p in paths for f in lint_recipe(p, DATA, Path("/nonexistent"))
               if f.level in ("error", "warning")]
        self.assertEqual(bad, [])


class TestManifestRedaction(unittest.TestCase):
    def test_url_credentials_are_not_written(self):
        from pydeb2ai.apt import PackageEntry
        from pydeb2ai.manifest import build_manifest, redact
        self.assertEqual(redact("deb https://bob:s3cret@repo.example/debian x main"),
                         "deb https://***@repo.example/debian x main")
        self.assertEqual(redact("deb https://repo.example/a@b x main"), "deb https://repo.example/a@b x main")
        url = "https://bob:s3cret@repo.example/debian/pool/x_1_amd64.deb"
        data = build_manifest(
            tool_version="1", app="x", recipe_path=None, recipe_text=f"sources:\n  - deb {url} x main\n",
            arch="x86_64", deb_arch="amd64", dist="x", sources=[f"deb {url} x main"],
            entries={"x": PackageEntry(name="x", version="1", filename=url, sha256="a" * 64)},
            active_debs=[], pins={}, bundle_libc=False, app_version="1", host_os="")
        self.assertNotIn("s3cret", repr(data))


class TestTitles(unittest.TestCase):
    def test_compound_text_escapes_are_dropped(self):
        from pydeb2ai.x11 import _clean_title
        self.assertEqual(_clean_title(b"Diagram1.dia \x1b%G\xe2\x80\x94\x1b%@ Dia"), "Diagram1.dia \u2014 Dia")
        self.assertEqual(_clean_title("Caf\u00e9".encode()), "Caf\u00e9")


class TestPython39Fallbacks(unittest.TestCase):
    def test_stdlib_names_without_sys_attribute(self):
        from pydeb2ai import report
        with mock.patch.object(report.sys, "stdlib_module_names", None, create=True):
            names = report._stdlib_module_names()
        for name in ("os", "json", "email", "logging"):
            self.assertIn(name, names)
        self.assertNotIn("site-packages", names)


if __name__ == "__main__":
    unittest.main()
