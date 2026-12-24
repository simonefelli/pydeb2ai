"""v1.1.3: the seven trixie apps (GParted, GSmartControl, HandBrake, SimpleScreenRecorder,
Stellarium, Tux Paint, Wesnoth) from plain drafts."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai import lists
from pydeb2ai.appdir import (
    ROOT_LAUNCHER_NAME,
    clean_exec_value,
    install_root_launcher,
    normalize_and_validate_desktop,
    relativize_bundled_links,
    render_root_launcher,
)
from pydeb2ai.apprun import render_native_apprun
from pydeb2ai.drafter import _root_program_of, inspect_extracted_deb
from pydeb2ai.recipe import load_recipe_file, load_recipe_text
from pydeb2ai.report import auto_relocation_files, host_library_report

ROOT = Path(__file__).resolve().parent.parent
T = "x86_64-linux-gnu"


def _touch(path: Path, data: bytes = b"", mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    return path


def _elf(strings: bytes = b"") -> bytes:
    """A minimal ELF64 header (no dynamic section) followed by `strings`."""
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2
    header[5] = 1
    header[6] = 1
    return bytes(header) + b"\0" + strings + b"\0"


class TestCleanExec(unittest.TestCase):
    def test_quoted_program(self):
        # GSmartControl 2.0: Exec="/usr/bin/gsmartcontrol-root" became `gsmartcontrol-root"`.
        self.assertEqual(clean_exec_value('"/usr/bin/gsmartcontrol-root"'), "gsmartcontrol-root")
        self.assertEqual(clean_exec_value('"/usr/bin/foo" --x %F'), "foo --x %F")

    def test_sh_c_wrapper_is_unwrapped(self):
        # Wesnoth 1.18's two Exec= lines.
        self.assertEqual(clean_exec_value('sh -c "wesnoth-1.18 >/dev/null 2>&1"'), "wesnoth-1.18")
        self.assertEqual(clean_exec_value('sh -c "wesnoth-1.18 -e  >/dev/null 2>&1"'), "wesnoth-1.18 -e")
        self.assertEqual(clean_exec_value('/bin/bash -c "foo --bar &>/dev/null"'), "foo --bar")

    def test_shell_commands_are_kept(self):
        for value in ('sh -c "a | b"', 'sh -c "cd x; y"', 'sh -c "$HOME/x"', '"/opt/My App/x" %u'):
            self.assertEqual(clean_exec_value(value), value)

    def test_plain_values_unchanged(self):
        self.assertEqual(clean_exec_value("/usr/bin/foo --arg %F"), "foo --arg %F")
        self.assertEqual(clean_exec_value("env GDK_BACKEND=x11 audacity %F"), "env GDK_BACKEND=x11 audacity %F")
        self.assertEqual(clean_exec_value("ghb %f"), "ghb %f")

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate not installed")
    def test_desktop_file_passes_after_clean_up(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            (app / "gsmartcontrol.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=GSmartControl\n"
                'Exec="/usr/bin/gsmartcontrol-root"\nIcon=gsmartcontrol\nCategories=System;\n',
                encoding="utf-8")
            desktop = normalize_and_validate_desktop(app)
            self.assertIn("Exec=gsmartcontrol-root\n", desktop.read_text(encoding="utf-8"))
            res = subprocess.run(["desktop-file-validate", str(desktop)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)


class TestNativeAppRunGames(unittest.TestCase):
    def test_path_has_usr_games(self):
        script = render_native_apprun({"FOO": "1"})
        self.assertIn('export PATH="$HERE/usr/bin:$HERE/usr/sbin:$HERE/usr/games:$PATH"', script)


class TestRelativizeLinks(unittest.TestCase):
    def test_bundled_targets_become_relative(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/share/fonts/truetype/lato/Lato-Black.ttf", b"font")
            link = app / "usr/share/games/wesnoth/1.18/fonts/Lato-Black.ttf"
            link.parent.mkdir(parents=True)
            link.symlink_to("/usr/share/fonts/truetype/lato/Lato-Black.ttf")
            host = app / "usr/lib/ssl/certs"
            host.parent.mkdir(parents=True)
            host.symlink_to("/etc/ssl/certs")
            missing = app / "usr/share/games/wesnoth/1.18/fonts/Missing.ttf"
            missing.symlink_to("/usr/share/fonts/truetype/none/Missing.ttf")

            changed = relativize_bundled_links(app)

            self.assertEqual(changed, ["usr/share/games/wesnoth/1.18/fonts/Lato-Black.ttf"])
            self.assertFalse(os.readlink(link).startswith("/"))
            self.assertEqual(link.read_bytes(), b"font")
            self.assertEqual(os.readlink(host), "/etc/ssl/certs")
            self.assertEqual(os.readlink(missing), "/usr/share/fonts/truetype/none/Missing.ttf")


class TestRootLauncher(unittest.TestCase):
    def test_script_is_valid_sh(self):
        script = render_root_launcher("usr/libexec/gpartedbin")
        res = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn('PROG="$HERE/usr/libexec/gpartedbin"', script)
        self.assertIn('--appimage-extract-and-run', script)
        self.assertIn("pkexec --disable-internal-agent env", script)

    def test_install_rewrites_exec_and_runs_as_user_on_request(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / "usr/libexec/gpartedbin", b'#!/bin/sh\necho "ran $*"\n', 0o755)
            desktop = app / "gparted.desktop"
            desktop.write_text("[Desktop Entry]\nName=GParted\nExec=gparted %f\n", encoding="utf-8")
            self.assertTrue(install_root_launcher(app, desktop, "usr/libexec/gpartedbin"))
            self.assertIn(f"Exec={ROOT_LAUNCHER_NAME} %f\n", desktop.read_text(encoding="utf-8"))
            launcher = app / "usr/bin" / ROOT_LAUNCHER_NAME
            self.assertTrue(os.access(launcher, os.X_OK))
            env = dict(os.environ, PYDEB2AI_ROOT_LAUNCHER_AS_USER="1")
            out = subprocess.run([str(launcher), "/dev/sdz"], env=env, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "ran /dev/sdz")

    def test_missing_program_is_an_error(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            desktop = app / "x.desktop"
            desktop.write_text("[Desktop Entry]\nExec=x\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                install_root_launcher(app, desktop, "usr/sbin/nothere")

    def test_recipe_keys(self):
        recipe = load_recipe_text("app: gparted\nroot_launcher: /usr/libexec/gpartedbin\n"
                                  "auto_binpatch_files: false\n")
        self.assertEqual(recipe.root_launcher, "usr/libexec/gpartedbin")
        self.assertFalse(recipe.auto_binpatch_files)
        self.assertTrue(load_recipe_text("app: x\n").auto_binpatch_files)


class TestDraftRootProgram(unittest.TestCase):
    def _pkg(self, td, script_name, script, prog):
        root = Path(td)
        _touch(root / "usr/sbin" / script_name, script.encode(), 0o755)
        _touch(root / prog, _elf(b"/usr/share\0/usr/share/locale\0"), 0o755)
        return root

    def test_gparted_launcher(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._pkg(td, "gparted",
                             "#!/bin/sh\nBASE_CMD=\"/usr/libexec/gpartedbin $*\"\n"
                             "pkexec --disable-internal-agent '/usr/sbin/gparted' \"$@\"\n",
                             "usr/libexec/gpartedbin")
            self.assertEqual(_root_program_of(root, "gparted %f"), "usr/libexec/gpartedbin")

    def test_gsmartcontrol_launcher_found_through_desktop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/gsmartcontrol-root",
                   b'#!/bin/bash\nEXEC_BIN="/usr/sbin/gsmartcontrol";\ngnome_sus="pkexec su-to-root"\n', 0o755)
            _touch(root / "usr/sbin/gsmartcontrol", _elf(b"/usr/share\0/usr/share/locale\0"), 0o755)
            _touch(root / "usr/share/applications/gsmartcontrol.desktop",
                   b'[Desktop Entry]\nExec="/usr/bin/gsmartcontrol-root"\nIcon=gsmartcontrol\n')
            insp = inspect_extracted_deb(root, "gsmartcontrol")
            self.assertEqual(insp.root_program, "usr/sbin/gsmartcontrol")
            # The bare "/usr/share" it joins its name to makes it a binpatch_files target.
            self.assertIn("usr/sbin/gsmartcontrol", insp.hardcoded_usr_paths)
            self.assertIn("/usr/share", insp.usr_strings["usr/sbin/gsmartcontrol"])

    def test_no_su_no_root_program(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._pkg(td, "tool", "#!/bin/sh\nexec /usr/libexec/toolbin \"$@\"\n", "usr/libexec/toolbin")
            self.assertEqual(_root_program_of(root, "tool"), "")


class TestDraftRelocationTargets(unittest.TestCase):
    def test_locale_only_files_are_not_relocated(self):
        # HandBrake's ghb only names /usr/share/locale: relocating it made AppDir/usr the
        # default "Save As" folder.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/ghb", _elf(b"/usr/share/locale\0/usr/share/doc/x\0"), 0o755)
            _touch(root / "usr/games/wesnoth-1.18", _elf(b"/usr/share/games\0"), 0o755)
            insp = inspect_extracted_deb(root, "x")
            self.assertNotIn("usr/bin/ghb", insp.hardcoded_usr_paths)
            # usr/games is scanned too (v1.1.3).
            self.assertIn("usr/games/wesnoth-1.18", insp.hardcoded_usr_paths)


class TestAutoRelocation(unittest.TestCase):
    def test_only_safe_files_for_dirs_the_host_lacks(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "app"
            host = Path(td) / "host"
            (host / "usr/share/zoneinfo").mkdir(parents=True)
            (host / f"usr/lib/{T}/vdpau").mkdir(parents=True)
            (app / "usr/share/indi").mkdir(parents=True)
            (app / "usr/share/libinput").mkdir(parents=True)
            (app / f"usr/lib/{T}/vdpau").mkdir(parents=True)
            _touch(app / f"usr/lib/{T}/libindiclient.so.1", _elf(b"/usr/share/indi\0/usr/lib/indi\0"))
            _touch(app / f"usr/lib/{T}/libtz.so.1", _elf(b"/usr/share/libinput\0/usr/share/zoneinfo\0"))
            _touch(app / f"usr/lib/{T}/libvdpau.so.1", _elf(f"/usr/lib/{T}/vdpau\0".encode()))
            found = {
                "usr/share/indi": [f"usr/lib/{T}/libindiclient.so.1"],
                "usr/share/libinput": [f"usr/lib/{T}/libtz.so.1"],
                f"usr/lib/{T}/vdpau": [f"usr/lib/{T}/libvdpau.so.1"],
            }
            out = auto_relocation_files(app, found, host_root=host)
            # libindiclient: /usr/share/indi bundled, /usr/lib/indi on neither side.
            self.assertEqual(out, {f"usr/lib/{T}/libindiclient.so.1": ["usr/share/indi"]})


class TestEpoxyNeedsGles(unittest.TestCase):
    def test_libepoxy_counts_gl_libraries_as_needed(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            _touch(app / f"usr/lib/{T}/libepoxy.so.0", _elf())
            report = host_library_report(app, {"libEGL.so.1", "libGL.so.1", "libGLESv2.so.2"},
                                         package_names={"libgles2", "libegl1", "libgl1"})
            self.assertEqual(report.host_provided.get("libGLESv2.so.2"), "libgles2")
            self.assertIn("libEGL.so.1", report.host_provided)


class TestNvidiaLeftToHost(unittest.TestCase):
    def test_lists(self):
        self.assertIn("libcuda1", lists.host_only_debs())
        self.assertIn("libcuda.so.1", lists.host_only_libs())
        text = (ROOT / "data/excludelist").read_text(encoding="utf-8")
        for soname in ("libcuda.so.1", "libnvidia-encode.so.1"):
            self.assertIn(f"\n{soname}\n", text)


class TestRecipes(unittest.TestCase):
    def test_seven_recipes(self):
        expected = {
            "Gparted": ("gparted", "GParted"),
            "Gsmartcontrol": ("gsmartcontrol", "Gsmartcontrol"),
            "Handbrake": ("handbrake", "fr.handbrake.ghb"),
            "Simplescreenrecorder": ("simplescreenrecorder", "SimpleScreenRecorder"),
            "Stellarium": ("stellarium", "stellarium"),
            "Tuxpaint": ("tuxpaint", "TuxPaint.TuxPaint"),
            "Wesnoth": ("wesnoth", "wesnoth-1.18"),
        }
        for name, (app, wm) in expected.items():
            recipe = load_recipe_file(ROOT / "verified_yml/trixy_on_trixy" / f"{name}.yml")
            self.assertEqual(recipe.app, app)
            self.assertEqual(recipe.startup_wm_class, wm)
            self.assertFalse(recipe.binpatch, name)
            self.assertNotIn("libcuda1", recipe.ingredients.packages, name)
        self.assertEqual(load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Gparted.yml").root_launcher,
                         "usr/libexec/gpartedbin")
        self.assertEqual(load_recipe_file(ROOT / "verified_yml/trixy_on_trixy/Gsmartcontrol.yml").root_launcher,
                         "usr/sbin/gsmartcontrol")


if __name__ == "__main__":
    unittest.main()
