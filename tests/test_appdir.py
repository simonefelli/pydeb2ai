import tempfile
import unittest
from pathlib import Path

from pydeb2ai.appdir import (
    delete_blacklisted,
    ensure_diricon,
    fix_desktop_file,
    normalize_permissions,
)
from pydeb2ai.packager import detect_glibc_needed, detect_version, extract_version_from_deb_name


class TestAppDir(unittest.TestCase):
    def test_fix_desktop_crlf_version_and_semicolons(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "pdfbooklet.desktop"
            d.write_bytes(
                b"[Desktop Entry]\r\nVersion=2.0\r\nX-AppImage-Version=2.0\r\n"
                b"Name=PDF-Booklet\r\nExec=/usr/bin/pdfbooklet %F\r\nCategories=Office;Graphics\r\n"
            )
            fix_desktop_file(d)
            content = d.read_bytes()
            self.assertNotIn(b"\r", content)
            self.assertNotIn(b"\nVersion=2.0", content)
            self.assertIn(b"X-AppImage-Version=2.0", content)
            self.assertIn(b"Categories=Office;Graphics;\n", content)

    def test_fix_desktop_preserves_valid_spec_version(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "app.desktop"
            d.write_text("[Desktop Entry]\nVersion=1.5\nType=Application\nName=App\nExec=/usr/bin/app\n")
            fix_desktop_file(d)
            self.assertIn("Version=1.5\n", d.read_text())

    def test_delete_blacklisted_respects_bundle_libc_and_include_libs(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "app.AppDir"
            libdir = appdir / "usr/lib/x86_64-linux-gnu"
            libdir.mkdir(parents=True)
            for name in ("libc.so.6", "libstdc++.so.6", "libX11.so.6"):
                (libdir / name).write_bytes(b"dummy")
            excl = Path(td) / "excludelist"
            excl.write_text("libc.so.6\nlibstdc++.so.6\nlibX11.so.6\n")

            delete_blacklisted(appdir, excl, bundle_libc=True, include_libs=["libstdc++.so.6"])
            self.assertTrue((libdir / "libc.so.6").exists())
            self.assertTrue((libdir / "libstdc++.so.6").exists())
            self.assertFalse((libdir / "libX11.so.6").exists())

    def test_version_and_diricon_selection(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            self.assertEqual(extract_version_from_deb_name("qgis_1%3a3.44.16+18trixie_amd64.deb"), "3.44.16+18trixie")
            ver = detect_version(work, "qgis", ["foo_1.0.deb", "qgis_3.44.16+18trixie_amd64.deb"])
            self.assertEqual(ver, "3.44.16+18trixie")

            appdir = work / "app.AppDir"
            (appdir / "usr/share/icons/hicolor/48x48/apps").mkdir(parents=True)
            (appdir / "usr/share/icons/hicolor/256x256/apps").mkdir(parents=True)
            (appdir / "usr/share/icons/hicolor/48x48/apps/myicon.png").write_bytes(b"small")
            (appdir / "usr/share/icons/hicolor/256x256/apps/myicon.png").write_bytes(b"large")
            desk = appdir / "app.desktop"
            desk.write_text("[Desktop Entry]\nIcon=myicon\n")
            ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "myicon.png").read_bytes(), b"large")

    def test_detect_glibc_needed_and_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "app.AppDir"
            priv = appdir / "etc/ssl/private"
            priv.mkdir(parents=True)
            priv.chmod(0o700)
            so = appdir / "usr/lib/libdemo.so.1"
            so.parent.mkdir(parents=True)
            so.write_bytes(b"\x7fELF...GLIBC_2.17...GLIBC_2.38...GLIBC_2.4...")
            self.assertEqual(detect_glibc_needed(appdir), "2.38")
            normalize_permissions(appdir)
            self.assertEqual(priv.stat().st_mode & 0o555, 0o555)

    def test_install_qtwebengine_libc_shim(self):
        import subprocess
        from pydeb2ai.appdir import install_qtwebengine_libc_shim

        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "app.AppDir"
            qwe = appdir / "usr/lib/qt6/libexec/QtWebEngineProcess"
            qwe.parent.mkdir(parents=True)
            qwe.write_bytes(b"\x7fELFdummy")

            # No-op when bundle_libc is False
            install_qtwebengine_libc_shim(appdir, bundle_libc=False)
            self.assertEqual(qwe.read_bytes(), b"\x7fELFdummy")
            self.assertFalse(qwe.with_name("QtWebEngineProcess.bin").exists())

            # Wraps when bundle_libc is True
            install_qtwebengine_libc_shim(appdir, bundle_libc=True)
            qwe_bin = qwe.with_name("QtWebEngineProcess.bin")
            self.assertTrue(qwe_bin.is_file())
            self.assertEqual(qwe_bin.read_bytes(), b"\x7fELFdummy")
            shim_text = qwe.read_text(encoding="utf-8")
            self.assertTrue(shim_text.startswith("#!/bin/sh\n"))
            self.assertIn('HERE="$SELF_DIR/../../../.."', shim_text)
            self.assertIn('QtWebEngineProcess.bin', shim_text)
            res = subprocess.run(["sh", "-n"], input=shim_text, text=True, capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)

            # Idempotent on second call
            install_qtwebengine_libc_shim(appdir, bundle_libc=True)
            self.assertEqual(qwe_bin.read_bytes(), b"\x7fELFdummy")



    def test_run_recipe_script_logs_output_on_failure(self):
        from pydeb2ai.appdir import run_recipe_script
        with tempfile.TemporaryDirectory() as td:
            with self.assertLogs("pydeb2ai.appdir", level="DEBUG") as cm:
                with self.assertRaises(RuntimeError):
                    run_recipe_script(["echo hello_before_fail", "nonexistent_cmd_xyz_123"], Path(td))
            joined = "\n".join(cm.output)
            self.assertIn("hello_before_fail", joined)
            self.assertIn("nonexistent_cmd_xyz_123", joined)


    def test_apply_binpatch_counts_modified_files(self):
        from pydeb2ai.appdir import apply_binpatch
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            bin_dir = appdir / "usr/bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "app").write_bytes(b"#!/usr/bin/env sh\necho /usr/share/app\n")
            (bin_dir / "plain").write_bytes(b"hello world\n")
            count = apply_binpatch(appdir)
            self.assertEqual(count, 1)
            patched = (bin_dir / "app").read_bytes()
            self.assertIn(b"#!/usr/bin/env sh", patched)
            self.assertIn(b"././/share/app", patched)



    def test_build_union_preload_falls_back_across_mirrors(self):
        from unittest.mock import patch
        from urllib.error import HTTPError
        from pydeb2ai.appdir import build_union_preload

        calls = []

        def fake_download(url, dest, timeout=120):
            calls.append(url)
            if len(calls) == 1:
                raise HTTPError(url, 404, "Not Found", {}, None)
            dest.write_text("/* SNAPPY */\n", encoding="utf-8")
            return dest

        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            with patch("pydeb2ai.appdir.download_file", side_effect=fake_download), \
                 patch("pydeb2ai.appdir.subprocess.run") as mock_run:
                build_union_preload(appdir)
            self.assertEqual(len(calls), 2)
            src = (appdir / "usr/src/libunionpreload.c").read_text(encoding="utf-8")
            self.assertIn("UNION", src)
            self.assertNotIn("SNAPPY", src)
            self.assertTrue(mock_run.called)



    def test_ensure_diricon_prefers_svg_over_small_png(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            small_dir = appdir / "usr/share/icons/hicolor/32x32/apps"
            svg_dir = appdir / "usr/share/icons/hicolor/scalable/apps"
            small_dir.mkdir(parents=True)
            svg_dir.mkdir(parents=True)
            (small_dir / "myicon.png").write_bytes(b"small32")
            (svg_dir / "myicon.svg").write_text("<svg/>", encoding="utf-8")
            desk = appdir / "app.desktop"
            desk.write_text("[Desktop Entry]\nIcon=myicon\n", encoding="utf-8")

            def fake_convert(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"svg256")
                return None

            with patch("pydeb2ai.appdir.shutil.which", return_value="/usr/bin/convert"), \
                 patch("pydeb2ai.appdir.subprocess.run", side_effect=fake_convert):
                ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "myicon.png").read_bytes(), b"svg256")

            # Fallback to small PNG when convert is unavailable
            (appdir / "myicon.png").unlink()
            with patch("pydeb2ai.appdir.shutil.which", return_value=None):
                ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "myicon.png").read_bytes(), b"small32")

    def test_delete_blacklisted_logs_noop_include_libs(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "app.AppDir"
            appdir.mkdir()
            excl = Path(td) / "excludelist"
            excl.write_text("libX11.so.6\nlibz.so.1\n", encoding="utf-8")
            with self.assertLogs("pydeb2ai.appdir", level="DEBUG") as cm:
                delete_blacklisted(appdir, excl, bundle_libc=False, include_libs=["libz.so.1", "libnotlisted.so.0"])
            self.assertTrue(any("no-op" in m and "libnotlisted.so.0" in m for m in cm.output))



    def test_ensure_diricon_svg_fallback_rsvg_and_direct_copy(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            svg_dir = appdir / "usr/share/icons/hicolor/scalable/apps"
            svg_dir.mkdir(parents=True)
            (svg_dir / "hardinfo2.svg").write_text("<svg/>", encoding="utf-8")
            desk = appdir / "hardinfo2.desktop"
            desk.write_text("[Desktop Entry]\nIcon=hardinfo2\n", encoding="utf-8")

            # Fallback to rsvg-convert when convert is absent
            def fake_rsvg(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"rsvg256")
                return None

            with patch("pydeb2ai.appdir.shutil.which", side_effect=lambda t: "/usr/bin/rsvg-convert" if t == "rsvg-convert" else None), \
                 patch("pydeb2ai.appdir.subprocess.run", side_effect=fake_rsvg):
                ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "hardinfo2.png").read_bytes(), b"rsvg256")

            # Direct SVG copy when neither convert nor rsvg-convert is installed
            (appdir / "hardinfo2.png").unlink()
            with patch("pydeb2ai.appdir.shutil.which", return_value=None):
                ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "hardinfo2.svg").read_text(encoding="utf-8"), "<svg/>")



    def test_copy_desktop_prefix_and_fallback_copies_to_root(self):
        from pydeb2ai.appdir import copy_desktop_files, normalize_and_validate_desktop
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            apps = appdir / "usr/share/applications"
            apps.mkdir(parents=True)
            (apps / "uget-gtk.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=uGet\nExec=uget-gtk %u\nIcon=uget-icon\nCategories=Network;\n",
                encoding="utf-8",
            )
            copy_desktop_files(appdir, "uget")
            self.assertTrue((appdir / "uget-gtk.desktop").is_file())

        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            apps = appdir / "usr/share/applications"
            apps.mkdir(parents=True)
            (apps / "custom-launcher.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=Custom\nExec=custom-bin %F\nIcon=custom\nCategories=Utility;\n",
                encoding="utf-8",
            )
            desktop = normalize_and_validate_desktop(appdir)
            self.assertEqual(desktop.parent, appdir)
            self.assertTrue((appdir / "custom-launcher.desktop").is_file())



    def test_flatten_aux_lib_dirs_preserves_gstreamer(self):
        from pydeb2ai.appdir import flatten_aux_lib_dirs
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            gst_dir = appdir / "usr/lib/x86_64-linux-gnu/gstreamer-1.0"
            pa_dir = appdir / "usr/lib/x86_64-linux-gnu/pulseaudio"
            gst_dir.mkdir(parents=True)
            pa_dir.mkdir(parents=True)
            (gst_dir / "libgstreplaygain.so").write_bytes(b"gst")
            (pa_dir / "libpulsecommon-17.0.so").write_bytes(b"pa")

            flatten_aux_lib_dirs(appdir)

            self.assertTrue((gst_dir / "libgstreplaygain.so").is_file())
            self.assertFalse(pa_dir.exists())
            self.assertTrue((appdir / "usr/lib/x86_64-linux-gnu/libpulsecommon-17.0.so").is_file())



    def test_fix_desktop_strips_relative_icon_extension_only(self):
        from pydeb2ai.appdir import fix_desktop_file
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "app.desktop"
            d.write_text("[Desktop Entry]\nName=Weasis\nIcon=Weasis.png\n", encoding="utf-8")
            fix_desktop_file(d)
            self.assertIn("Icon=Weasis\n", d.read_text(encoding="utf-8"))

            d_abs = Path(td) / "abs.desktop"
            d_abs.write_text("[Desktop Entry]\nName=Abs\nIcon=/usr/share/pixmaps/app.png\n", encoding="utf-8")
            fix_desktop_file(d_abs)
            self.assertIn("Icon=/usr/share/pixmaps/app.png\n", d_abs.read_text(encoding="utf-8"))

    def test_glibc_mismatch_warning_and_log_filter(self):
        from pydeb2ai.packager import (
            _filter_appimagetool_debug_lines,
            parse_host_glibc_version,
            warn_if_glibc_mismatch,
        )
        self.assertEqual(parse_host_glibc_version("ldd (Debian GLIBC 2.41-12+deb13u6) 2.41"), "2.41")
        with self.assertLogs("pydeb2ai.packager", level="WARNING") as cm:
            self.assertTrue(warn_if_glibc_mismatch("2.43", "ldd (Debian GLIBC 2.41-12) 2.41", bundle_libc=False))
        self.assertTrue(any("bundle_libc: true" in msg for msg in cm.output))
        self.assertFalse(warn_if_glibc_mismatch("2.43", "ldd (Debian GLIBC 2.41-12) 2.41", bundle_libc=True))
        self.assertFalse(warn_if_glibc_mismatch("2.39", "ldd (Debian GLIBC 2.41-12) 2.41", bundle_libc=False))

        raw = (
            "Desktop file: app.desktop\n"
            "* Host github.com:443 was resolved.\n"
            "> GET /runtime HTTP/2\n"
            "< HTTP/2 200\n"
            "libcurl's default CA certificate bundle file not found\n"
            "[=====-] 10/100 10%\r[=======|] 100/100 100%\n"
            "Success\n"
        )
        filtered = _filter_appimagetool_debug_lines(raw)
        self.assertEqual(filtered, ["Desktop file: app.desktop", "[=======|] 100/100 100%", "Success"])



    def test_uruntime_dwarfs_packaging_command_and_output(self):
        from unittest import mock
        from pydeb2ai.packager import _extract_desktop_app_name, build_type2_appimage

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            appdir = root / "sigil.AppDir"
            appdir.mkdir()
            (appdir / "sigil.desktop").write_text("[Desktop Entry]\nName=Sigil Editor\n", encoding="utf-8")
            work_dir = root / "work"
            work_dir.mkdir()
            out_dir = root / "out"
            cache_dir = root / "cache"
            cache_dir.mkdir()

            self.assertEqual(_extract_desktop_app_name(appdir), "Sigil_Editor")

            fake_builder = cache_dir / "uruntime-appimage-dwarfs-x86_64"
            fake_lite = cache_dir / "uruntime-appimage-dwarfs-lite-x86_64"
            fake_builder.write_bytes(b"#!/bin/sh\n")
            fake_lite.write_bytes(b"LITE")
            fake_builder.chmod(0o755)
            fake_lite.chmod(0o755)

            seen_cmd = []

            def fake_run(cmd, cwd, env):
                seen_cmd.extend(cmd)
                out_idx = cmd.index("-o") + 1
                Path(cmd[out_idx]).write_bytes(b"DWARFS_APPIMAGE")
                return 0, "100% [====] done\n"

            with mock.patch("pydeb2ai.packager._run_appimagetool", side_effect=fake_run):
                moved = build_type2_appimage(
                    appdir=appdir,
                    work_dir=work_dir,
                    out_dir=out_dir,
                    version="2.4.2",
                    system_arch="x86_64",
                    cache_dir=cache_dir,
                    runtime="uruntime",
                )

            self.assertEqual(len(moved), 1)
            self.assertEqual(moved[0].name, "Sigil_Editor-2.4.2-x86_64.AppImage")
            self.assertTrue(moved[0].is_file())
            self.assertIn("--appimage-mkdwarfs", seen_cmd)
            self.assertIn(str(fake_lite), seen_cmd)



    def test_dwarfs_progress_and_ansi_log_filtering(self):
        from pydeb2ai.packager import _PROGRESS_RE, _filter_appimagetool_debug_lines

        self.assertIsNotNone(_PROGRESS_RE.search("=                                             =  0% -"))
        self.assertIsNotNone(_PROGRESS_RE.search("====                                          =  2% |"))
        self.assertIsNotNone(_PROGRESS_RE.search("============================================= = 98% |"))
        self.assertIsNotNone(_PROGRESS_RE.search("=============================================100% /"))
        raw = (
            "\x1b[1;36m----------------------------------------\x1b[K\n"
            "\x1b[AI 22:34:52.397583 scanning \"/tmp/sigil.AppDir\"\x1b[K\n"
            "\x1b[AI 22:34:52.397583 scanning \"/tmp/sigil.AppDir\"\x1b[K\n"
            "============================================= 84% /\n"
            "\x1b[AI 22:35:33.853170 filesystem created without errors [41.45s]\x1b[K\n"
        )
        filtered = _filter_appimagetool_debug_lines(raw)
        self.assertEqual(
            filtered,
            [
                'I 22:34:52.397583 scanning "/tmp/sigil.AppDir"',
                "I 22:35:33.853170 filesystem created without errors [41.45s]",
            ],
        )



    def test_fix_desktop_prefixes_non_standard_groups_with_x(self):
        from pydeb2ai.appdir import fix_desktop_file

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "smplayer.desktop"
            p.write_text(
                "[Desktop Entry]\n"
                "Name=SMPlayer\n"
                "[Desktop Action Play]\n"
                "Name=Play\n"
                "[X-Already-Prefixed]\n"
                "Name=Keep\n"
                "[Mini Shortcut Group]\n"
                "Name=Mini\n"
                "[mpc Shortcut Group]\n"
                "Name=MPC\n",
                encoding="utf-8",
            )
            fix_desktop_file(p)
            out = p.read_text(encoding="utf-8")
            self.assertIn("[Desktop Entry]", out)
            self.assertIn("[Desktop Action Play]", out)
            self.assertIn("[X-Already-Prefixed]", out)
            self.assertIn("[X-Mini Shortcut Group]", out)
            self.assertIn("[X-mpc Shortcut Group]", out)
            self.assertNotIn("\n[Mini Shortcut Group]\n", out)

    def test_fixed_70_char_progress_bar(self):
        from pydeb2ai.packager import _format_fixed_progress_bar

        for raw, expected_pct in (
            ("[====|   ] 100/1000  10%", " 10%"),
            ("======================================= =  54% /", " 54%"),
            ("========================================100% /", "100%"),
        ):
            bar = _format_fixed_progress_bar(raw, width=70)
            self.assertEqual(len(bar), 70)
            self.assertTrue(bar.startswith("["))
            self.assertTrue(bar.endswith(f"] {expected_pct}"))



    def test_install_wrap_bins_shims_and_guards(self):
        import subprocess
        from pydeb2ai.appdir import install_wrap_bins_shims

        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "demo.AppDir"
            (appdir / "usr/bin").mkdir(parents=True)
            (appdir / "usr/libexec").mkdir(parents=True)
            (appdir / "usr/lib/x86_64-linux-gnu/pulseaudio").mkdir(parents=True)
            (appdir / "usr/lib/x86_64-linux-gnu/pulseaudio/libpulsecommon-17.0.so").write_bytes(b"\x7fELF")

            # Regular ELF binaries (bare name + relative path)
            mpv = appdir / "usr/bin/mpv"
            mpv.write_bytes(b"\x7fELF_MPV")
            mpv.chmod(0o755)
            helper = appdir / "usr/libexec/my-helper"
            helper.write_bytes(b"\x7fELF_HELPER")
            helper.chmod(0o755)

            # Non-ELF script (should be skipped so custom script: wrappers are preserved)
            custom_sh = appdir / "usr/bin/custom-wrap"
            custom_sh.write_text("#!/bin/sh\necho custom\n", encoding="utf-8")
            custom_sh.chmod(0o755)

            # Symlink (should be skipped)
            link_bin = appdir / "usr/bin/mpv-link"
            link_bin.symlink_to("mpv")

            # Disabled when bundle_libc=False
            self.assertEqual(install_wrap_bins_shims(appdir, ["mpv"], bundle_libc=False), 0)
            self.assertFalse((appdir / "usr/bin/mpv.bin").exists())

            with self.assertLogs("pydeb2ai.appdir", level="WARNING") as cm:
                count = install_wrap_bins_shims(
                    appdir,
                    ["mpv", "usr/libexec/my-helper", "custom-wrap", "mpv-link", "nonexistent-tool"],
                    bundle_libc=True,
                )
            self.assertEqual(count, 2)
            self.assertTrue(any("nonexistent-tool" in m for m in cm.output))

            # Verify moved ELF backups and generated wrappers
            self.assertEqual((appdir / "usr/bin/mpv.bin").read_bytes(), b"\x7fELF_MPV")
            self.assertEqual((appdir / "usr/libexec/my-helper.bin").read_bytes(), b"\x7fELF_HELPER")
            self.assertEqual(custom_sh.read_text(encoding="utf-8"), "#!/bin/sh\necho custom\n")
            self.assertFalse((appdir / "usr/bin/custom-wrap.bin").exists())

            mpv_script = mpv.read_text(encoding="utf-8")
            self.assertTrue(mpv_script.startswith("#!/bin/sh\n"))
            self.assertIn("usr/lib/x86_64-linux-gnu/pulseaudio", mpv_script)
            self.assertIn('--argv0 "$0" "$SELF_DIR/mpv.bin"', mpv_script)
            self.assertIn('HERE="$(cd "$SELF_DIR/../.." && pwd)"', mpv_script)

            # Shell syntax check on both generated wrappers
            for w in (mpv, helper):
                res = subprocess.run(["/bin/sh", "-n", str(w)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, f"sh -n failed for {w}: {res.stderr}")

            # Idempotent on second call
            self.assertEqual(install_wrap_bins_shims(appdir, ["mpv"], bundle_libc=True), 0)

    def test_format_duration_helper(self):
        from pydeb2ai.cli import _format_duration

        self.assertEqual(_format_duration(0.0), "0.00s")
        self.assertEqual(_format_duration(4.126), "4.13s")
        self.assertEqual(_format_duration(59.99), "59.99s")
        self.assertEqual(_format_duration(60.0), "1m 00.0s (60.0s)")
        self.assertEqual(_format_duration(72.44), "1m 12.4s (72.4s)")


if __name__ == "__main__":
    unittest.main()
