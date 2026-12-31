import os
import tempfile
import unittest
from pathlib import Path

from pydeb2ai.apt import AptIndex, parse_packages_text
from pydeb2ai.cli import build_parser
from pydeb2ai.drafter import (
    default_sources_for_dist,
    detect_host_dist,
    draft_recipe_from_index,
    needs_bundle_libc,
)
from pydeb2ai.recipe import load_recipe_text

_SAMPLE = next((p for p in ("/bin/ls", "/usr/bin/ls", "/bin/true", "/usr/bin/true") if os.path.isfile(p)), None)


FORKY_SAMPLE_INDEX = """Package: hardinfo
Version: 2.3.1-1
Filename: pool/main/h/hardinfo2/hardinfo_2.3.1-1_all.deb
Depends: hardinfo2

Package: hardinfo2
Version: 2.3.1-1
Filename: pool/main/h/hardinfo2/hardinfo2_2.3.1-1_amd64.deb
Depends: libgtk-3-0t64, libstdc++6, mesa-libgallium, gnupg, procps

Package: libgtk-3-0t64
Version: 3.24.49-1
Filename: pool/main/g/gtk+3.0/libgtk-3-0t64_3.24.49-1_amd64.deb
Depends: libpango-1.0-0, libfontconfig1

Package: librsvg2-common
Version: 2.60.0-1
Filename: pool/main/l/librsvg/librsvg2-common_2.60.0-1_amd64.deb

Package: libstdc++6
Version: 16.2.0-8
Filename: pool/main/g/gcc-16/libstdc++6_16.2.0-8_amd64.deb

Package: mesa-libgallium
Version: 25.0.0-1
Filename: pool/main/m/mesa/mesa-libgallium_25.0.0-1_amd64.deb

Package: gnupg
Version: 2.4.7-1
Filename: pool/main/g/gnupg2/gnupg_2.4.7-1_all.deb

Package: procps
Version: 2:4.0.4-7
Filename: pool/main/p/procps/procps_4.0.4-7_amd64.deb

Package: myqtapp
Version: 1.2.3-1
Filename: pool/main/m/myqtapp/myqtapp_1.2.3-1_amd64.deb
Depends: libqt6widgets6, libqt6webenginecore6, libstdc++6

Package: libqt6widgets6
Version: 6.11.2-1
Filename: pool/main/q/qt6-base/libqt6widgets6_6.11.2-1_amd64.deb

Package: libqt6webenginecore6
Version: 6.11.2-1
Filename: pool/main/q/qt6-webengine/libqt6webenginecore6_6.11.2-1_amd64.deb

Package: qt6-svg-plugins
Version: 6.11.2-1
Filename: pool/main/q/qt6-svg/qt6-svg-plugins_6.11.2-1_amd64.deb
"""


