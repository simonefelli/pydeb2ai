"""v1.1.21: Perl data paths, the browser fallback, window classes and AppImage-aware games."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pydeb2ai.appdir import (  # noqa: E402
    link_appdir_aware_game_data,
    perl_named_doc_dirs,
    prune_doc_dirs,
    relativize_bundled_links,
    relocate_perl_usr_literals,
)
from pydeb2ai.apprun import (  # noqa: E402
    HOST_ENV_BASE_VARS,
    _SH_SDL_WMCLASS,
    install_host_env_helpers,
    render_libc_apprun,
    render_sensible_browser_shim,
)
from pydeb2ai.drafter import desktop_app_id_for_wm_class, scan_gi_namespaces  # noqa: E402
from pydeb2ai.report import auto_relocation_files  # noqa: E402


def _touch(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


AMC_BASIC = '''package AMC::Basic;
# "/usr/share/amc/icons" in a comment
our %d = (
    icons => "/usr/share/amc/icons",
    doc   => "/usr/share/doc/amc",
    loc   => "/usr/share/locale",
    gone  => '/usr/share/nothere',
    ex    => '/usr/libexec/AMC/exec',
    elf   => "/usr/libexec/AMC/exec/prog",
    var   => "/usr/share/amc/$x",
    done  => ($ENV{APPDIR} // "") . "/usr/share/amc/icons",
);
my $m = m"/usr/share/amc/icons";
1;
__END__
"/usr/share/amc/icons"
'''


class PerlPaths(unittest.TestCase):
    """Auto Multiple Choice: `%install_dirs` names its help and icon dirs by /usr path."""

    def _appdir(self, root):
        app = Path(root)
        _touch(app / "usr/share/perl5/AMC/Basic.pm", AMC_BASIC)
        (app / "usr/share/amc/icons").mkdir(parents=True)
        (app / "usr/share/doc/amc/html").mkdir(parents=True)
        (app / "usr/share/doc/other").mkdir(parents=True)
        _touch(app / "usr/libexec/AMC/exec/prog", b"\x7fELF\x02\x01\x01" + b"\0" * 64, 0o755)
        _touch(app / "usr/share/perl/5.40/Core.pm", 'x "/usr/share/amc/icons";\n')
        return app

    def test_relocated(self):
        with tempfile.TemporaryDirectory() as d:
            app = self._appdir(d)
            self.assertEqual(relocate_perl_usr_literals(app), ["usr/share/perl5/AMC/Basic.pm"])
            text = (app / "usr/share/perl5/AMC/Basic.pm").read_text()
            self.assertIn('icons => (($ENV{APPDIR} // "") . "/usr/share/amc/icons"),', text)
            self.assertIn('doc   => (($ENV{APPDIR} // "") . "/usr/share/doc/amc"),', text)
            self.assertIn("ex    => (($ENV{APPDIR} // \"\") . '/usr/libexec/AMC/exec'),", text)
            # Shared dirs, missing paths, ELF programs, interpolation, regexes stay.
            for kept in ('loc   => "/usr/share/locale",', "gone  => '/usr/share/nothere',",
                         'elf   => "/usr/libexec/AMC/exec/prog",', 'var   => "/usr/share/amc/$x",',
                         'done  => ($ENV{APPDIR} // "") . "/usr/share/amc/icons",',
                         'my $m = m"/usr/share/amc/icons";', '# "/usr/share/amc/icons" in a comment'):
                self.assertIn(kept, text)
            self.assertTrue(text.endswith('__END__\n"/usr/share/amc/icons"\n'))
            # Perl's own modules are left alone.
            self.assertIn('x "/usr/share/amc/icons";', (app / "usr/share/perl/5.40/Core.pm").read_text())
            # Idempotent.
            self.assertEqual(relocate_perl_usr_literals(app), [])

    def test_compiles(self):
        if not shutil.which("perl"):
            self.skipTest("no perl")
        with tempfile.TemporaryDirectory() as d:
            app = self._appdir(d)
            relocate_perl_usr_literals(app)
            pm = app / "usr/share/perl5/AMC/Basic.pm"
            env = dict(os.environ, APPDIR="/X")
            out = subprocess.run(["perl", "-e", 'require $ARGV[0]; print $AMC::Basic::d{icons}', str(pm)],
                                 env=env, capture_output=True, text=True)
            self.assertEqual(out.stdout, "/X/usr/share/amc/icons", out.stderr)

    def test_prune_keeps_named_doc_dir(self):
        with tempfile.TemporaryDirectory() as d:
            app = self._appdir(d)
            self.assertEqual(perl_named_doc_dirs(app), ["amc"])
            prune_doc_dirs(app)
            self.assertTrue((app / "usr/share/doc/amc/html").is_dir())
            self.assertFalse((app / "usr/share/doc/other").exists())

    def test_prune_removes_all_without_perl(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            (app / "usr/share/doc/amc").mkdir(parents=True)
            prune_doc_dirs(app)
            self.assertFalse((app / "usr/share/doc").exists())


class SensibleBrowser(unittest.TestCase):
    """AMC's Help menu: "x-www-browser: not found" on a desktop with Firefox in the home dir."""

    def _appdir(self, root):
        app = Path(root)
        _touch(app / "usr/bin/sensible-browser", render_sensible_browser_shim(), 0o755)
        _touch(app / "usr/lib/pydeb2ai/host-run", '#!/bin/sh\nexec "$@"\n', 0o755)
        _touch(app / "usr/bin/xdg-open", '#!/bin/sh\necho "xdg-open $*"\n', 0o755)
        return app

    def test_syntax(self):
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as fh:
            fh.write(render_sensible_browser_shim())
        try:
            self.assertEqual(subprocess.run(["sh", "-n", fh.name]).returncode, 0)
        finally:
            os.unlink(fh.name)

    def test_browser_then_xdg_open(self):
        with tempfile.TemporaryDirectory() as d:
            app = self._appdir(d)
            prog = str(app / "usr/bin/sensible-browser")
            env = {k: v for k, v in os.environ.items() if k != "BROWSER"}
            out = subprocess.run([prog, "file:///a b"], env=env, capture_output=True, text=True)
            self.assertEqual(out.stdout, "xdg-open file:///a b\n")
            out = subprocess.run([prog, "u"], env=dict(env, BROWSER="echo browser"),
                                 capture_output=True, text=True)
            self.assertEqual(out.stdout, "browser u\n")
            out = subprocess.run([prog, "u"], env=dict(env, BROWSER="/nonexistent/firefox"),
                                 capture_output=True, text=True)
            self.assertEqual(out.stdout, "xdg-open u\n")

    def test_replaces_bundled_only(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            install_host_env_helpers(app)
            self.assertFalse((app / "usr/bin/sensible-browser").exists())
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            _touch(app / "usr/bin/sensible-browser", "#!/bin/sh\nexit 1\n", 0o755)
            install_host_env_helpers(app)
            self.assertIn("xdg-open", (app / "usr/bin/sensible-browser").read_text())


class WindowClasses(unittest.TestCase):
    """GNOME Notes shows `org.gnome.Notes`; SDL games under bundle_libc showed ld-linux."""

    def test_app_id(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _touch(root / "usr/share/applications/org.gnome.Notes.desktop",
                   "[Desktop Entry]\nName=Notes\nExec=bijiben %U\n")
            _touch(root / "usr/share/applications/kept.desktop",
                   "[Desktop Entry]\nExec=kept\nStartupWMClass=Kept\n")
            _touch(root / "usr/share/applications/plain.desktop", "[Desktop Entry]\nExec=plain\n")
            self.assertEqual(desktop_app_id_for_wm_class(
                root, ["usr/share/applications/org.gnome.Notes.desktop"], "bijiben"), "org.gnome.Notes")
            self.assertEqual(desktop_app_id_for_wm_class(
                root, ["usr/share/applications/kept.desktop"], "kept"), "")
            self.assertEqual(desktop_app_id_for_wm_class(
                root, ["usr/share/applications/plain.desktop"], "plain"), "")

    def test_sdl_snippet(self):
        text = render_libc_apprun()
        self.assertIn(_SH_SDL_WMCLASS, text)
        self.assertLess(text.index("TARGET_BIN=\"$HERE/$BIN_NAME\""), text.index(_SH_SDL_WMCLASS))
        for var in ("SDL_VIDEO_X11_WMCLASS", "SDL_APP_ID"):
            self.assertIn(var, HOST_ENV_BASE_VARS)
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            (app / "usr/lib/x86_64-linux-gnu").mkdir(parents=True)
            script = ('HERE="$1"; TARGET_BIN="$HERE/usr/games/freedroidRPG"\n' + _SH_SDL_WMCLASS
                      + 'echo "${SDL_VIDEO_X11_WMCLASS:-none}"\n')
            run = lambda: subprocess.run(["sh", "-c", script, "sh", str(app)],  # noqa: E731
                                         env={k: v for k, v in os.environ.items() if not k.startswith("SDL_")},
                                         capture_output=True, text=True).stdout
            self.assertEqual(run(), "none\n")
            _touch(app / "usr/lib/x86_64-linux-gnu/libSDL2-2.0.so.0", b"")
            self.assertEqual(run(), "freedroidRPG\n")
            _touch(app / "game.desktop", "[Desktop Entry]\nStartupWMClass=Game\n")
            self.assertEqual(run(), "Game\n")


class AppImageAwareGames(unittest.TestCase):
    """X-Moto and Mana put $APPDIR in front of their compiled-in /usr paths."""

    def test_not_auto_relocated(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            _touch(app / "usr/games/xmoto", b"\x7fELF" + b"\0APPDIR\0/usr/share/games\0", 0o755)
            _touch(app / "usr/games/other", b"\x7fELF" + b"\0/usr/share/games\0", 0o755)
            (app / "usr/share/games").mkdir(parents=True)
            found = {"usr/share/games": ["usr/games/xmoto", "usr/games/other"]}
            out = auto_relocation_files(app, found, host_root=app / "nohost")
            self.assertEqual(list(out), ["usr/games/other"])

    def test_games_data_link(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            (app / "usr/share/games/xmoto").mkdir(parents=True)
            _touch(app / "usr/games/xmoto", b"\x7fELF\0APPDIR\0", 0o755)
            self.assertEqual(link_appdir_aware_game_data(app), ["usr/share/xmoto"])
            self.assertEqual(os.readlink(app / "usr/share/xmoto"), "games/xmoto")
        with tempfile.TemporaryDirectory() as d:
            app = Path(d)
            (app / "usr/share/games/x").mkdir(parents=True)
            _touch(app / "usr/games/x", b"\x7fELF\0", 0o755)
            self.assertEqual(link_appdir_aware_game_data(app), [])


class EtcLinks(unittest.TestCase):
    """Filius: `config/filius.ini -> /etc/filius.ini` dangled on a host without Filius."""

    def test_etc_file_link(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / "AppDir"
            host = Path(d) / "host"
            _touch(app / "etc/filius.ini", "x")
            (app / "etc/ssl").mkdir(parents=True)
            _touch(host / "etc/hosts", "x")
            _touch(app / "etc/hosts", "x")
            (app / "usr/share/filius/config").mkdir(parents=True)
            (app / "usr/share/filius/config/filius.ini").symlink_to("/etc/filius.ini")
            (app / "usr/lib").mkdir(parents=True)
            (app / "usr/lib/ssl").symlink_to("/etc/ssl")
            (app / "usr/lib/hosts").symlink_to("/etc/hosts")
            changed = relativize_bundled_links(app, host_root=host)
            self.assertEqual(changed, ["usr/share/filius/config/filius.ini"])
            self.assertEqual(os.readlink(app / "usr/share/filius/config/filius.ini"),
                             "../../../../etc/filius.ini")
            self.assertEqual(os.readlink(app / "usr/lib/ssl"), "/etc/ssl")
            self.assertEqual(os.readlink(app / "usr/lib/hosts"), "/etc/hosts")


class PerlTypelibs(unittest.TestCase):
    """AMC: `Glib::Object::Introspection->setup(basename => 'Notify', version => '0.7')`."""

    def test_perl_setup_found(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _touch(root / "usr/share/perl5/AMC/Gui/Main.pm",
                   "use Glib::Object::Introspection;\nsub t {\n  eval {\n"
                   "    Glib::Object::Introspection->setup(\n      basename => 'Notify',\n"
                   "      version  => '0.7',\n      package  => 'Notify'\n    );\n  };\n}\n")
            found, optional = scan_gi_namespaces(root)
            self.assertEqual(found, {"Notify-0.7": "usr/share/perl5/AMC/Gui/Main.pm"})


if __name__ == "__main__":
    unittest.main()
