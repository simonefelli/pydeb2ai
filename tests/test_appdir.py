import os
import subprocess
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
            # v1.1.9: a shell script finds its /usr paths through ${_pydeb2ai_usr}.
            self.assertIn(b"${_pydeb2ai_usr}/share/app", patched)
            self.assertTrue((appdir / "usr/lib/pydeb2ai/stable-usr").is_file())

    def test_apply_binpatch_keeps_same_length_patch_for_other_scripts(self):
        from pydeb2ai.appdir import apply_binpatch
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            bin_dir = appdir / "usr/bin"
            bin_dir.mkdir(parents=True)
            (bin_dir / "app").write_bytes(b"#!/usr/bin/python3\nDATA = '/usr/share/app'\n")
            self.assertEqual(apply_binpatch(appdir), 1)
            self.assertIn(b"'././/share/app'", (bin_dir / "app").read_bytes())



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



    def test_ensure_diricon_xpm_only_links2(self):
        # v1.1.1: links2 ships only usr/share/pixmaps/links2.xpm; the build used to stop in
        # appimagetool ("links2{.png,.svg,.xpm} defined in desktop file but not found").
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            pix = appdir / "usr/share/pixmaps"
            pix.mkdir(parents=True)
            (pix / "links2.xpm").write_text("/* XPM */", encoding="utf-8")
            desk = appdir / "links2.desktop"
            desk.write_text("[Desktop Entry]\nIcon=links2\n", encoding="utf-8")

            with patch("pydeb2ai.appdir.shutil.which", return_value=None):
                ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "links2.xpm").read_text(encoding="utf-8"), "/* XPM */")

            # With ImageMagick the XPM becomes a PNG.
            (appdir / "links2.xpm").unlink()

            def fake_convert(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"xpm-png")
                return None

            with patch("pydeb2ai.appdir.shutil.which", return_value="/usr/bin/convert"), \
                 patch("pydeb2ai.appdir.subprocess.run", side_effect=fake_convert):
                ensure_diricon(appdir, desk)
            self.assertEqual((appdir / "links2.png").read_bytes(), b"xpm-png")
            self.assertFalse((appdir / "links2.xpm").exists())

    def test_ensure_diricon_warns_when_no_icon(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            desk = appdir / "app.desktop"
            desk.write_text("[Desktop Entry]\nIcon=nothing\n", encoding="utf-8")
            with self.assertLogs("pydeb2ai.appdir", level="WARNING") as cm:
                ensure_diricon(appdir, desk)
            self.assertTrue(any("No icon named nothing" in m for m in cm.output))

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

            # v1.0.52: the uruntime files are pinned downloads (tools.py); serve the fakes.
            fakes = {"uruntime-v0.8.5-appimage-dwarfs-x86_64": fake_builder,
                     "uruntime-v0.8.5-appimage-dwarfs-lite-x86_64": fake_lite}
            with mock.patch("pydeb2ai.packager._run_appimagetool", side_effect=fake_run), \
                    mock.patch("pydeb2ai.packager.shutil.which", return_value=None), \
                    mock.patch("pydeb2ai.packager.fetch_pinned_tool", side_effect=lambda n, c: fakes[n]):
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

    def test_wrap_bins_glob_pattern_and_non_executable_backups(self):
        """v1.0.36: GIMP plug-ins via one pattern; backups are not picked as plug-ins."""
        import subprocess
        from pydeb2ai.appdir import install_wrap_bins_shims

        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "gimp.AppDir"
            plug_ins = appdir / "usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins"
            for name in ("file-png", "blur"):
                d = plug_ins / name
                d.mkdir(parents=True)
                (d / name).write_bytes(b"\x7fELF_" + name.encode())
                (d / name).chmod(0o755)
            py = plug_ins / "python-eval" / "python-eval.py"
            py.parent.mkdir(parents=True)
            py.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            py.chmod(0o755)

            with self.assertLogs("pydeb2ai.appdir", level="INFO") as cm:
                count = install_wrap_bins_shims(
                    appdir,
                    ["usr/lib/*/gimp/3.0/plug-ins/*/*", "usr/lib/*/nothing/*"],
                    bundle_libc=True,
                )
            self.assertEqual(count, 2)
            self.assertTrue(any("matched 3 file(s)" in m for m in cm.output))
            self.assertTrue(any("matched nothing" in m and "nothing/*" in m for m in cm.output))
            # One summary line, not one line per plug-in.
            self.assertFalse(any("Wrapped " in m for m in cm.output))

            png = plug_ins / "file-png/file-png"
            png_bin = plug_ins / "file-png/file-png.bin"
            self.assertEqual(png_bin.read_bytes(), b"\x7fELF_file-png")
            self.assertTrue(os.access(png, os.X_OK))
            self.assertFalse(png_bin.stat().st_mode & 0o111)
            script = png.read_text(encoding="utf-8")
            self.assertIn('HERE="$(cd "$SELF_DIR/../../../../../../.." && pwd)"', script)
            self.assertEqual(subprocess.run(["/bin/sh", "-n", str(png)]).returncode, 0)
            # The Python plug-in is a script and stays as it is.
            self.assertEqual(py.read_text(encoding="utf-8"), "#!/usr/bin/env python3\n")
            self.assertFalse((py.parent / "python-eval.py.bin").exists())

            # Running again wraps nothing (backups are skipped, wrappers are scripts).
            self.assertEqual(
                install_wrap_bins_shims(appdir, ["usr/lib/*/gimp/3.0/plug-ins/*/*"], bundle_libc=True), 0
            )

    def test_format_duration_helper(self):
        from pydeb2ai.cli import _format_duration

        self.assertEqual(_format_duration(0.0), "0.00s")
        self.assertEqual(_format_duration(4.126), "4.13s")
        self.assertEqual(_format_duration(59.99), "59.99s")
        self.assertEqual(_format_duration(60.0), "1m 00.0s (60.0s)")
        self.assertEqual(_format_duration(72.44), "1m 12.4s (72.4s)")


class TestAppDirV1026(unittest.TestCase):
    """v1.0.26: exact icon size matching, shims with private libs, robust pruning/packaging."""

    def test_copy_hicolor_icons_matches_whole_sizes_only(self):
        from pydeb2ai.appdir import copy_hicolor_icons
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            big = appdir / "usr/share/icons/hicolor/1024x1024/apps/demo.png"
            mid = appdir / "usr/share/icons/hicolor/48x48/apps/demo.png"
            arch = appdir / "usr/lib/x86_64-linux-gnu/demo/icons/demo-logo.png"
            for p, data in ((big, b"1024"), (mid, b"48"), (arch, b"arch")):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            copy_hicolor_icons(appdir, "demo")
            hicolor = appdir / "usr/share/icons/hicolor"
            self.assertFalse((hicolor / "24x24").exists(), "1024px icon leaked into 24x24")
            self.assertFalse((hicolor / "64x64").exists(), "x86_64 path leaked into 64x64")
            self.assertFalse((hicolor / "22x22").exists(), "empty size dirs must not be created")
            self.assertEqual((hicolor / "48x48/apps/demo.png").read_bytes(), b"48")

    def test_libc_shims_share_private_lib_dirs_and_loader_guard(self):
        from pydeb2ai.appdir import install_python3_libc_shim, install_qtwebengine_libc_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            py = appdir / "usr/bin/python3.13"
            py.parent.mkdir(parents=True)
            py.write_bytes(b"\x7fELFpy")
            (appdir / "usr/bin/python3").symlink_to("python3.13")
            qwe = appdir / "usr/lib/x86_64-linux-gnu/qt6/libexec/QtWebEngineProcess"
            qwe.parent.mkdir(parents=True)
            qwe.write_bytes(b"\x7fELFqwe")
            priv = ["usr/lib/x86_64-linux-gnu/myapp"]
            install_python3_libc_shim(appdir, bundle_libc=True, extra_lib_dirs=priv)
            install_qtwebengine_libc_shim(appdir, bundle_libc=True, extra_lib_dirs=priv)

            loader = appdir / "lib64/ld-linux-x86-64.so.2"
            loader.parent.mkdir(parents=True)
            loader.write_text('#!/bin/sh\necho "$*"\n')
            loader.chmod(0o755)
            res = subprocess.run([str(appdir / "usr/bin/python3"), "-c", "pass"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(f"{appdir}/usr/lib/x86_64-linux-gnu/myapp", res.stdout)
            self.assertIn(f"--argv0 {appdir}/usr/bin/python3 {appdir}/usr/bin/python3.bin -c pass", res.stdout)
            # The versioned name stays, as a link to the shim (Blender looks for python3.<minor>).
            self.assertEqual(os.readlink(appdir / "usr/bin/python3.13"), "python3")
            res = subprocess.run([str(appdir / "usr/bin/python3.13"), "-c", "pass"], capture_output=True, text=True)
            self.assertIn(f"--argv0 {appdir}/usr/bin/python3 {appdir}/usr/bin/python3.bin -c pass", res.stdout)
            qwe_text = qwe.read_text(encoding="utf-8")
            self.assertIn("usr/lib/x86_64-linux-gnu/myapp", qwe_text)
            self.assertIn("bundled ld-linux not found", qwe_text)

    def test_delete_blacklisted_tolerates_missing_excludelist(self):
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "AppDir"
            (appdir / "usr/lib").mkdir(parents=True)
            (appdir / "usr/lib/libfoo.so.1").write_bytes(b"")
            (appdir / "usr/lib/libfoo.la").write_text("la")
            with self.assertLogs("pydeb2ai.appdir", level="WARNING") as cm:
                removed = delete_blacklisted(appdir, Path(td) / "missing", bundle_libc=False, include_libs=[])
            self.assertEqual(removed, 0)
            self.assertTrue(any("excludelist not found" in m for m in cm.output))
            self.assertTrue((appdir / "usr/lib/libfoo.so.1").exists())
            self.assertFalse((appdir / "usr/lib/libfoo.la").exists())

    def test_extract_deb_ar_fallback_handles_uncompressed_data_tar(self):
        import shutil as _shutil
        import tarfile
        from unittest import mock
        from pydeb2ai.appdir import extract_deb
        if not _shutil.which("ar"):
            self.skipTest("ar not available")
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            payload = tdp / "payload/usr/bin/hello"
            payload.parent.mkdir(parents=True)
            payload.write_text("hi")
            with tarfile.open(tdp / "data.tar", "w") as tf:
                tf.add(tdp / "payload/usr", arcname="./usr")
            (tdp / "debian-binary").write_text("2.0\n")
            deb = tdp / "hello.deb"
            subprocess.run(["ar", "rc", str(deb), "debian-binary", "data.tar"], cwd=td, check=True)
            out = tdp / "out"
            out.mkdir()
            # Pretend dpkg-deb is missing so the ar + tar fallback path is exercised.
            with mock.patch("pydeb2ai.appdir.shutil.which", return_value=None):
                extract_deb(deb, out)
            self.assertEqual((out / "usr/bin/hello").read_text(), "hi")

    def test_appimagetool_packaging_ignores_stale_artifacts(self):
        import os
        from unittest import mock
        from pydeb2ai.packager import build_type2_appimage
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            appdir = tdp / "work/App.AppDir"
            appdir.mkdir(parents=True)
            work_dir = appdir.parent
            stale = work_dir / "Old-0.9-x86_64.AppImage"
            stale.write_bytes(b"stale")
            os.utime(stale, ns=(1_000_000_000, 1_000_000_000))

            def fake_run(cmd, cwd, env):
                (Path(cwd) / f"Demo-{env['VERSION']}-x86_64.AppImage").write_bytes(b"fresh")
                return 0, "Success\n"

            with mock.patch("pydeb2ai.packager.ensure_appimagetool", return_value=Path("/bin/true")), \
                 mock.patch("pydeb2ai.packager.ensure_runtime_file", return_value=Path("/bin/false")), \
                 mock.patch("pydeb2ai.packager._run_appimagetool", side_effect=fake_run):
                moved = build_type2_appimage(
                    appdir=appdir, work_dir=work_dir, out_dir=tdp / "out", version="1.0",
                    system_arch="x86_64", cache_dir=tdp / "cache",
                )
            self.assertEqual([p.name for p in moved], ["Demo-1.0-x86_64.AppImage"])
            self.assertTrue(stale.exists(), "stale artifact must be left in work_dir")

    def test_wrap_bins_warns_when_bundle_libc_disabled(self):
        from pydeb2ai.appdir import install_wrap_bins_shims
        with tempfile.TemporaryDirectory() as td:
            with self.assertLogs("pydeb2ai.appdir", level="WARNING") as cm:
                self.assertEqual(install_wrap_bins_shims(Path(td), ["mpv"], bundle_libc=False), 0)
            self.assertTrue(any("bundle_libc is not enabled" in m for m in cm.output))


class TestAppDirV1027(unittest.TestCase):
    """v1.0.27: prune_doc_dirs() and targeted apply_binpatch_files()."""

    def test_prune_doc_dirs(self):
        from pydeb2ai.appdir import prune_doc_dirs
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            for rel in ("usr/share/doc/demo", "usr/share/man/man1", "usr/share/bug/demo"):
                (appdir / rel).mkdir(parents=True)
            (appdir / "usr/share/demo").mkdir(parents=True)
            removed = prune_doc_dirs(appdir)
            self.assertEqual(removed, ["usr/share/doc", "usr/share/man", "usr/share/bug"])
            self.assertFalse((appdir / "usr/share/doc").exists())
            self.assertTrue((appdir / "usr/share/demo").is_dir())
            self.assertEqual(prune_doc_dirs(appdir), [])

    def test_apply_binpatch_files_is_targeted(self):
        from pydeb2ai.appdir import apply_binpatch_files
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            app = appdir / "usr/bin/demo"
            mod_dir = appdir / "usr/lib/x86_64-linux-gnu/demo"
            libc = appdir / "usr/lib/x86_64-linux-gnu/libc.so.6"
            mod_dir.mkdir(parents=True)
            app.parent.mkdir(parents=True)
            app.write_bytes(b"\x7fELF /usr/share/demo #!/usr/bin/env")
            (mod_dir / "a.so").write_bytes(b"/usr/lib/demo")
            (mod_dir / "b.so").write_bytes(b"nothing here")
            libc.write_bytes(b"/usr/lib/gconv")

            count = apply_binpatch_files(appdir, ["usr/bin/demo", "/usr/lib/x86_64-linux-gnu/demo/*.so"])
            self.assertEqual(count, 2)
            self.assertEqual(app.read_bytes(), b"\x7fELF ././/share/demo #!/usr/bin/env")
            self.assertEqual((mod_dir / "a.so").read_bytes(), b"././/lib/demo")
            self.assertEqual(libc.read_bytes(), b"/usr/lib/gconv", "bundled libc must stay untouched")

            with self.assertRaises(RuntimeError) as cm:
                apply_binpatch_files(appdir, ["usr/bin/typo"])
            self.assertIn("usr/bin/typo", str(cm.exception))


def _make_exec(path: Path, text: str) -> None:
    """Write an executable helper script (fake loader / fake host tool)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class TestAppDirV1028(unittest.TestCase):
    """v1.0.28: glycin bwrap shim at runtime, icon preference, pixbuf cache generation."""

    def test_glycin_bwrap_shim_maps_loader_into_appdir(self):
        from pydeb2ai.appdir import install_glycin_bwrap_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            (appdir / "usr/libexec/glycin-loaders/2+").mkdir(parents=True)
            install_glycin_bwrap_shim(appdir, bundle_libc=True, extra_lib_dirs=["usr/lib/x86_64-linux-gnu/priv"])
            _make_exec(appdir / "lib64/ld-linux-x86-64.so.2", '#!/bin/sh\necho "$*"\n')
            bwrap = appdir / "usr/bin/bwrap"
            res = subprocess.run(
                [str(bwrap), "--ro-bind", "/", "/", "--die-with-parent",
                 "/usr/libexec/glycin-loaders/2+/glycin-image-rs", "--dbus-fd", "3"],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("usr/lib/x86_64-linux-gnu/priv", res.stdout)
            self.assertTrue(res.stdout.rstrip().endswith("/usr/libexec/glycin-loaders/2+/glycin-image-rs --dbus-fd 3"))
            # Without a glycin loader command the shim refuses instead of running bwrap.
            res = subprocess.run([str(bwrap), "--ro-bind", "/", "/"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 1)
            self.assertIn("no /usr/libexec/glycin-loaders", res.stderr)
            # Re-running the installer leaves the existing shim alone.
            before = bwrap.read_text()
            install_glycin_bwrap_shim(appdir, bundle_libc=True)
            self.assertEqual(bwrap.read_text(), before)

    def test_glycin_shim_skipped_without_bundle_libc_or_loaders(self):
        from pydeb2ai.appdir import install_glycin_bwrap_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            install_glycin_bwrap_shim(appdir, bundle_libc=True)
            (appdir / "usr/libexec/glycin-loaders").mkdir(parents=True)
            install_glycin_bwrap_shim(appdir, bundle_libc=False)
            self.assertFalse((appdir / "usr/bin/bwrap").exists())

    def test_get_initial_icon_preference_order(self):
        from pydeb2ai.appdir import get_initial_icon
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            icons = appdir / "usr/share/icons/hicolor"
            for size in (64, 128, 256, 512):
                p = icons / f"{size}x{size}/apps/demo.png"
                p.parent.mkdir(parents=True)
                p.write_bytes(str(size).encode())
            pix = appdir / "usr/share/pixmaps/demo.png"
            pix.parent.mkdir(parents=True)
            pix.write_bytes(b"pixmap")
            get_initial_icon(appdir, "demo")
            self.assertEqual((appdir / "demo.png").read_bytes(), b"256")

            (icons / "256x256/apps/demo.png").unlink()
            get_initial_icon(appdir, "demo")
            self.assertEqual((appdir / "demo.png").read_bytes(), b"512")

            for size in (512, 128, 64):
                (icons / f"{size}x{size}/apps/demo.png").unlink()
            get_initial_icon(appdir, "demo")
            self.assertEqual((appdir / "demo.png").read_bytes(), b"pixmap")

    def test_generate_pixbuf_cache_native_uses_relative_moduledir(self):
        import os
        from unittest import mock
        from pydeb2ai.appdir import generate_pixbuf_cache
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td) / "AppDir"
            loaders = appdir / "usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders"
            loaders.mkdir(parents=True)
            bindir = Path(td) / "bin"
            # Fake host tool: emits a cache line using the module dir it was given.
            _make_exec(bindir / "gdk-pixbuf-query-loaders",
                       '#!/bin/sh\necho "\\"$GDK_PIXBUF_MODULEDIR/libpixbufloader-png.so\\""\n')
            with mock.patch.dict(os.environ, {"PATH": f"{bindir}:{os.environ.get('PATH', '')}"}):
                generate_pixbuf_cache(appdir, bundle_libc=False)
            cache = loaders.parent / "loaders.cache"
            self.assertEqual(
                cache.read_text().strip(),
                '"usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-png.so"',
            )
            # An existing non-empty cache is never regenerated.
            cache.write_text("keep")
            with mock.patch.dict(os.environ, {"PATH": f"{bindir}:{os.environ.get('PATH', '')}"}):
                generate_pixbuf_cache(appdir, bundle_libc=False)
            self.assertEqual(cache.read_text(), "keep")


class TestPackagerV1028(unittest.TestCase):
    """v1.0.28: output naming with -o, zsync handling, uruntime update info, tool failures."""

    def _appdir(self, root: Path) -> Path:
        appdir = root / "work/App.AppDir"
        appdir.mkdir(parents=True)
        (appdir / "app.desktop").write_text("[Desktop Entry]\nName=My App\n")
        return appdir

    def test_explicit_output_file_also_renames_zsync(self):
        from unittest import mock
        from pydeb2ai.packager import build_type2_appimage
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            appdir = self._appdir(tdp)
            seen = {}

            def fake_run(cmd, cwd, env):
                seen["cmd"], seen["env"] = cmd, env
                (Path(cwd) / "My_App-1.0-x86_64.AppImage").write_bytes(b"img")
                (Path(cwd) / "My_App-1.0-x86_64.AppImage.zsync").write_bytes(b"zs")
                return 0, "ok"

            out_file = tdp / "dist/Custom.AppImage"
            with mock.patch("pydeb2ai.packager.ensure_appimagetool", return_value=Path("/bin/true")), \
                 mock.patch("pydeb2ai.packager.ensure_runtime_file", return_value=Path("/bin/false")), \
                 mock.patch("pydeb2ai.packager._run_appimagetool", side_effect=fake_run), \
                 mock.patch.dict("os.environ", {"NO_GLIBC_VERSION": "1"}):
                moved = build_type2_appimage(
                    appdir=appdir, work_dir=appdir.parent, out_dir=tdp / "out", version="1.0",
                    system_arch="x86_64", cache_dir=tdp / "cache", output_file=out_file,
                    updateinformation="zsync|https://example.invalid/latest.zsync",
                )
            self.assertEqual(sorted(p.name for p in moved), ["Custom.AppImage", "Custom.AppImage.zsync"])
            self.assertEqual(out_file.read_bytes(), b"img")
            self.assertEqual(seen["cmd"][3:5], ["-u", "zsync|https://example.invalid/latest.zsync"])
            self.assertEqual(seen["env"]["VERSION"], "1.0")

    def test_tool_failure_logs_output_and_raises(self):
        from unittest import mock
        from pydeb2ai.packager import build_type2_appimage
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            appdir = self._appdir(tdp)
            with mock.patch("pydeb2ai.packager.ensure_appimagetool", return_value=Path("/bin/true")), \
                 mock.patch("pydeb2ai.packager.ensure_runtime_file", return_value=Path("/bin/false")), \
                 mock.patch("pydeb2ai.packager._run_appimagetool", return_value=(2, "mksquashfs: disk full\n")), \
                 self.assertLogs("pydeb2ai.packager", level="ERROR") as cm:
                with self.assertRaises(RuntimeError) as err:
                    build_type2_appimage(appdir=appdir, work_dir=appdir.parent, out_dir=tdp / "out",
                                         version="1.0", system_arch="x86_64", cache_dir=tdp / "cache")
            self.assertIn("appimagetool failed with exit code 2", str(err.exception))
            self.assertTrue(any("mksquashfs: disk full" in m for m in cm.output))

    def test_uruntime_embeds_update_info_and_tolerates_failure(self):
        import subprocess as sp
        from unittest import mock
        from pydeb2ai.packager import build_type2_appimage
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            appdir = self._appdir(tdp)
            builder, lite = tdp / "builder", tdp / "lite"

            def fake_mkdwarfs(cmd, cwd, env):
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"dwarfs")
                return 0, ""

            for rc, expect_warning in ((0, False), (1, True)):
                calls = []

                def fake_subprocess_run(cmd, **kwargs):
                    calls.append((cmd, kwargs["env"]["TARGET_APPIMAGE"]))
                    return sp.CompletedProcess(cmd, rc, stdout="", stderr="no space")

                with mock.patch("pydeb2ai.packager.ensure_uruntime_tools", return_value=(builder, lite)), \
                     mock.patch("pydeb2ai.packager._run_appimagetool", side_effect=fake_mkdwarfs), \
                     mock.patch("pydeb2ai.packager.subprocess.run", side_effect=fake_subprocess_run), \
                     mock.patch.dict("os.environ", {"NO_GLIBC_VERSION": "1"}), \
                     self.assertLogs("pydeb2ai.packager", level="DEBUG") as cm:
                    moved = build_type2_appimage(
                        appdir=appdir, work_dir=appdir.parent, out_dir=tdp / f"out{rc}", version="2.0",
                        system_arch="x86_64", cache_dir=tdp / "cache", runtime="uruntime",
                        updateinformation="gh-releases-zsync|me|app|latest|*.zsync",
                    )
                self.assertEqual(moved[0].name, "My_App-2.0-x86_64.AppImage")
                self.assertEqual(calls[0][0][1:], ["--appimage-addupdinfo", "gh-releases-zsync|me|app|latest|*.zsync"])
                self.assertTrue(calls[0][1].endswith("My_App-2.0-x86_64.AppImage"))
                warned = any("addupdinfo failed" in m for m in cm.output)
                self.assertEqual(warned, expect_warning)


class TestGtk4GstV1029(unittest.TestCase):
    """v1.0.29: bundled GStreamer defaults and gst-plugin-scanner shim."""

    def test_gstreamer_env_defaults_need_real_plugins(self):
        from pydeb2ai.appdir import gstreamer_env_defaults
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            plugins = appdir / "usr/lib/x86_64-linux-gnu/gstreamer-1.0"
            plugins.mkdir(parents=True)
            self.assertEqual(gstreamer_env_defaults(appdir, "app"), {})  # empty dir
            (plugins / "libgstplayback.so").write_bytes(b"\x7fELF")
            self.assertEqual(gstreamer_env_defaults(appdir, "app"), {
                "GST_PLUGIN_SYSTEM_PATH_1_0": "$HERE/usr/lib/x86_64-linux-gnu/gstreamer-1.0",
                "GST_REGISTRY_1_0": "/tmp/app-gst-registry.bin",
            })
            scanner = appdir / "usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"
            scanner.parent.mkdir(parents=True)
            scanner.write_bytes(b"\x7fELF")
            self.assertEqual(
                gstreamer_env_defaults(appdir, "app")["GST_PLUGIN_SCANNER_1_0"],
                "$HERE/usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner",
            )

    def test_gst_plugin_scanner_shim_only_under_bundle_libc(self):
        from pydeb2ai.appdir import install_gst_plugin_scanner_shim
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            self.assertFalse(install_gst_plugin_scanner_shim(appdir, bundle_libc=True))  # none bundled
            scanner = appdir / "usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner"
            scanner.parent.mkdir(parents=True)
            scanner.write_bytes(b"\x7fELF scanner")
            scanner.chmod(0o755)
            self.assertFalse(install_gst_plugin_scanner_shim(appdir, bundle_libc=False))
            self.assertFalse(scanner.with_name("gst-plugin-scanner.bin").exists())
            self.assertTrue(install_gst_plugin_scanner_shim(appdir, bundle_libc=True))
            self.assertEqual(scanner.with_name("gst-plugin-scanner.bin").read_bytes(), b"\x7fELF scanner")
            res = subprocess.run(["sh", "-n", str(scanner)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            # A second call (or a recipe listing it in wrap_bins:) leaves it alone.
            self.assertFalse(install_gst_plugin_scanner_shim(appdir, bundle_libc=True))


class TestSetuidV1031(unittest.TestCase):
    """v1.0.31: setuid/setgid bits are cleared because AppImages mount nosuid."""

    def test_normalize_permissions_clears_setuid_and_setgid(self):
        import stat
        with tempfile.TemporaryDirectory() as td:
            appdir = Path(td)
            sbin = appdir / "usr/sbin"
            sbin.mkdir(parents=True)
            chkpwd = sbin / "unix_chkpwd"
            chkpwd.write_bytes(b"\x7fELF")
            chkpwd.chmod(0o2755)
            suid = sbin / "helper"
            suid.write_bytes(b"\x7fELF")
            suid.chmod(0o4750)
            plain = sbin / "plain"
            plain.write_bytes(b"\x7fELF")
            plain.chmod(0o755)
            with self.assertLogs("pydeb2ai.appdir", level="INFO") as cm:
                normalize_permissions(appdir)
            self.assertEqual(stat.S_IMODE(chkpwd.stat().st_mode), 0o755)
            # Group-only execute still becomes world-executable, minus the setuid bit.
            self.assertEqual(stat.S_IMODE(suid.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(plain.stat().st_mode), 0o755)
            self.assertTrue(any("usr/sbin/helper, usr/sbin/unix_chkpwd" in m for m in cm.output))


class TestReallyVersionV1032(unittest.TestCase):
    """`X~reallyY` means upstream Y: Ubuntu's foliate 4.~really3.3.0 is 3.3.0."""

    def test_really_versions_use_the_real_upstream_version(self):
        from pydeb2ai.packager import extract_version_from_deb_name as v
        self.assertEqual(v("foliate_4.~really3.3.0-1build1_all.deb"), "3.3.0")
        self.assertEqual(v("foo_2.0+really1.9.1-2_amd64.deb"), "1.9.1")
        # Unaffected: ordinary ~ suffixes and epochs still behave as before.
        self.assertEqual(v("qgis_1%3a3.44.16+18trixie-1_amd64.deb"), "3.44.16+18trixie")
        self.assertEqual(v("gthumb_3%3a4.0.4-0build6~ubuntu26.04_amd64.deb"), "4.0.4")


class TestRelocateWebkitgtkV1032(unittest.TestCase):
    """Bundled WebKitGTK must start its helpers from the AppDir (Foliate)."""

    def _make(self, root):
        lib = root / "usr/lib/x86_64-linux-gnu"
        helpers = lib / "webkitgtk-6.0"
        helpers.mkdir(parents=True)
        for name in ("WebKitWebProcess", "WebKitNetworkProcess", "MiniBrowser"):
            (helpers / name).write_bytes(b"\x7fELF fake")
        so = lib / "libwebkitgtk-6.0.so.4.16.10"
        so.write_bytes(b"\x00/usr/lib/x86_64-linux-gnu/webkitgtk-6.0\x00"
                       b"/usr/lib/x86_64-linux-gnu/webkitgtk-6.0/injected-bundle/\x00"
                       b"/usr/bin/xdg-dbus-proxy\x00/usr/share/fonts\x00")
        (lib / "libwebkitgtk-6.0.so.4").symlink_to(so.name)
        return so

    def test_relocates_only_the_helper_dir_and_returns_helpers(self):
        import tempfile
        from pydeb2ai.appdir import relocate_webkitgtk
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            so = self._make(root)
            before = so.read_bytes()
            helpers = relocate_webkitgtk(root)
            after = so.read_bytes()
            self.assertEqual(len(before), len(after))
            self.assertIn(b"\x00././/lib/x86_64-linux-gnu/webkitgtk-6.0\x00", after)
            self.assertIn(b"././/lib/x86_64-linux-gnu/webkitgtk-6.0/injected-bundle/", after)
            # Unrelated /usr strings stay absolute.
            self.assertIn(b"/usr/bin/xdg-dbus-proxy", after)
            self.assertIn(b"/usr/share/fonts", after)
            self.assertEqual(helpers, [
                "usr/lib/x86_64-linux-gnu/webkitgtk-6.0/WebKitWebProcess",
                "usr/lib/x86_64-linux-gnu/webkitgtk-6.0/WebKitNetworkProcess",
            ])
            # Idempotent: a second run changes nothing and still reports the helpers.
            self.assertEqual(relocate_webkitgtk(root), helpers)
            self.assertEqual(so.read_bytes(), after)

    def test_no_webkit_means_no_change(self):
        import tempfile
        from pydeb2ai.appdir import relocate_webkitgtk
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "usr/lib/x86_64-linux-gnu").mkdir(parents=True)
            self.assertEqual(relocate_webkitgtk(Path(tmp)), [])


class TestGtk4EnvDefaultsV1032(unittest.TestCase):
    """Bundled GTK >= 4.20 gets GDK_DISABLE=icon-nodes (blank elementary-xfce icons)."""

    def _defaults_for(self, names):
        import tempfile
        from pydeb2ai.appdir import gtk4_env_defaults
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "usr/lib/x86_64-linux-gnu"
            lib.mkdir(parents=True)
            for n in names:
                (lib / n).write_bytes(b"\x7fELF")
            return gtk4_env_defaults(Path(tmp))

    def test_gtk_4_22_sets_gdk_disable(self):
        self.assertEqual(self._defaults_for(["libgtk-4.so.1.2200.3"]), {"GDK_DISABLE": "icon-nodes"})
        self.assertEqual(self._defaults_for(["libgtk-4.so.1.2000.0"]), {"GDK_DISABLE": "icon-nodes"})

    def test_older_or_missing_gtk_sets_nothing(self):
        self.assertEqual(self._defaults_for(["libgtk-4.so.1.1800.6"]), {})
        self.assertEqual(self._defaults_for(["libgtk-3.so.0.2409.32"]), {})
        self.assertEqual(self._defaults_for([]), {})


if __name__ == "__main__":
    unittest.main()


class TestSitecustomizeLinkV1042(unittest.TestCase):
    def test_drop_python_sitecustomize_links(self):
        from pydeb2ai.appdir import drop_python_sitecustomize_links
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/lib/python3.14").mkdir(parents=True)
            (root / "usr/lib/python3.13").mkdir(parents=True)
            (root / "usr/lib/python3.14/sitecustomize.py").symlink_to("/etc/python3.14/sitecustomize.py")
            (root / "usr/lib/python3.13/sitecustomize.py").write_text("# real file\n")
            self.assertEqual(drop_python_sitecustomize_links(root), ["usr/lib/python3.14/sitecustomize.py"])
            self.assertFalse((root / "usr/lib/python3.14/sitecustomize.py").is_symlink())
            self.assertTrue((root / "usr/lib/python3.13/sitecustomize.py").is_file())