class TestDrafter(unittest.TestCase):
    def test_suite_ranking_and_sources(self):
        self.assertTrue(needs_bundle_libc("forky", "trixie"))
        self.assertFalse(needs_bundle_libc("trixie", "trixie"))
        self.assertFalse(needs_bundle_libc("bookworm", "trixie"))
        self.assertTrue(needs_bundle_libc("sid", "trixie"))

        forky_srcs = default_sources_for_dist("forky")
        self.assertEqual(len(forky_srcs), 1)
        self.assertIn(" forky ", forky_srcs[0])

        trixie_srcs = default_sources_for_dist("trixie")
        self.assertEqual(len(trixie_srcs), 4)
        self.assertTrue(any("trixie-security" in s for s in trixie_srcs))

    def test_detect_host_dist_from_os_release(self):
        with tempfile.TemporaryDirectory() as td:
            osr = Path(td) / "os-release"
            osr.write_text('PRETTY_NAME="Debian GNU/Linux 13 (trixie)"\nVERSION_CODENAME=trixie\n', encoding="utf-8")
            self.assertEqual(detect_host_dist(osr), "trixie")

    def test_draft_transitional_gtk3_cross_release(self):
        idx = AptIndex()
        idx.add_entries(parse_packages_text(FORKY_SAMPLE_INDEX, base_url="https://deb.debian.org/debian"))
        repo_root = Path(__file__).resolve().parent.parent

        result = draft_recipe_from_index(
            index=idx,
            package_name="hardinfo",
            dist="forky",
            host_dist="trixie",
            sources=default_sources_for_dist("forky"),
            excludedeblist_path=repo_root / "data/excludedeblist",
            excludelist_path=repo_root / "data/excludelist",
        )
        self.assertEqual(result.resolved_package, "hardinfo2")
        self.assertTrue(result.bundle_libc)
        self.assertIn("GTK3", result.detected_toolkits)
        self.assertIn("C++", result.detected_toolkits)
        self.assertTrue(any("Transitional package" in n for n in result.notes))

        # Must parse cleanly through pydeb2ai's strict schema validator
        parsed = load_recipe_text(result.yaml_text)
        self.assertEqual(parsed.app, "hardinfo2")
        self.assertTrue(parsed.bundle_libc)
        self.assertIn("hardinfo2", parsed.ingredients.packages)
        self.assertIn("librsvg2-common", parsed.ingredients.packages)
        # v1.0.48: no hand-written ABI overrides; the build's host check keeps what's needed.
        self.assertNotIn("libstdc++6", parsed.ingredients.include_debs)
        self.assertNotIn("libstdc++.so.6", parsed.ingredients.include_libs)
        self.assertTrue(any("host check" in n for n in result.notes))
        # v1.0.53: data/excludedeblist covers Mesa, GnuPG and procps, so the draft no
        # longer repeats them in exclude:.
        self.assertNotIn("mesa-libgallium", parsed.ingredients.exclude)
        self.assertNotIn("gnupg", parsed.ingredients.exclude)
        self.assertNotIn("procps", parsed.ingredients.exclude)

    def test_draft_qt6_webengine_and_native_mode(self):
        idx = AptIndex()
        idx.add_entries(parse_packages_text(FORKY_SAMPLE_INDEX, base_url="https://deb.debian.org/debian"))

        res_cross = draft_recipe_from_index(
            index=idx,
            package_name="myqtapp",
            dist="forky",
            host_dist="trixie",
            sources=default_sources_for_dist("forky"),
        )
        parsed = load_recipe_text(res_cross.yaml_text)
        self.assertTrue(parsed.bundle_libc)
        # v1.0.59: the build sets the Qt6 paths itself (qt.conf + qt6_env_defaults).
        self.assertNotIn("QT_PLUGIN_PATH", parsed.env)
        self.assertNotIn("QTWEBENGINEPROCESS_PATH", parsed.env)
        self.assertEqual(parsed.env.get("QTWEBENGINE_DISABLE_SANDBOX"), "1")
        self.assertIn("qt6-svg-plugins", parsed.ingredients.packages)

        res_native = draft_recipe_from_index(
            index=idx,
            package_name="myqtapp",
            dist="trixie",
            host_dist="trixie",
            sources=default_sources_for_dist("trixie"),
        )
        parsed_native = load_recipe_text(res_native.yaml_text)
        self.assertFalse(parsed_native.bundle_libc)
        self.assertEqual(parsed_native.ingredients.include_debs, [])
        self.assertEqual(parsed_native.ingredients.include_libs, [])

    def test_cli_draft_flags_parse(self):
        args = build_parser().parse_args([
            "--draft", "hardinfo",
            "--dist", "forky",
            "--host", "trixie",
            "-o", "Hardinfo.yml",
        ])
        self.assertEqual(args.draft, "hardinfo")
        self.assertEqual(args.dist, "forky")
        self.assertEqual(args.host, "trixie")
        self.assertEqual(args.output, "Hardinfo.yml")



    def test_inspect_extracted_deb_and_relocation_generation(self):
        from pydeb2ai.drafter import inspect_extracted_deb
        idx = AptIndex()
        idx.add_entries(parse_packages_text(FORKY_SAMPLE_INDEX, base_url="https://deb.debian.org/debian"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/hardinfo2").write_bytes(b"\x7fELF...\x00/usr/share/hardinfo2/pixmaps\x00")
            mod_dir = root / "usr/lib/x86_64-linux-gnu/hardinfo2/modules"
            mod_dir.mkdir(parents=True)
            (mod_dir / "computer.so").write_bytes(b"\x7fELF...\x00/usr/lib/x86_64-linux-gnu/hardinfo2\x00")
            (mod_dir / "devices.so").write_bytes(b"\x7fELF...\x00/usr/share/hardinfo2\x00")
            (root / "usr/share/applications").mkdir(parents=True)
            (root / "usr/share/applications/hardinfo2.desktop").write_text("[Desktop Entry]\nIcon=hardinfo2\n", encoding="utf-8")

            insp = inspect_extracted_deb(root, "hardinfo2")
            self.assertEqual(len(insp.hardcoded_usr_paths), 3)
            self.assertEqual(insp.desktop_icons, ["hardinfo2"])

            # Cross-release: emits targeted binpatch_files (implies AppRun cd "$HERE/usr")
            res_cross = draft_recipe_from_index(
                index=idx,
                package_name="hardinfo",
                dist="forky",
                host_dist="trixie",
                sources=default_sources_for_dist("forky"),
                inspection=insp,
            )
            parsed_cross = load_recipe_text(res_cross.yaml_text)
            self.assertFalse(parsed_cross.binpatch)
            self.assertEqual(
                parsed_cross.binpatch_files,
                ["usr/bin/hardinfo2", "usr/lib/x86_64-linux-gnu/hardinfo2/modules/*.so"],
            )
            self.assertTrue(parsed_cross.effective_chdir_usr)
            self.assertTrue(parsed_cross.prune_docs)
            self.assertEqual(parsed_cross.script, [])

            # Native: the same targeted binpatch_files since v1.1.3 (was binpatch: true)
            res_native = draft_recipe_from_index(
                index=idx,
                package_name="hardinfo",
                dist="trixie",
                host_dist="trixie",
                sources=default_sources_for_dist("trixie"),
                inspection=insp,
            )
            parsed_native = load_recipe_text(res_native.yaml_text)
            self.assertFalse(parsed_native.binpatch)
            self.assertEqual(parsed_native.binpatch_files, parsed_cross.binpatch_files)
            self.assertTrue(parsed_native.effective_chdir_usr)



    def test_draft_excludes_pkexec_and_polkitd_with_sudo_note(self):
        admin_index = """Package: grub-customizer
Version: 5.2.5-1
Filename: pool/main/g/grub-customizer/grub-customizer_5.2.5-1_amd64.deb
Depends: libgtk-3-0t64, pkexec

Package: libgtk-3-0t64
Version: 3.24.49-3
Filename: pool/main/g/gtk+3.0/libgtk-3-0t64_3.24.49-3_amd64.deb

Package: pkexec
Version: 126-2
Filename: pool/main/p/policykit-1/pkexec_126-2_amd64.deb
Depends: polkitd

Package: polkitd
Version: 126-2
Filename: pool/main/p/policykit-1/polkitd_126-2_amd64.deb
"""
        idx = AptIndex()
        idx.add_entries(parse_packages_text(admin_index, base_url="https://deb.debian.org/debian"))

        result = draft_recipe_from_index(
            index=idx,
            package_name="grub-customizer",
            dist="trixie",
            host_dist="trixie",
            sources=default_sources_for_dist("trixie"),
        )
        parsed = load_recipe_text(result.yaml_text)
        self.assertIn("pkexec", parsed.ingredients.exclude)
        self.assertIn("polkitd", parsed.ingredients.exclude)
        self.assertTrue(any("sudo -E" in n for n in result.notes))
        self.assertIn("sudo -E", result.yaml_text)



    def test_draft_gstreamer_plugins_emits_include_debs_and_env(self):
        from pydeb2ai.apt import AptIndex, PackageEntry
        from pydeb2ai.drafter import draft_recipe_from_index

        idx = AptIndex()
        idx.add_entries([
            PackageEntry(
                name="brasero",
                version="3.12.3-4",
                filename="pool/main/b/brasero/brasero_3.12.3-4_amd64.deb",
                depends=[["gstreamer1.0-plugins-base"], ["gstreamer1.0-plugins-good"]],
            ),
            PackageEntry(
                name="gstreamer1.0-plugins-base",
                version="1.26.2-1",
                filename="pool/main/g/gst-plugins-base1.0/gstreamer1.0-plugins-base_1.26.2-1_amd64.deb",
            ),
            PackageEntry(
                name="gstreamer1.0-plugins-good",
                version="1.26.2-1",
                filename="pool/main/g/gst-plugins-good1.0/gstreamer1.0-plugins-good_1.26.2-1_amd64.deb",
            ),
        ])
        res = draft_recipe_from_index(
            index=idx,
            package_name="brasero",
            dist="trixie",
            host_dist="trixie",
            sources=["deb https://deb.debian.org/debian trixie main"],
        )
        self.assertIn("GStreamer", res.detected_toolkits)
        self.assertIn('GST_PLUGIN_SYSTEM_PATH_1_0: "$HERE/usr/lib/x86_64-linux-gnu/gstreamer-1.0"', res.yaml_text)
        self.assertIn('GST_REGISTRY_1_0: "/tmp/brasero-gst-registry.bin"', res.yaml_text)
        self.assertIn("include_debs:", res.yaml_text)
        self.assertIn("    - gstreamer1.0-plugins-good", res.yaml_text)



    def test_draft_cross_release_gtk4_leaves_wayland_to_host_check(self):
        from pydeb2ai.apt import AptIndex, PackageEntry
        from pydeb2ai.drafter import draft_recipe_from_index

        idx = AptIndex()
        idx.add_entries([
            PackageEntry(
                name="geeqie",
                version="1:3.1-1",
                filename="pool/universe/g/geeqie/geeqie_3.1-1_amd64.deb",
                depends=[["libgtk-4-1"], ["libstdc++6"]],
            ),
            PackageEntry(
                name="libgtk-4-1",
                version="4.24.1+ds-1",
                filename="pool/main/g/gtk4/libgtk-4-1_4.24.1+ds-1_amd64.deb",
            ),
            PackageEntry(
                name="libstdc++6",
                version="16.2.0-3ubuntu1",
                filename="pool/main/g/gcc-16/libstdc++6_16.2.0-3ubuntu1_amd64.deb",
            ),
        ])
        res = draft_recipe_from_index(
            index=idx,
            package_name="geeqie",
            dist="forky",
            host_dist="trixie",
            sources=["deb https://deb.debian.org/debian forky main"],
        )
        self.assertTrue(res.bundle_libc)
        self.assertIn("GTK4", res.detected_toolkits)
        self.assertNotIn("libwayland-client.so.0", res.yaml_text)  # host check since v1.0.48



    def test_ubuntu_suite_ranking_and_sources(self):
        from pydeb2ai.drafter import default_sources_for_dist, needs_bundle_libc

        # Cross-distro Ubuntu on Debian always enables bundle_libc
        self.assertTrue(needs_bundle_libc("stonking", "trixie"))
        self.assertTrue(needs_bundle_libc("noble", "trixie"))
        # Same Ubuntu suite or older Ubuntu on newer Ubuntu
        self.assertFalse(needs_bundle_libc("stonking", "stonking"))
        self.assertFalse(needs_bundle_libc("noble", "stonking"))
        self.assertTrue(needs_bundle_libc("stonking", "noble"))

        amd64_srcs = default_sources_for_dist("stonking", deb_arch="amd64")
        self.assertEqual(len(amd64_srcs), 3)
        self.assertIn("http://archive.ubuntu.com/ubuntu stonking main restricted universe multiverse", amd64_srcs[0])
        self.assertIn("http://security.ubuntu.com/ubuntu stonking-security", amd64_srcs[2])

        arm64_srcs = default_sources_for_dist("stonking", deb_arch="arm64")
        self.assertEqual(len(arm64_srcs), 3)
        self.assertTrue(all("http://ports.ubuntu.com/ubuntu-ports" in s for s in arm64_srcs))


class TestDrafterV1029(unittest.TestCase):
    """v1.0.29: libexec helpers -> wrap_bins, GStreamer playback plugins for apps without any."""

    def _gthumb_index(self, extra_depends=None):
        from pydeb2ai.apt import AptIndex, PackageEntry
        names = ["libgtk-4-1", "libstdc++6", "libgstreamer1.0-0", "gstreamer1.0-plugins-base",
                 "gstreamer1.0-plugins-good", "gstreamer1.0-libav", "gstreamer1.0-gl",
                 "gstreamer1.0-pulseaudio", "gstreamer1.0-gtk4"]
        entries = [PackageEntry(
            name="gthumb", version="3:4.0.4-0build6~ubuntu26.04",
            filename="pool/main/g/gthumb/gthumb_4.0.4-0build6~ubuntu26.04_amd64.deb",
            depends=[["libgtk-4-1"], ["libstdc++6"], ["libgstreamer1.0-0"]] + (extra_depends or []),
        )]
        entries += [PackageEntry(name=n, version="1.0-1", filename=f"pool/main/x/{n}_1.0-1_amd64.deb")
                    for n in names]
        idx = AptIndex()
        idx.add_entries(entries)
        return idx

    def _draft(self, idx, dist="resolute", inspection=None):
        from pydeb2ai.drafter import draft_recipe_from_index
        return draft_recipe_from_index(
            index=idx, package_name="gthumb", dist=dist, host_dist="trixie" if dist != "trixie" else "trixie",
            sources=["deb http://archive.ubuntu.com/ubuntu resolute main"],
            excludedeblist_path=Path(__file__).resolve().parent.parent / "data/excludedeblist",
            inspection=inspection,
        )

    def test_cross_release_app_linking_gstreamer_gets_playback_plugins(self):
        from pydeb2ai.recipe import load_recipe_text
        res = self._draft(self._gthumb_index())
        recipe = load_recipe_text(res.yaml_text)
        for pkg in ("gstreamer1.0-plugins-base", "gstreamer1.0-plugins-good", "gstreamer1.0-libav",
                    "gstreamer1.0-gl", "gstreamer1.0-pulseaudio", "gstreamer1.0-gtk4"):
            self.assertIn(pkg, recipe.ingredients.packages)
        # Only plugins blocked by data/excludedeblist need include_debs.
        self.assertIn("gstreamer1.0-plugins-good", recipe.ingredients.include_debs)
        self.assertNotIn("gstreamer1.0-libav", recipe.ingredients.include_debs)
        # Under bundle_libc the build sets GST_* itself, so the draft stays minimal.
        self.assertNotIn("GST_", res.yaml_text)
        self.assertTrue(any("GStreamer playback plugins added" in n for n in res.notes))

    def test_no_playback_plugins_when_already_depended_on(self):
        from pydeb2ai.recipe import load_recipe_text
        # v1.1.8: native drafts get the playback set too (the bundled libgstreamer never
        # sees the host's plugins), with the GST_* paths spelled out.
        native_res = self._draft(self._gthumb_index(), dist="trixie")
        native = load_recipe_text(native_res.yaml_text)
        self.assertIn("gstreamer1.0-libav", native.ingredients.packages)
        self.assertIn("gstreamer1.0-plugins-base", native.ingredients.include_debs)
        self.assertIn("GST_PLUGIN_SYSTEM_PATH_1_0", native_res.yaml_text)
        own = load_recipe_text(self._draft(self._gthumb_index([["gstreamer1.0-plugins-good"]])).yaml_text)
        self.assertNotIn("gstreamer1.0-libav", own.ingredients.packages)
        self.assertIn("gstreamer1.0-plugins-good", own.ingredients.packages)

    def test_libexec_helpers_become_wrap_bins_under_bundle_libc(self):
        from pydeb2ai.drafter import inspect_extracted_deb
        from pydeb2ai.recipe import load_recipe_text
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for rel, data in (
                ("usr/libexec/gthumb/video-thumbnailer", b"\x7fELF helper"),
                ("usr/libexec/gthumb/run-me.sh", b"#!/bin/sh\n"),
                ("usr/libexec/glycin-loaders/2+/glycin-svg", b"\x7fELF loader"),
            ):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(data)
            inspection = inspect_extracted_deb(root, "gthumb")
        self.assertEqual(inspection.libexec_helpers, ["usr/libexec/gthumb/video-thumbnailer"])
        cross = load_recipe_text(self._draft(self._gthumb_index(), inspection=inspection).yaml_text)
        self.assertEqual(cross.wrap_bins, ["usr/libexec/gthumb/video-thumbnailer"])
        native = load_recipe_text(self._draft(self._gthumb_index(), dist="trixie", inspection=inspection).yaml_text)
        self.assertEqual(native.wrap_bins, [])


class TestDrafterSonnetV1031(unittest.TestCase):
    """v1.0.31: KDE apps using Sonnet get its spell-check backend plugins."""

    def _draft(self, kf):
        from pydeb2ai.apt import AptIndex, PackageEntry
        from pydeb2ai.drafter import draft_recipe_from_index
        core, qt, plugins = {
            6: ("libkf6sonnetcore6", "libqt6core6t64", "sonnet6-plugins"),
            5: ("libkf5sonnetcore5", "libqt5core5t64", "sonnet-plugins"),
        }[kf]
        idx = AptIndex()
        idx.add_entries([
            PackageEntry(name="kate", version="4:25.12.3-0ubuntu1",
                         filename="pool/universe/k/kate/kate_25.12.3-0ubuntu1_amd64.deb",
                         depends=[[qt], [core]]),
            PackageEntry(name=qt, version="6.10.2-1", filename=f"pool/main/q/{qt}_6.10.2-1_amd64.deb"),
            PackageEntry(name=core, version="6.20.0-1", filename=f"pool/main/k/{core}_6.20.0-1_amd64.deb"),
            PackageEntry(name=plugins, version="6.20.0-1", filename=f"pool/main/k/{plugins}_6.20.0-1_amd64.deb"),
        ])
        return draft_recipe_from_index(
            index=idx, package_name="kate", dist="resolute", host_dist="trixie",
            sources=["deb http://archive.ubuntu.com/ubuntu resolute main"],
        )

    def test_kf6_and_kf5_sonnet_plugins_are_added(self):
        self.assertIn("    - sonnet6-plugins", self._draft(6).yaml_text)
        self.assertIn("    - sonnet-plugins", self._draft(5).yaml_text)


class TestDrafterScriptBinpatchV1032(unittest.TestCase):
    """Script launchers with absolute data paths go into binpatch_files (Foliate)."""

    def test_gjs_launcher_with_bare_usr_share_is_detected(self):
        import tempfile
        from pydeb2ai.drafter import inspect_extracted_deb
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/foliate").write_text(
                "#!/usr/bin/gjs -m\n"
                "Gio.Resource.load(GLib.build_filenamev(['/usr/share', pkg.name, 'x.gresource']))\n")
            (root / "usr/bin/plain").write_text("#!/bin/sh\nexec \"$@\"\n")
            (root / "usr/bin/notes.txt").write_text("see /usr/share/doc\n")
            found = inspect_extracted_deb(root, "foliate").hardcoded_usr_paths
            # Only the script with a data path; not the clean script, not non-scripts.
            self.assertEqual(found, ["usr/bin/foliate"])


class TestDrafterAudacityV1033(unittest.TestCase):
    """Audacity 3.7.7 (resolute): dwz debug links and dlopen()ed libraries."""

    def _index(self, extra=()):
        from pydeb2ai.apt import PackageEntry
        names = ["libavformat61", "libavformat62", "libfoo0t64", "libasound2t64", "libbar2-3", "libgl1"]
        entries = [PackageEntry(name="audacity", version="3.7.7+dfsg-1",
                                filename="pool/universe/a/audacity/audacity_3.7.7+dfsg-1_amd64.deb",
                                depends=[["libgtk-3-0t64"], ["libstdc++6"]] + [[d] for d in extra])]
        entries += [PackageEntry(name=n, version="1.0-1", filename=f"pool/main/x/{n}_1.0-1_amd64.deb")
                    for n in names + ["libgtk-3-0t64", "libstdc++6"]]
        idx = AptIndex()
        idx.add_entries(entries)
        return idx

    def test_dwz_debug_link_is_not_a_hardcoded_path(self):
        from pydeb2ai.drafter import inspect_extracted_deb
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/lib/audacity").mkdir(parents=True)
            (root / "usr/bin").mkdir(parents=True)
            debuglink = b"\x00/usr/lib/debug/.dwz/x86_64-linux-gnu/audacity.debug\x00"
            (root / "usr/bin/audacity").write_bytes(b"\x7fELF" + debuglink)
            (root / "usr/lib/audacity/lib-files.so").write_bytes(b"\x7fELF" + debuglink + b"/usr/share/audacity\x00")
            insp = inspect_extracted_deb(root, "audacity")
        self.assertEqual(insp.hardcoded_usr_paths, ["usr/lib/audacity/lib-files.so"])

    def test_host_zoneinfo_is_not_a_hardcoded_path(self):
        """v1.0.54: a file whose only /usr strings are the host's zoneinfo is not listed."""
        # darktable's geotagging module reads the host's zone.tab; relocating the
        # string would point it into the AppDir, which has no tzdata.
        from pydeb2ai.drafter import inspect_extracted_deb
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plugins = root / "usr/lib/x86_64-linux-gnu/darktable/plugins/lighttable"
            plugins.mkdir(parents=True)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/darktable").write_bytes(b"\x7fELF")
            (plugins / "libgeotagging.so").write_bytes(
                b"\x7fELFB/usr/share/zoneineinfo/zone.tab\x00/usr/lib/zoneinf\x00")
            (plugins / "libother.so").write_bytes(
                b"\x7fELF/usr/share/zoneinfo/zone.tab\x00/usr/share/darktable\x00")
            insp = inspect_extracted_deb(root, "darktable")
        self.assertEqual(insp.hardcoded_usr_paths,
                         ["usr/lib/x86_64-linux-gnu/darktable/plugins/lighttable/libother.so"])

    def test_inspection_finds_plain_and_utf32_sonames(self):
        from pydeb2ai.drafter import inspect_extracted_deb
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "usr/lib/audacity/modules").mkdir(parents=True)
            (root / "usr/lib/audacity/lib-ffmpeg-support.so").write_bytes(
                b"\x7fELF\x00libc.so.6\x00libavformat.so.%d\x00")
            # wxWidgets L"..." literal: UTF-32LE, as in Audacity's mod-mp3.so.
            (root / "usr/lib/audacity/modules/mod-mp3.so").write_bytes(
                b"\x7fELF\x00" + "Only libmp3lame.so.0".encode("utf-32-le") + b"\x00" * 4)
            insp = inspect_extracted_deb(root, "audacity")
        self.assertEqual(insp.sonames, ["libavformat.so.%d", "libc.so.6", "libmp3lame.so.0"])

    def test_runtime_library_packages_mapping(self):
        from pydeb2ai.drafter import _runtime_library_packages
        sonames = ["libavformat.so.%d", "libfoo.so.0", "libbar2.so.3", "libasound.so.2",
                   "libGL.so.1", "libgtk-3.so.0", "libnothere.so.9"]
        got = _runtime_library_packages(self._index(), sonames, {"libgtk-3-0t64"},
                                        excl_debs={"libgl1"}, excl_libs={"libasound.so.2"})
        # Newest FFmpeg major, t64 and `-` naming; host-provided and unknown ones skipped.
        self.assertEqual(got, ["libavformat62", "libfoo0t64", "libbar2-3"])
        # An avformat already in the dependency tree is enough.
        got = _runtime_library_packages(self._index(), ["libavformat.so.%d"], {"libavformat61"}, None, None)
        self.assertEqual(got, [])

    def test_draft_adds_runtime_libraries_and_no_debuglink_binpatch(self):
        from pydeb2ai.drafter import DebInspection
        insp = DebInspection(sonames=["libavformat.so.%d", "libasound.so.2", "libstdc++.so.6"])
        res = draft_recipe_from_index(
            index=self._index(), package_name="audacity", dist="resolute", host_dist="trixie",
            sources=["deb http://archive.ubuntu.com/ubuntu resolute main universe"],
            excludedeblist_path=Path(__file__).resolve().parent.parent / "data/excludedeblist",
            excludelist_path=Path(__file__).resolve().parent.parent / "data/excludelist",
            inspection=insp,
        )
        recipe = load_recipe_text(res.yaml_text)
        self.assertIn("libavformat62", recipe.ingredients.packages)
        self.assertNotIn("libasound2t64", recipe.ingredients.packages)
        self.assertFalse(recipe.binpatch_files)
        self.assertIn("Runtime-loaded (dlopen) libraries added: libavformat62.", res.yaml_text)



