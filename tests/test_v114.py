"""v1.1.4: lessons from Emacs, Wine, ImageMagick and Ptyxis (apps from the
Anylinux-AppImages list): libtool module files, the main .desktop file, Categories=,
bare /usr/libexec paths and helper scripts under usr/lib in --draft."""
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import (
    _is_plain_lib_dir,
    add_missing_categories,
    delete_blacklisted,
    normalize_and_validate_desktop,
)
from pydeb2ai.drafter import inspect_extracted_deb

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


def _desktop(name: str, exec_: str, extra: str = "") -> str:
    return (f"[Desktop Entry]\nType=Application\nName={name}\nExec={exec_}\nIcon=x\n"
            f"Categories=Utility;\n{extra}")


class TestLibtoolModules(unittest.TestCase):
    def test_plain_lib_dirs(self):
        for rel in ("usr/lib", f"usr/lib/{T}", "lib", f"lib/{T}", "usr/lib64"):
            self.assertTrue(_is_plain_lib_dir(rel), rel)
        for rel in (f"usr/lib/{T}/ImageMagick-7.1.1/modules-Q16/coders", "usr/lib/foo",
                    f"usr/lib/{T}/gphoto2", "usr/share/x"):
            self.assertFalse(_is_plain_lib_dir(rel), rel)

    def test_module_la_files_are_kept(self):
        # ImageMagick loads its coders through libltdl by their .la files; without them
        # it read no image format at all.
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            coders = app / f"usr/lib/{T}/ImageMagick-7.1.1/modules-Q16/coders"
            kept = _touch(coders / "png.la", b"dlname='png.so'\ninstalled=yes\nlibdir='/usr/lib/x'\n")
            _touch(coders / "png.so", _elf())
            dropped = _touch(app / f"usr/lib/{T}/libfoo.la", b"dlname='libfoo.so.1'\n")
            dropped2 = _touch(app / "usr/lib/libbar.la", b"x")
            excl = _touch(app.parent / f"{app.name}-excludelist", b"")
            try:
                delete_blacklisted(app, excl, False, [])
            finally:
                excl.unlink()
            self.assertTrue(kept.exists())
            # libltdl must open the bundled module, not the host's copy in libdir.
            self.assertIn(b"\ninstalled=no\n", kept.read_bytes())
            self.assertFalse(dropped.exists())
            self.assertFalse(dropped2.exists())


class TestMainDesktop(unittest.TestCase):
    def test_app_named_file_wins_over_alphabetical_first(self):
        # emacs-gtk: emacs-mail.desktop came first alphabetically and the AppImage
        # opened the mail composer.
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            apps = app / "usr/share/applications"
            apps.mkdir(parents=True)
            (apps / "emacs-mail.desktop").write_text(
                _desktop("Emacs (Mail)", "emacs -f message-mailto %u"), encoding="utf-8")
            (apps / "emacs.desktop").write_text(_desktop("Emacs", "emacs %F"), encoding="utf-8")
            (apps / "emacsclient.desktop").write_text(
                _desktop("Emacs (Client)", "emacsclient %F"), encoding="utf-8")
            desktop = normalize_and_validate_desktop(app, "emacs-gtk")
            self.assertEqual(desktop.name, "emacs.desktop")

    def test_reverse_dns_name_and_no_display(self):
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            apps = app / "usr/share/applications"
            apps.mkdir(parents=True)
            (apps / "a-helper.desktop").write_text(_desktop("H", "h"), encoding="utf-8")
            (apps / "org.gnome.Ptyxis.desktop").write_text(_desktop("P", "ptyxis"), encoding="utf-8")
            self.assertEqual(normalize_and_validate_desktop(app, "ptyxis").name,
                             "org.gnome.Ptyxis.desktop")
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            apps = app / "usr/share/applications"
            apps.mkdir(parents=True)
            (apps / "a-hidden.desktop").write_text(
                _desktop("Hidden", "x", "NoDisplay=true\n"), encoding="utf-8")
            (apps / "b-shown.desktop").write_text(_desktop("Shown", "y"), encoding="utf-8")
            self.assertEqual(normalize_and_validate_desktop(app, "other").name, "b-shown.desktop")

    def test_root_desktop_order_unchanged(self):
        # AppRun reads the first root .desktop file by name, so the root order stays.
        with tempfile.TemporaryDirectory() as td:
            app = Path(td)
            (app / "a.desktop").write_text(_desktop("A", "a"), encoding="utf-8")
            (app / "app.desktop").write_text(_desktop("App", "app"), encoding="utf-8")
            self.assertEqual(normalize_and_validate_desktop(app, "app").name, "a.desktop")


