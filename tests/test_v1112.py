"""v1.1.12: lessons from 30 hard Ubuntu resolute apps on a trixie host: Guile (GnuCash),
Debian's matplotlib (Pitivi, Graphs), Python data paths under usr/lib (Pitivi), Qt SQL
driver names in UTF-16 (Kaidan), GObject typelibs the app asks for (Graphs), libpeas
plugin loaders (Liferea) and R's home (RKWard)."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import relocate_matplotlib_data, relocate_r_home
from pydeb2ai.apprun import HOST_ENV_BASE_VARS, render_libc_apprun, render_native_apprun
from pydeb2ai.drafter import (
    gi_namespace_packages,
    inspect_extracted_deb,
    scan_gi_namespaces,
    typelib_dependencies,
)
from pydeb2ai.report import plugin_loader_lib_files


def _run_setup_part(appdir: Path, home: str, names) -> dict:
    """Run the native AppRun up to where it picks the program, then print `names`."""
    script = render_native_apprun()
    cut = script.rfind("\n", 0, script.index("BIN_NAME")) + 1
    head = script[:cut].replace('HERE="$(dirname "$(readlink -f "$0")")"', f"HERE='{appdir}'")
    probe = Path(home) / "probe.sh"
    probe.write_text(head + "".join(f'echo "{n}=${{{n}:-}}"\n' for n in names))
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "XDG_RUNTIME_DIR": home,
           "GUILE_LOAD_PATH": "/host/guile"}
    out = subprocess.run(["sh", str(probe)], capture_output=True, text=True, env=env, check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


class GuileAndMatplotlibAppRun(unittest.TestCase):
    NAMES = ("GUILE_LOAD_PATH", "GUILE_LOAD_COMPILED_PATH", "GUILE_SYSTEM_EXTENSIONS_PATH", "MATPLOTLIBRC")

    def test_blocks_in_both_appruns(self):
        for script in (render_native_apprun(), render_libc_apprun({})):
            self.assertIn("GUILE_LOAD_COMPILED_PATH", script)
            self.assertIn("MATPLOTLIBRC", script)
        for name in self.NAMES:
            self.assertIn(name, HOST_ENV_BASE_VARS)

    def test_guile_dirs_point_into_appdir(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "G.AppDir"
            lib = appdir / "usr/lib/x86_64-linux-gnu"
            (lib / "guile/3.0/ccache").mkdir(parents=True)
            (lib / "guile/3.0/site-ccache").mkdir()
            (lib / "guile/3.0/extensions").mkdir()
            (lib / "libguile-3.0.so.1").write_bytes(b"\x7fELF")
            (appdir / "usr/share/guile/3.0").mkdir(parents=True)
            (appdir / "usr/share/guile/site/3.0").mkdir(parents=True)
            res = _run_setup_part(appdir, td, self.NAMES)
        self.assertEqual(res["GUILE_LOAD_PATH"],
                         f"{appdir}/usr/share/guile/3.0:{appdir}/usr/share/guile/site/3.0:/host/guile")
        self.assertEqual(res["GUILE_LOAD_COMPILED_PATH"],
                         f"{lib}/guile/3.0/ccache:{lib}/guile/3.0/site-ccache")
        self.assertEqual(res["GUILE_SYSTEM_EXTENSIONS_PATH"], f"{lib}/guile/3.0/extensions")
        self.assertEqual(res["MATPLOTLIBRC"], "")

    def test_nothing_without_libguile(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "N.AppDir"
            (appdir / "usr/share/guile/3.0").mkdir(parents=True)
            (appdir / "usr/share/matplotlib/mpl-data").mkdir(parents=True)
            (appdir / "usr/share/matplotlib/mpl-data/matplotlibrc").write_text("#\n")
            res = _run_setup_part(appdir, td, self.NAMES)
        self.assertEqual(res["GUILE_LOAD_PATH"], "/host/guile")
        self.assertEqual(res["GUILE_LOAD_COMPILED_PATH"], "")
        self.assertEqual(res["MATPLOTLIBRC"], f"{appdir}/usr/share/matplotlib/mpl-data/matplotlibrc")


class MatplotlibData(unittest.TestCase):
    def test_get_data_path_found_from_module(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/share/matplotlib/mpl-data").mkdir(parents=True)
            mod = appdir / "usr/lib/python3/dist-packages/matplotlib"
            mod.mkdir(parents=True)
            (mod / "__init__.py").write_text(
                "import os\n"
                "def get_data_path():\n"
                "    if False:\n"
                "        return 'x'\n"
                "    else:\n"
                "        return '/usr/share/matplotlib/mpl-data'\n")
            self.assertEqual(relocate_matplotlib_data(appdir),
                             ["usr/lib/python3/dist-packages/matplotlib/__init__.py"])
            ns: dict = {"__file__": str(mod / "__init__.py")}
            exec((mod / "__init__.py").read_text(), ns)
            self.assertEqual(ns["get_data_path"](), str(appdir / "usr/share/matplotlib/mpl-data"))
            # Running again changes nothing.
            self.assertEqual(relocate_matplotlib_data(appdir), [])

    def test_no_bundled_data(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(relocate_matplotlib_data(Path(td)), [])


class RHome(unittest.TestCase):
    SCRIPT = ("#!/bin/bash\nR_HOME_DIR=/usr/lib/R\nif test \"${R_HOME_DIR}\" = \"/usr/lib/R\"; then :; fi\n"
              "R_HOME=\"${R_HOME_DIR}\"\nR_SHARE_DIR=/usr/share/R/share\nR_INCLUDE_DIR=/usr/share/R/include\n"
              "R_DOC_DIR=/usr/share/R/doc\necho \"$R_HOME|$R_SHARE_DIR|$R_DOC_DIR\"\n")

    def _appdir(self, td: str) -> Path:
        appdir = Path(td) / "R.AppDir"
        rbin = appdir / "usr/lib/R/bin"
        rbin.mkdir(parents=True)
        (rbin / "R").write_text(self.SCRIPT)
        (rbin / "R").chmod(0o755)
        (appdir / "usr/bin").mkdir(parents=True)
        (appdir / "usr/bin/R").write_text(self.SCRIPT)
        etc = appdir / "usr/lib/R/etc"
        etc.mkdir()
        (etc / "Renviron.ucf").write_text("R_PAPERSIZE=a4\n")
        for name in ("Renviron", "ldpaths", "Rprofile.site", "missing"):
            (etc / name).symlink_to(f"/etc/R/{name}")
        (appdir / "etc/R").mkdir(parents=True)
        (appdir / "etc/R/ldpaths").write_text(": ok\n")
        (appdir / "etc/R/Rprofile.site").write_text("# site\n")
        return appdir

    def test_relocated(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = self._appdir(td)
            changed = relocate_r_home(appdir)
            self.assertIn("usr/lib/R/bin/R", changed)
            self.assertIn("usr/bin/R", changed)
            self.assertEqual(os.readlink(appdir / "usr/bin/R"), "../lib/R/bin/R")
            etc = appdir / "usr/lib/R/etc"
            self.assertEqual((etc / "Renviron").read_text(), "R_PAPERSIZE=a4\n")
            self.assertEqual(os.readlink(etc / "ldpaths"), "../../../../etc/R/ldpaths")
            self.assertEqual(os.readlink(etc / "missing"), "/etc/R/missing")
            if Path("/bin/bash").exists():
                out = subprocess.run(["/bin/bash", str(appdir / "usr/bin/R")], capture_output=True,
                                     text=True, check=True).stdout.strip()
                home = str((appdir / "usr/lib/R").resolve())
                self.assertEqual(out, f"{home}|{home}/../../share/R/share|{home}/../../share/R/doc")

    def test_no_r(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(relocate_r_home(Path(td)), [])


class PythonPathsUnderUsrLib(unittest.TestCase):
    def test_private_module_dir_scanned(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mod = root / "usr/lib/x86_64-linux-gnu/pitivi/python/pitivi"
            mod.mkdir(parents=True)
            (mod / "configure.py").write_text("PKGDATADIR = '/usr/share/pitivi'\n")
            (root / "usr/share/pitivi/ui").mkdir(parents=True)
            found = inspect_extracted_deb(root, "pitivi").python_data_paths
        self.assertEqual(found, {"usr/lib/x86_64-linux-gnu/pitivi/python/pitivi/configure.py":
                                 ["/usr/share/pitivi"]})


class QtSqlUtf16(unittest.TestCase):
    def test_qstringliteral_driver(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/kaidan").write_bytes(
                b"\x7fELF" + b"\x00" * 16 + "QSQLITE".encode("utf-16-le") + b"\x00\x00"
                + "XQPSQL".encode("utf-16-le") + b"\x00\x00")
            drivers = inspect_extracted_deb(root, "kaidan").qt_sql_drivers
        self.assertEqual(drivers, {"QSQLITE": "usr/bin/kaidan"})


class GiNamespaces(unittest.TestCase):
    @staticmethod
    def _typelib(deps: str) -> bytes:
        data = bytearray(b"GOBJ\nMETADATA\r\n\x1a" + b"\x00" * 100)
        offset = len(data)
        data[36:40] = offset.to_bytes(4, "little")
        return bytes(data) + deps.encode() + b"\x00"

    def test_typelib_header(self):
        self.assertEqual(typelib_dependencies(self._typelib("Adw-1|GObject-2.0|Gtk-4.0")),
                         ["Adw-1", "GObject-2.0", "Gtk-4.0"])
        self.assertEqual(typelib_dependencies(b"not a typelib"), [])

    def test_scan_scripts_modules_and_typelibs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/graphs").write_text(
                '#!/usr/bin/python3\nimport gi\ngi.require_version("Adw", "1")\n'
                'try:\n    gi.require_version("AyatanaAppIndicator3", "0.1")\nexcept ValueError:\n'
                '    gi.require_version("Adw", "1")\n')
            (root / "usr/share/app").mkdir(parents=True)
            (root / "usr/share/app/main.js").write_text("import Gtk from 'gi://Gtk?version=4.0';\n")
            gir = root / "usr/lib/x86_64-linux-gnu/girepository-1.0"
            gir.mkdir(parents=True)
            (gir / "Graphs-1.typelib").write_bytes(self._typelib("Adw-1|Shumate-1.0"))
            (gir / "Shumate-1.0.typelib").write_bytes(self._typelib("Gtk-4.0"))
            found, optional = scan_gi_namespaces(root)
        self.assertEqual(set(found), {"Adw-1", "Gtk-4.0"})
        self.assertEqual(optional, {"AyatanaAppIndicator3-0.1": "usr/bin/graphs"})
        self.assertEqual(found["Adw-1"], "usr/lib/x86_64-linux-gnu/girepository-1.0/Graphs-1.typelib")

    def test_package_names(self):
        self.assertEqual(gi_namespace_packages("Adw-1"), ["gir1.2-adw-1"])
        self.assertEqual(gi_namespace_packages("Gdk-4.0"), ["gir1.2-gtk-4.0", "gir1.2-gdk-4.0"])
        self.assertEqual(gi_namespace_packages("GstVideo-1.0")[0], "gir1.2-gst-plugins-base-1.0")
        self.assertEqual(gi_namespace_packages("GLib-2.0"), [])


class PluginLoaders(unittest.TestCase):
    def test_libpeas_with_bundled_loader(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            lib = appdir / "usr/lib/x86_64-linux-gnu"
            (lib / "libpeas-2/loaders").mkdir(parents=True)
            (lib / "libpeas-2.so.0.200.0").write_bytes(b"\x7fELF\x00/usr/lib/x86_64-linux-gnu\x00/usr/share\x00")
            (lib / "libpeas-2.so.0").symlink_to("libpeas-2.so.0.200.0")
            self.assertEqual(plugin_loader_lib_files(appdir), {})  # no loader in the dir yet
            (lib / "libpeas-2/loaders/libpythonloader.so").write_bytes(b"\x7fELF")
            self.assertEqual(plugin_loader_lib_files(appdir),
                             {"usr/lib/x86_64-linux-gnu/libpeas-2.so.0.200.0":
                              ["usr/lib/x86_64-linux-gnu/libpeas-2/loaders"]})


if __name__ == "__main__":
    unittest.main()