class TestDrafterQmlV1034(unittest.TestCase):
    """v1.0.34: Qt6 apps with a QML UI got QML_IMPORT_PATH (Kdenlive); since v1.0.59 the
    build sets it (qt6_env_defaults), so no draft carries it."""

    def _draft(self, with_qml):
        from pydeb2ai.apt import AptIndex, PackageEntry
        from pydeb2ai.drafter import draft_recipe_from_index
        deps = [["libqt6core6t64"]] + ([["libqt6qml6"]] if with_qml else [])
        idx = AptIndex()
        idx.add_entries([
            PackageEntry(name="kdenlive", version="4:25.12.3-0ubuntu1.1",
                         filename="pool/universe/k/kdenlive/kdenlive_25.12.3-0ubuntu1.1_amd64.deb",
                         depends=deps),
            PackageEntry(name="libqt6core6t64", version="6.10.2-1", filename="pool/main/q/libqt6core6t64_6.10.2-1_amd64.deb"),
            PackageEntry(name="libqt6qml6", version="6.10.2-1", filename="pool/main/q/libqt6qml6_6.10.2-1_amd64.deb"),
        ])
        return draft_recipe_from_index(
            index=idx, package_name="kdenlive", dist="resolute", host_dist="trixie",
            sources=["deb http://archive.ubuntu.com/ubuntu resolute main"],
        )

    def test_qml_import_path_only_for_qml_apps(self):
        self.assertNotIn("QML_IMPORT_PATH", self._draft(True).yaml_text)
        self.assertNotIn("QML_IMPORT_PATH", self._draft(False).yaml_text)