class TestMissingCategories(unittest.TestCase):
    def test_added_when_missing(self):
        # Wine's only .desktop file has no Categories= and appimagetool refused it.
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "wine.desktop"
            d.write_text("[Desktop Entry]\nType=Application\nName=Wine\nExec=wine start /unix %f\n"
                         "NoDisplay=true\n[Desktop Action x]\nName=X\nExec=y\n", encoding="utf-8")
            self.assertTrue(add_missing_categories(d))
            text = d.read_text(encoding="utf-8")
            self.assertIn("NoDisplay=true\nCategories=Utility;\n[Desktop Action x]", text)

    def test_kept_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "x.desktop"
            d.write_text(_desktop("X", "x"), encoding="utf-8")
            before = d.read_text(encoding="utf-8")
            self.assertFalse(add_missing_categories(d))
            self.assertEqual(d.read_text(encoding="utf-8"), before)


class TestDraftLibexecAndScripts(unittest.TestCase):
    def test_bare_usr_libexec_counts(self):
        # Ptyxis: g_build_filename("/usr/libexec", "ptyxis-agent").
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/ptyxis", _elf(b"/usr/libexec\0ptyxis-agent\0"), 0o755)
            _touch(root / "usr/libexec/ptyxis-agent", _elf(), 0o755)
            insp = inspect_extracted_deb(root, "ptyxis")
            self.assertIn("usr/bin/ptyxis", insp.hardcoded_usr_paths)
            self.assertIn("/usr/libexec", insp.usr_strings["usr/bin/ptyxis"])

    def test_bare_usr_libexec_needs_a_libexec_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/x", _elf(b"/usr/libexec\0"), 0o755)
            self.assertNotIn("usr/bin/x", inspect_extracted_deb(root, "x").hardcoded_usr_paths)

    def test_libexec_paths_only_for_shipped_helpers(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/bin/a", _elf(b"/usr/libexec/a-helper\0"), 0o755)
            _touch(root / "usr/bin/b", _elf(b"/usr/libexec/polkit-agent-helper-1\0"), 0o755)
            _touch(root / "usr/libexec/a-helper", _elf(), 0o755)
            insp = inspect_extracted_deb(root, "a")
            self.assertIn("usr/bin/a", insp.hardcoded_usr_paths)
            self.assertNotIn("usr/bin/b", insp.hardcoded_usr_paths)

    def test_helper_script_under_usr_lib(self):
        # Wine's usr/lib/wine/wineserver script runs /usr/lib/wine/wineserver64.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _touch(root / "usr/lib/wine/wineserver",
                   b"#!/bin/sh -e\nwineserver64=/usr/lib/wine/wineserver64\nx=/usr/share/nothere\n", 0o755)
            _touch(root / "usr/lib/wine/wineserver64", _elf(), 0o755)
            _touch(root / "usr/lib/python3/dist-packages/m/tool.py",
                   b"#!/usr/bin/python3\nD='/usr/lib/wine'\n", 0o755)
            _touch(root / "usr/lib/wine/notexec.sh", b"#!/bin/sh\n/usr/lib/wine/x\n", 0o644)
            insp = inspect_extracted_deb(root, "wine")
            self.assertIn("usr/lib/wine/wineserver", insp.hardcoded_usr_paths)
            self.assertEqual(insp.usr_strings["usr/lib/wine/wineserver"], ["/usr/lib/wine"])
            # v1.1.8: Python modules are rewritten in script: instead (python_data_paths).
            self.assertNotIn("usr/lib/python3/dist-packages/m/tool.py", insp.hardcoded_usr_paths)
            self.assertEqual(insp.python_data_paths,
                             {"usr/lib/python3/dist-packages/m/tool.py": ["/usr/lib/wine"]})
            self.assertNotIn("usr/lib/wine/notexec.sh", insp.hardcoded_usr_paths)


class TestEmacsRecipe(unittest.TestCase):
    def test_recipe(self):
        from pydeb2ai.recipe import load_recipe_file
        root = Path(__file__).resolve().parent.parent
        r = load_recipe_file(root / "verified_yml/trixy_on_trixy/Emacs.yml")
        self.assertEqual(r.app, "emacs-gtk")
        # Absolute paths through Emacs' own variables, not relocated relative ones.
        self.assertFalse(r.binpatch_files)
        self.assertFalse(r.binpatch)
        for var in ("EMACSLOADPATH", "EMACSDATA", "EMACSDOC", "EMACSPATH"):
            self.assertTrue(r.env[var].startswith("$HERE/usr/"), var)
        script = "\n".join(r.script)
        self.assertIn("usr/bin/emacs-gtk.pdmp", script)
        self.assertIn("native-comp-jit-compilation nil", script)
        self.assertEqual(r.startup_wm_class, "Emacs")


if __name__ == "__main__":
    unittest.main()