class TestDrafterKdeV1035(unittest.TestCase):
    """v1.0.35: KF6 platform theme, Qt image formats, and Recommends left as comments."""

    def _draft(self):
        from pydeb2ai.apt import AptIndex, PackageEntry
        from pydeb2ai.drafter import draft_recipe_from_index
        names = ["libqt6core6t64", "libkf6iconthemes6", "plasma-integration", "qt6-image-formats-plugins",
                 "frei0r-plugins", "mediainfo", "breeze"]
        idx = AptIndex()
        idx.add_entries([
            PackageEntry(name="kdenlive", version="4:25.12.3-0ubuntu1.1",
                         filename="pool/universe/k/kdenlive/kdenlive_25.12.3-0ubuntu1.1_amd64.deb",
                         depends=[["libqt6core6t64"], ["libkf6iconthemes6"], ["breeze"]],
                         # breeze is already a dependency; missing-pkg is not in the index.
                         recommends=[["frei0r-plugins"], ["missing-pkg", "mediainfo"], ["breeze"]]),
        ] + [PackageEntry(name=n, version="1.0-1", filename=f"pool/main/x/{n}_1.0-1_amd64.deb") for n in names])
        return draft_recipe_from_index(
            index=idx, package_name="kdenlive", dist="resolute", host_dist="trixie",
            sources=["deb http://archive.ubuntu.com/ubuntu resolute main"],
            # Without data/extras (v1.1.24), which adds Kdenlive's Recommends outright.
            extras_path=Path("/nonexistent/extras"),
        )

    def test_platform_theme_image_formats_and_recommends(self):
        text = self._draft().yaml_text
        self.assertIn('QT_QPA_PLATFORMTHEME: "kde"', text)
        self.assertIn("    - plasma-integration", text)
        self.assertIn("    - qt6-image-formats-plugins", text)
        self.assertIn("    # - frei0r-plugins", text)
        self.assertIn("    # - mediainfo", text)
        self.assertNotIn("# - breeze", text)
        self.assertNotIn("missing-pkg", text)
        self.assertNotIn("    - frei0r-plugins", text)


class TestAptRecommendsV1035(unittest.TestCase):
    def test_recommends_parsed(self):
        from pydeb2ai.apt import parse_packages_text
        entry = parse_packages_text(
            "Package: kdenlive\nVersion: 1\nFilename: pool/k.deb\nDepends: melt\n"
            "Recommends: frei0r-plugins, mediainfo | foo,\n swh-plugins\n")[0]
        self.assertEqual(entry.recommends, [["frei0r-plugins"], ["mediainfo", "foo"], ["swh-plugins"]])

if __name__ == "__main__":
    unittest.main()


class TestDrafterAppPackagesV1039(unittest.TestCase):
    """v1.0.39: sibling packages, helpers outside bin dirs, same-source Recommends, QML imports."""

    def _index(self):
        entries = parse_packages_text(
            "Package: obs-studio\nSource: obs-studio\nVersion: 32.1.0-1\n"
            "Filename: pool/universe/o/obs-studio/obs-studio_32.1.0-1_amd64.deb\n"
            "Depends: libobs0t64, libqt6core6t64, libqt6qml6, libc6\nRecommends: obs-plugins, vlc\n\n"
            "Package: libobs0t64\nSource: obs-studio\nVersion: 32.1.0-1\n"
            "Filename: pool/universe/o/obs-studio/libobs0t64_32.1.0-1_amd64.deb\n\n"
            "Package: obs-plugins\nSource: obs-studio\nVersion: 32.1.0-1\n"
            "Filename: pool/universe/o/obs-studio/obs-plugins_32.1.0-1_amd64.deb\n\n"
            "Package: obs-studio-data\nSource: obs-studio\nVersion: 32.1.0-1\n"
            "Filename: pool/universe/o/obs-studio/obs-studio-data_32.1.0-1_all.deb\n\n"
            "Package: libobs-dev\nSource: obs-studio\nVersion: 32.1.0-1\n"
            "Filename: pool/universe/o/obs-studio/libobs-dev_32.1.0-1_amd64.deb\n\n"
            "Package: vlc\nVersion: 3.0-1\nFilename: pool/universe/v/vlc/vlc_3.0-1_amd64.deb\n\n"
            "Package: libqt6core6t64\nSource: qt6-base (6.10.2-1)\nVersion: 6.10.2-1\n"
            "Filename: pool/main/q/qt6-base/libqt6core6t64_6.10.2-1_amd64.deb\n\n"
            "Package: libqt6qml6\nVersion: 6.10.2-1\nFilename: pool/main/q/libqt6qml6_6.10.2-1_amd64.deb\n\n"
            "Package: qml6-module-qtquick\nVersion: 6.10.2-1\nFilename: pool/main/q/q1_6.10.2-1_amd64.deb\n\n"
            "Package: qml6-module-qtquick-controls\nVersion: 6.10.2-1\nFilename: pool/main/q/q2_6.10.2-1_amd64.deb\n\n"
            "Package: qml6-module-qtqml\nVersion: 6.10.2-1\nFilename: pool/main/q/q3_6.10.2-1_amd64.deb\n\n"
            "Package: libc6\nVersion: 2.43-1\nFilename: pool/main/g/glibc/libc6_2.43-1_amd64.deb\n",
            base_url="http://archive.ubuntu.com/ubuntu",
        )
        idx = AptIndex()
        idx.add_entries(entries)
        return idx

    def test_source_field_parsed(self):
        idx = self._index()
        self.assertEqual(idx.select_best("libqt6core6t64")[0].source, "qt6-base")
        self.assertEqual(idx.select_best("libc6")[0].source, "libc6")

    def test_app_source_packages(self):
        from pydeb2ai.drafter import _collect_transitive_deps, app_source_packages
        idx = self._index()
        entry = idx.select_best("obs-studio")[0]
        # -dev and _all.deb siblings are skipped; vlc is another source.
        self.assertEqual(app_source_packages(idx, entry, _collect_transitive_deps(idx, entry)),
                         ["libobs0t64", "obs-plugins"])
        # v1.1.21: the _all.deb siblings on their own, for the typelibs their scripts ask for.
        deps = _collect_transitive_deps(idx, entry) | {"obs-studio-data"}
        self.assertEqual(app_source_packages(idx, entry, deps, data=True), ["obs-studio-data"])
        self.assertNotIn("obs-studio-data", app_source_packages(idx, entry, deps))

    def _inspection(self, td):
        from pydeb2ai.drafter import inspect_extracted_deb
        root = Path(td)
        elf = Path(_SAMPLE).read_bytes().replace(b"/usr", b"/opt")  # a program with no /usr strings
        files = {
            "usr/lib/x86_64-linux-gnu/libobs.so.30": b"\x7fELF\x00/usr/share/obs/libobs/\x00",
            "usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg.so":
                b"\x7fELF\x00/usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg/obs-ffmpeg-mux\x00",
            "usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg/obs-ffmpeg-mux": elf,
            "usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/blur/blur": elf,
            "usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/sharpen/sharpen": elf,
            "usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/foggify/foggify.py": b"#!/usr/bin/python3\n",
            "usr/share/obs/qml/Main.qml": "import QtQuick 2.15\nimport QtQuick.Controls as QQC2\n"
                                          "import org.example.own 1.0\n  import QtQml.Models\n".encode(),
        }
        for rel, data in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
            os.chmod(root / rel, 0o755 if data is elf else 0o644)
        return inspect_extracted_deb(root, "obs-studio")

    @unittest.skipUnless(_SAMPLE, "needs a dynamic host program")
    def test_inspection_and_draft(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._inspection(td)
        self.assertEqual(insp.hardcoded_usr_paths, [
            "usr/lib/x86_64-linux-gnu/libobs.so.30",
            "usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg.so"])
        self.assertIn("usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg/obs-ffmpeg-mux", insp.other_helpers)
        self.assertNotIn("usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/foggify/foggify.py", insp.other_helpers)
        self.assertEqual(insp.qml_imports, ["QtQml.Models", "QtQuick", "QtQuick.Controls", "org.example.own"])

        res = draft_recipe_from_index(index=self._index(), package_name="obs-studio", dist="resolute",
                                      host_dist="trixie", sources=default_sources_for_dist("resolute"),
                                      inspection=insp)
        recipe = load_recipe_text(res.yaml_text)
        self.assertEqual(recipe.binpatch_files, [
            "usr/lib/x86_64-linux-gnu/libobs.so.30",
            "usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg.so"])
        self.assertIn("  # has /usr/share/obs", res.yaml_text)
        self.assertEqual(recipe.wrap_bins, [
            "usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/*/*",
            "usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg/obs-ffmpeg-mux"])
        pkgs = recipe.ingredients.packages
        # Same-source Recommend added, other Recommends stay commented out.
        self.assertIn("obs-plugins", pkgs)
        self.assertNotIn("vlc", pkgs)
        self.assertIn("    # - vlc", res.yaml_text)
        # QtQml.Models falls back to qml6-module-qtqml; the app's own module matches nothing.
        for p in ("qml6-module-qtquick", "qml6-module-qtquick-controls", "qml6-module-qtqml"):
            self.assertIn(p, pkgs)
        self.assertTrue(any("QML modules" in n for n in res.notes))

    def test_relocation_never_globs_shared_lib_dir(self):
        from pydeb2ai.drafter import _collapse_relocation_targets
        self.assertEqual(
            _collapse_relocation_targets(["usr/lib/x86_64-linux-gnu/liba.so", "usr/lib/x86_64-linux-gnu/libb.so",
                                          "usr/lib/x86_64-linux-gnu/app/m1.so", "usr/lib/x86_64-linux-gnu/app/m2.so"]),
            ["usr/lib/x86_64-linux-gnu/liba.so", "usr/lib/x86_64-linux-gnu/libb.so",
             "usr/lib/x86_64-linux-gnu/app/*.so"])

    def test_helper_globs(self):
        from pydeb2ai.drafter import _collapse_helper_targets
        self.assertEqual(_collapse_helper_targets([
            "usr/lib/x86_64-linux-gnu/app/tool",
            "usr/lib/x86_64-linux-gnu/app/ext/x/a", "usr/lib/x86_64-linux-gnu/app/ext/x/b",
            "usr/lib/x86_64-linux-gnu/app/plug-ins/p/p", "usr/lib/x86_64-linux-gnu/app/plug-ins/q/q",
        ]), ["usr/lib/x86_64-linux-gnu/app/ext/x/*", "usr/lib/x86_64-linux-gnu/app/tool",
             "usr/lib/x86_64-linux-gnu/app/plug-ins/*/*"])

    def test_vlc_is_not_a_runtime_library(self):
        from pydeb2ai.drafter import _runtime_library_packages
        idx = AptIndex()
        idx.add_entries(parse_packages_text("Package: libvlc5\nVersion: 3.0-1\nFilename: pool/v/libvlc5_3.0-1_amd64.deb\n"))
        self.assertEqual(_runtime_library_packages(idx, ["libvlc.so.5"], set(), None, None), [])


class TestDrafterPythonRecommendsV1040(unittest.TestCase):
    """v1.0.40: Python module Recommends are added; libgcrypt20 keeps libgpg-error0 bundled."""

    def _draft(self, depends):
        from pydeb2ai.apt import AptIndex, PackageEntry
        from pydeb2ai.drafter import draft_recipe_from_index
        names = ["python3", "python3-minimal", "libgcrypt20", "python3-lxml", "python3-numpy", "aspell"]
        idx = AptIndex()
        idx.add_entries([
            PackageEntry(name="inkscape", version="1.4.3-0ubuntu2",
                         filename="pool/universe/i/inkscape/inkscape_1.4.3-0ubuntu2_amd64.deb",
                         depends=depends,
                         recommends=[["aspell"], ["python3-lxml"], ["missing-pkg", "python3-numpy"],
                                     ["python3-missing"]]),
        ] + [PackageEntry(name=n, version="1.0-1", filename=f"pool/main/x/{n}_1.0-1_amd64.deb") for n in names])
        return draft_recipe_from_index(
            index=idx, package_name="inkscape", dist="resolute", host_dist="trixie",
            sources=["deb http://archive.ubuntu.com/ubuntu resolute main"],
        )

    def test_python_recommends_and_gpg_error(self):
        res = self._draft([["python3"], ["libgcrypt20"]])
        parsed = load_recipe_text(res.yaml_text)
        pkgs = parsed.ingredients.packages
        self.assertIn("python3-lxml", pkgs)
        self.assertIn("python3-numpy", pkgs)
        self.assertNotIn("python3-missing", res.yaml_text)
        self.assertNotIn("aspell", pkgs)
        self.assertIn("    # - aspell", res.yaml_text)
        # v1.0.48: the build's host check bundles libgpg-error0 when the host's is too old.
        self.assertNotIn("libgpg-error0", parsed.ingredients.include_debs)
        self.assertNotIn("libgpg-error.so.0", parsed.ingredients.include_libs)

    def test_no_python_no_gcrypt(self):
        res = self._draft([["libc6"]])
        parsed = load_recipe_text(res.yaml_text)
        self.assertNotIn("python3-lxml", parsed.ingredients.packages)
        self.assertIn("    # - python3-lxml", res.yaml_text)
        self.assertNotIn("libgpg-error0", parsed.ingredients.include_debs)


class TestDrafterPythonImportsV1041(unittest.TestCase):
    """v1.0.41: modules the app's own scripts import become python3-* packages; no ROCm HIP."""

    def _tree(self, td):
        from pydeb2ai.drafter import inspect_extracted_deb
        root = Path(td)
        files = {
            "usr/lib/blender/scripts/addons_core/io_scene_gltf2/blender/exp.py":
                "import os\nimport numpy as np\nfrom . import x\n",
            "usr/lib/blender/scripts/modules/_bpy_internal/http/downloader.py":
                "import requests\nimport urllib3.util.retry\nimport bpy\n",
            "usr/lib/blender/scripts/modules/blend_render_info.py":
                "def f():\n    try:\n        import zstandard\n    except ImportError:\n        pass\n",
            "usr/lib/blender/scripts/addons_core/io_mesh_uv_layout/export_uv_png.py":
                "def g():\n    import OpenImageIO as oiio\n    import numpy\n",
            # The app's own module named like an unrelated python3-barcode.
            "usr/share/app/extensions/barcode/__init__.py": "",
            "usr/share/app/extensions/render_barcode.py": "from barcode import get\n",
            # Test-only imports are ignored.
            "usr/share/app/extensions/inkex/tester/decorators.py": "import pytest\n",
            "usr/share/app/tests/test_x.py": "import hypothesis\n",
        }
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        return inspect_extracted_deb(root, "blender")

    def _index(self, deps):
        idx = AptIndex()
        names = ["python3", "python3-minimal", "python3-numpy", "python3-requests", "python3-urllib3",
                 "python3-zstandard", "python3-openimageio", "python3-barcode", "python3-pytest",
                 "python3-hypothesis", "python3-bpy-missing", "libamdhip64-7", "libdecor-0-0"]
        idx.add_entries(parse_packages_text("\n".join(
            f"Package: {n}\nVersion: 1.0-1\nFilename: pool/main/x/{n}_1.0-1_amd64.deb\n" for n in names)))
        idx.add_entries(parse_packages_text(
            "Package: blender\nVersion: 5.0.1+dfsg-1ubuntu1\n"
            "Filename: pool/universe/b/blender/blender_5.0.1+dfsg-1ubuntu1_amd64.deb\n"
            f"Depends: {deps}\n"))
        return idx

    def test_scan_python_imports(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td)
        self.assertEqual(sorted(insp.python_imports), ["bpy", "numpy", "requests", "urllib3"])
        self.assertEqual(sorted(insp.python_optional_imports), ["OpenImageIO", "zstandard"])
        # v1.0.42: each module names the first file importing it (for the draft log).
        self.assertEqual(insp.python_imports["requests"],
                         "usr/lib/blender/scripts/modules/_bpy_internal/http/downloader.py")

    def test_draft_adds_imported_modules(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td)
        res = draft_recipe_from_index(index=self._index("python3, libpython3.14"), package_name="blender",
                                      dist="resolute", host_dist="trixie",
                                      sources=default_sources_for_dist("resolute"), inspection=insp)
        pkgs = load_recipe_text(res.yaml_text).ingredients.packages
        for p in ("python3-numpy", "python3-requests", "python3-urllib3"):
            self.assertIn(p, pkgs)
        for p in ("python3-barcode", "python3-pytest", "python3-hypothesis", "python3-zstandard"):
            self.assertNotIn(p, pkgs)
        self.assertIn("    # - python3-openimageio", res.yaml_text)
        self.assertIn("    # - python3-zstandard", res.yaml_text)
        self.assertTrue(any("scripts import added" in n for n in res.notes))

    def test_draft_logs_importing_file(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td)
        with self.assertLogs("pydeb2ai.drafter", level="INFO") as cm:
            draft_recipe_from_index(index=self._index("python3, libpython3.14"), package_name="blender",
                                    dist="resolute", host_dist="trixie",
                                    sources=default_sources_for_dist("resolute"), inspection=insp)
        self.assertTrue(any("added python3-numpy (`numpy` imported by usr/lib/blender/scripts/addons_core/"
                            "io_scene_gltf2/blender/exp.py)" in m for m in cm.output), cm.output)
        self.assertTrue(any("suggested python3-zstandard" in m for m in cm.output), cm.output)

    def test_no_python_modules_without_python(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td)
        res = draft_recipe_from_index(index=self._index("libc6"), package_name="blender",
                                      dist="resolute", host_dist="trixie",
                                      sources=default_sources_for_dist("resolute"), inspection=insp)
        self.assertNotIn("python3-numpy", res.yaml_text)

    def test_rocm_hip_is_not_a_runtime_library(self):
        from pydeb2ai.drafter import _runtime_library_packages
        idx = self._index("libc6")
        self.assertEqual(
            _runtime_library_packages(idx, ["libamdhip64.so.7", "libdecor-0.so.0"], set(), None, None),
            ["libdecor-0-0"])


class TestDrafterLoaderInBinV1044(unittest.TestCase):
    """v1.0.44: --draft adds `loader_in_bin: true` when the app looks up its own executable."""

    def _index(self):
        from pydeb2ai.apt import PackageEntry
        idx = AptIndex()
        idx.add_entries([PackageEntry(name="krita", version="1:6.0.1-1", source="krita",
                                      filename="pool/universe/k/krita/krita_6.0.1-1_amd64.deb",
                                      depends=[["libc6"]])])
        return idx

    def _tree(self, td, files):
        from pydeb2ai.drafter import inspect_extracted_deb
        root = Path(td)
        for rel, data in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(data)
        return inspect_extracted_deb(root, "krita")

    def _draft(self, insp, dist="resolute"):
        return draft_recipe_from_index(index=self._index(), package_name="krita", dist=dist,
                                       host_dist="trixie", sources=default_sources_for_dist(dist),
                                       inspection=insp)

    def test_self_exe_signals_found_in_elf_files_only(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td, {
                "usr/bin/krita": b"\x7fELF ..._ZN16QCoreApplication18applicationDirPathEv...",
                "usr/lib/x86_64-linux-gnu/libkritaui.so.21": b"\x7fELF applicationFilePath",
                "usr/lib/x86_64-linux-gnu/libother.so.1": b"\x7fELF nothing here",
                "usr/bin/blender": b"\x7fELF readlink /proc/self/exe",
                "usr/bin/script": b"#!/bin/sh\nreadlink /proc/self/exe\n",
            })
        self.assertEqual(insp.self_exe_files, ["usr/bin/blender", "usr/bin/krita",
                                               "usr/lib/x86_64-linux-gnu/libkritaui.so.21"])

    def test_draft_adds_loader_in_bin_under_bundle_libc(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td, {"usr/bin/krita": b"\x7fELF applicationDirPath"})
        with self.assertLogs("pydeb2ai.drafter", level="INFO") as cm:
            res = self._draft(insp)
        self.assertTrue(load_recipe_text(res.yaml_text).loader_in_bin)
        self.assertIn("# The app looks up its own executable (usr/bin/krita),", res.yaml_text)
        self.assertTrue(any("loader_in_bin (own executable looked up by usr/bin/krita)" in m
                            for m in cm.output), cm.output)

    def test_no_loader_in_bin_when_native_or_not_needed(self):
        with tempfile.TemporaryDirectory() as td:
            insp = self._tree(td, {"usr/bin/krita": b"\x7fELF applicationDirPath"})
            plain = self._tree(td + "/plain", {"usr/bin/krita": b"\x7fELF plain"})
        self.assertFalse(load_recipe_text(self._draft(insp, dist="trixie").yaml_text).loader_in_bin)
        self.assertFalse(load_recipe_text(self._draft(plain).yaml_text).loader_in_bin)
        self.assertFalse(load_recipe_text(self._draft(None).yaml_text).loader_in_bin)

    def test_sibling_packages_merge_self_exe_files(self):
        from pydeb2ai.drafter import DebInspection
        insp = DebInspection(self_exe_files=["usr/bin/obs"])
        insp.merge(DebInspection(self_exe_files=["usr/lib/x86_64-linux-gnu/libobs.so.30", "usr/bin/obs"]))
        self.assertEqual(insp.self_exe_files, ["usr/bin/obs", "usr/lib/x86_64-linux-gnu/libobs.so.30"])
