import unittest
from pydeb2ai.recipe import RecipeError, load_recipe_text


class TestRecipe(unittest.TestCase):
    def test_inline_comments_and_url_fragments(self):
        yml = r"""
app: qgis # main app
ingredients:
  dist: trixie # Debian 13
  sources:
    - deb https://example.com/repo#frag trixie main # inline comment
  exclude:
    - libllvm19 # compiler bloat
    # standalone comment
    - libz3-4   # solver
script:
  - printf '%s\n' '#!/bin/sh' > AppRun # keep shell line intact
  - python3 -c 'f = lambda m: m.group(1)'
"""
        r = load_recipe_text(yml)
        self.assertEqual(r.app, "qgis")
        self.assertEqual(r.ingredients.dist, "trixie")
        self.assertEqual(r.ingredients.sources, ["deb https://example.com/repo#frag trixie main"])
        self.assertEqual(r.ingredients.exclude, ["libllvm19", "libz3-4"])
        self.assertIn("#!/bin/sh", r.script[0])
        self.assertIn("lambda m: m.group(1)", r.script[1])

    def test_catches_unindented_exclude(self):
        bad_yml = """
app: qgis
ingredients:
  dist: trixie
exclude:
  - libllvm19
"""
        with self.assertRaises(RecipeError) as ctx:
            load_recipe_text(bad_yml)
        self.assertIn("exclude", str(ctx.exception))
        self.assertIn("ingredients:", str(ctx.exception))

    def test_multiline_block_scalar_and_env(self):
        yml = """
app: myapp
bundle_libc: true
env:
  QGIS_PREFIX_PATH: "$HERE/usr"
  PYTHONWARNINGS: ignore::SyntaxWarning
ingredients:
  dist: trixie
  packages:
    - myapp
script:
  - |
    echo "line 1"
    echo "line 2"
"""
        r = load_recipe_text(yml)
        self.assertTrue(r.bundle_libc)
        self.assertEqual(r.env["QGIS_PREFIX_PATH"], "$HERE/usr")
        self.assertEqual(r.env["PYTHONWARNINGS"], "ignore::SyntaxWarning")
        self.assertEqual(len(r.script), 1)
        self.assertIn('echo "line 1"\necho "line 2"', r.script[0])

    def test_output_override_key_and_packager_resolution(self):
        from pathlib import Path
        from pydeb2ai.packager import resolve_output_target
        from pydeb2ai.cli import build_parser

        rec = load_recipe_text("app: font-manager\noutput: ./builds/FontManager.AppImage\n")
        self.assertEqual(rec.output, "./builds/FontManager.AppImage")

        start = Path("/tmp/work")
        default_out = start / "out"
        d_dir, d_file = resolve_output_target(None, default_out, start)
        self.assertEqual(d_dir, default_out)
        self.assertIsNone(d_file)

        f_dir, f_file = resolve_output_target("./builds/FontManager.AppImage", default_out, start)
        self.assertEqual(f_dir, start / "builds")
        self.assertEqual(f_file, start / "builds/FontManager.AppImage")

        dir_only, dir_file = resolve_output_target("./custom_out/", default_out, start)
        self.assertEqual(dir_only, start / "custom_out")
        self.assertIsNone(dir_file)

        args = build_parser().parse_args(["-o", "./out/Custom.AppImage", "Font-Manager.yml"])
        self.assertEqual(args.output, "./out/Custom.AppImage")



    def test_example_recipe_parses_cleanly(self):
        from pathlib import Path
        from pydeb2ai.recipe import load_recipe_file
        example_path = Path(__file__).resolve().parents[1] / "examples" / "example.yml"
        self.assertTrue(example_path.is_file(), f"Missing {example_path}")
        recipe = load_recipe_file(example_path)
        self.assertEqual(recipe.app, "example-app")
        self.assertTrue(recipe.bundle_libc)
        self.assertIn("QT_PLUGIN_PATH", recipe.env)
        self.assertIn("pdfarranger", recipe.ingredients.packages)
        # Doc trimming moved from script: into prune_docs: in v1.0.27.
        self.assertTrue(recipe.prune_docs)
        self.assertGreaterEqual(len(recipe.script), 2)
        self.assertEqual(len(recipe.post_script), 1)



    def test_warns_on_outer_quoted_script_line(self):
        from pydeb2ai.recipe import load_recipe_text
        yml = """
app: demo
script:
  - '[ -f foo ] && echo bar'
"""
        with self.assertLogs("pydeb2ai.recipe", level="WARNING") as cm:
            load_recipe_text(yml)
        self.assertTrue(any("outer ' quotes" in m for m in cm.output))


    def test_verified_yml_recipes_parse_cleanly(self):
        from pathlib import Path
        verified_dir = Path(__file__).resolve().parent.parent / "verified_yml"
        ymls = sorted(verified_dir.rglob("*.yml"))
        self.assertEqual(len(ymls), 111)
        for yml in ymls:
            recipe = load_recipe_text(yml.read_text(encoding="utf-8"))
            self.assertTrue(recipe.app, f"Missing app in {yml}")



    def test_runtime_key_and_cli_flags(self):
        from pydeb2ai.cli import build_parser

        r_default = load_recipe_text("app: demo\ningredients:\n  dist: trixie\n")
        self.assertEqual(r_default.runtime, "")

        r_uruntime = load_recipe_text("app: demo\nruntime: uruntime\ningredients:\n  dist: trixie\n")
        self.assertEqual(r_uruntime.runtime, "uruntime")

        with self.assertRaises(RecipeError):
            load_recipe_text("app: demo\nruntime: invalid_backend\ningredients:\n  dist: trixie\n")

        parser = build_parser()
        args_dwarfs = parser.parse_args(["--dwarfs", "Sigil.yml"])
        self.assertTrue(args_dwarfs.dwarfs)
        args_rt = parser.parse_args(["--runtime", "uruntime", "Sigil.yml"])
        self.assertEqual(args_rt.runtime, "uruntime")



    def test_wrap_bins_key_parsing(self):
        r_empty = load_recipe_text("app: demo\ningredients:\n  dist: trixie\n")
        self.assertEqual(r_empty.wrap_bins, [])

        r_list = load_recipe_text(
            "app: demo\nbundle_libc: true\nwrap_bins:\n  - mpv\n  - usr/libexec/helper\n"
        )
        self.assertEqual(r_list.wrap_bins, ["mpv", "usr/libexec/helper"])

        r_scalar = load_recipe_text("app: demo\nwrap_bins: ffmpeg\n")
        self.assertEqual(r_scalar.wrap_bins, ["ffmpeg"])

    def test_verified_yml_no_collapsed_backslash_continuations(self):
        import re
        from pathlib import Path

        verified_dir = Path(__file__).resolve().parent.parent / "verified_yml"
        for yml in sorted(verified_dir.rglob("*.yml")):
            text = yml.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), 1):
                stripped = line.lstrip()
                if not stripped or stripped.startswith("#"):
                    continue
                code_part = re.split(r"\s+#", stripped, maxsplit=1)[0]
                self.assertIsNone(
                    re.search(r"\S {3,}\S", code_part),
                    f"Suspicious collapsed multi-space line in {yml.name}:{lineno}: {line!r}",
                )

        smplayer = verified_dir / "forky_on_trixy" / "Smplayer-forky.yml"
        sm_text = smplayer.read_text(encoding="utf-8")
        self.assertIn('ld-linux-x86-64.so.2" \\\n', sm_text)
        self.assertIn('lib/x86_64-linux-gnu" \\\n', sm_text)


class TestRecipeParserV1026(unittest.TestCase):
    """v1.0.26: flow sequences, env key validation, escapes, list-type checks."""

    def test_flow_sequences_become_lists(self):
        r = load_recipe_text(
            'app: demo\n'
            'wrap_bins: [mpv, "usr/libexec/my, helper"]  # comment\n'
            'ingredients:\n'
            '  exclude: []\n'
            "  packages: ['demo', other]\n"
        )
        self.assertEqual(r.wrap_bins, ["mpv", "usr/libexec/my, helper"])
        self.assertEqual(r.ingredients.exclude, [])
        self.assertEqual(r.ingredients.packages, ["demo", "other"])

    def test_flow_sequence_in_script_stays_raw_bash(self):
        r = load_recipe_text("app: demo\nscript: [ -f foo ] && echo bar\n")
        self.assertEqual(r.script, ["[ -f foo ] && echo bar"])

    def test_invalid_env_key_rejected_with_line(self):
        with self.assertRaises(RecipeError) as cm:
            load_recipe_text("app: demo\nenv:\n  GOOD: 1\n  BAD-NAME: x\n")
        self.assertIn("Line 4", str(cm.exception))
        self.assertIn("BAD-NAME", str(cm.exception))

    def test_double_quoted_escapes_decoded_in_one_pass(self):
        from pydeb2ai.recipe import _unquote
        self.assertEqual(_unquote(r'"C:\\dir\\"'), "C:\\dir\\")
        self.assertEqual(_unquote(r'"say \"hi\""'), 'say "hi"')
        self.assertEqual(_unquote(r'"a\tb\nc"'), "a\tb\nc")
        # Unknown escapes (shell-style) are preserved verbatim.
        self.assertEqual(_unquote(r'"cost \$5"'), "cost \\$5")
        self.assertEqual(_unquote("'it''s'"), "it's")

    def test_mapping_under_list_key_rejected(self):
        with self.assertRaises(RecipeError) as cm:
            load_recipe_text("app: demo\ningredients:\n  packages:\n    foo: bar\n")
        self.assertIn("ingredients.packages", str(cm.exception))
        self.assertIn("must be a list", str(cm.exception))

    def test_smplayer_wrap_bins_comment_syntax_now_parses(self):
        # The Smplayer-forky recipe documents `wrap_bins: [mpv]`; it must yield ["mpv"].
        self.assertEqual(load_recipe_text("app: smplayer\nwrap_bins: [mpv]\n").wrap_bins, ["mpv"])


class TestRecipeV1027(unittest.TestCase):
    """v1.0.27: prune_docs / binpatch_files / chdir_usr keys and migrated recipes."""

    def test_new_keys_parse_and_imply_chdir_usr(self):
        r = load_recipe_text(
            "app: demo\nbundle_libc: true\nprune_docs: true\n"
            "binpatch_files: [usr/bin/demo, 'usr/lib/x86_64-linux-gnu/demo/*.so']\n"
        )
        self.assertTrue(r.prune_docs)
        self.assertEqual(r.binpatch_files, ["usr/bin/demo", "usr/lib/x86_64-linux-gnu/demo/*.so"])
        self.assertFalse(r.chdir_usr)
        self.assertTrue(r.effective_chdir_usr)

        plain = load_recipe_text("app: demo\n")
        self.assertFalse(plain.prune_docs or plain.effective_chdir_usr)
        self.assertTrue(load_recipe_text("app: demo\nchdir_usr: true\n").effective_chdir_usr)
        self.assertTrue(load_recipe_text("app: demo\nbinpatch: true\n").effective_chdir_usr)

    def test_binpatch_files_rejects_mapping(self):
        with self.assertRaises(RecipeError):
            load_recipe_text("app: demo\nbinpatch_files:\n  usr: bin\n")

    def test_verified_recipes_use_declarative_keys(self):
        from pathlib import Path
        verified_dir = Path(__file__).resolve().parent.parent / "verified_yml"
        for yml in sorted(verified_dir.rglob("*.yml")):
            text = yml.read_text(encoding="utf-8")
            self.assertNotIn("EXEC_LINE=/i cd", text, f"{yml.name}: use binpatch_files:/chdir_usr: instead")
            self.assertNotIn(
                "rm -rf usr/share/doc usr/share/man usr/share/info usr/share/lintian usr/share/bug",
                text,
                f"{yml.name}: use prune_docs: true instead",
            )
        smplayer = load_recipe_text((verified_dir / "forky_on_trixy/Smplayer-forky.yml").read_text())
        self.assertEqual(smplayer.binpatch_files, ["usr/bin/smplayer"])
        self.assertTrue(smplayer.prune_docs and smplayer.effective_chdir_usr)
        # Htmldoc keeps usr/share/doc on purpose (its built-in help lives there).
        htmldoc = load_recipe_text((verified_dir / "forky_on_trixy/Htmldoc.yml").read_text())
        self.assertFalse(htmldoc.prune_docs)


class TestVerifiedGthumbResolute(unittest.TestCase):
    """v1.0.29: Gthumb-resolute relies on the build's automatic GStreamer handling."""

    def test_recipe_stays_minimal(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Gthumb-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertIn("deb https://ppa.launchpadcontent.net/ubuntuhandbook1/gthumb/ubuntu resolute main",
                      recipe.ingredients.sources)
        self.assertEqual(recipe.wrap_bins, ["usr/libexec/gthumb/video-thumbnailer"])
        # GST_* settings and the scanner wrapper now come from the build itself.
        self.assertFalse(any(k.startswith("GST_") for k in recipe.env))
        self.assertIn("gstreamer1.0-gtk4", recipe.ingredients.packages)
        for pkg in ("mesa-libgallium", "libegl-mesa0", "libglx-mesa0"):
            self.assertIn(pkg, recipe.ingredients.exclude)
        self.assertEqual(recipe.script, [])


class TestVerifiedRecipesExcludeMesa(unittest.TestCase):
    """v1.0.30: every verified recipe must keep the host GPU driver stack (project rule)."""

    def test_verified_cross_release_recipes_leave_abi_libraries_to_host_check(self):
        """v1.0.49: no hand-written libstdc++/Pango/Fontconfig/HarfBuzz/Wayland/libgpg-error lists.

        The build's host check (v1.0.48) bundles the ones the building host has too old
        (on trixie: libgpg-error0 for libgcrypt 1.12, libfontconfig1, libharfbuzz.so.0).
        """
        from pathlib import Path
        verified_dir = Path(__file__).resolve().parent.parent / "verified_yml"
        debs = {"libstdc++6", "libpango-1.0-0", "libpangocairo-1.0-0", "libpangoft2-1.0-0",
                "libfontconfig1", "libgpg-error0"}
        libs = {"libstdc++.so.6", "libgcc_s.so.1", "libharfbuzz.so.0", "libfontconfig.so.1",
                "libgpg-error.so.0", "libwayland-client.so.0"}
        found = []
        for yml in sorted(verified_dir.glob("*/*.yml")):
            recipe = load_recipe_text(yml.read_text(encoding="utf-8"))
            if not recipe.bundle_libc:
                continue
            extra = (debs & set(recipe.all_include_debs)) | (libs & set(recipe.all_include_libs))
            if extra:
                found.append((yml.name, sorted(extra)))
            self.assertTrue(recipe.host_check, yml.name)
        self.assertEqual(found, [])

    def test_every_verified_recipe_excludes_mesa(self):
        from pathlib import Path
        from pydeb2ai.apt import read_list_file
        # Bundling these replaces the host's Mesa/radeonsi drivers with mismatched copies.
        # v1.0.54: since v1.0.53 --draft leaves out exclude: entries the global
        # data/excludedeblist already makes, so a plain draft (Darktable-resolute) relies
        # on the global list; either place counts.
        required = {"mesa-libgallium", "libegl-mesa0", "libglx-mesa0"}
        root = Path(__file__).resolve().parent.parent
        global_excludes = set(read_list_file(root / "data/excludedeblist"))
        self.assertEqual(required - global_excludes, set())
        verified_dir = root / "verified_yml"
        missing = {}
        for yml in sorted(verified_dir.rglob("*.yml")):
            recipe = load_recipe_text(yml.read_text(encoding="utf-8"))
            listed = required & set(recipe.ingredients.exclude)
            # All three in the recipe, or none (left to the global list); never a partial set.
            gap = required - listed if listed else set()
            if gap:
                missing[yml.relative_to(verified_dir).as_posix()] = sorted(gap)
        self.assertEqual(missing, {})


class TestVerifiedKateResolute(unittest.TestCase):
    """v1.0.31: Kate-resolute bundles Sonnet's spell-check backends; v1.0.45: matches the v1.0.44 draft."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Kate-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertIn("sonnet6-plugins", recipe.ingredients.packages)
        self.assertEqual(recipe.binpatch_files, ["usr/lib/x86_64-linux-gnu/libkateprivate.so.25.12.3"])
        self.assertTrue(recipe.loader_in_bin)
        self.assertEqual(recipe.env["QT_QPA_PLATFORMTHEME"], "kde")
        self.assertIn("plasma-integration", recipe.ingredients.packages)
        self.assertEqual(recipe.script, [])


class TestVerifiedFoliateResolute(unittest.TestCase):
    """v1.0.32: Foliate-resolute is the unedited --draft (gjs + WebKitGTK handled by the core)."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Foliate-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertIn("foliate", recipe.ingredients.packages)
        self.assertEqual(recipe.binpatch_files, ["usr/bin/foliate"])
        # No hand-written workarounds: WebKit and gjs handling live in the core.
        self.assertEqual(recipe.script, [])
        self.assertEqual(recipe.wrap_bins, [])


class TestVerifiedAudacityResolute(unittest.TestCase):
    """v1.0.33: Audacity-resolute = --draft + AUDACITY_PATH + the plugin-host relaunch script."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Audacity-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        # dlopen()ed FFmpeg, added by --draft.
        self.assertIn("libavformat62", recipe.ingredients.packages)
        # Only the dwz debug link matched before v1.0.33, so no relocation is needed.
        self.assertEqual(recipe.binpatch_files, [])
        self.assertEqual(recipe.env["AUDACITY_PATH"], "$HERE/usr/share/audacity:$HERE/usr/share/locale")
        script = "\n".join(recipe.script)
        # The rewrite must keep the format string's length (10 bytes) to patch in place.
        self.assertEqual(len('"%s" %s %d'), len("%s-h %s %d"))
        self.assertIn("""sed -i 's/"%s" %s %d/%s-h %s %d/' usr/lib/audacity/lib-module-manager.so""", script)
        self.assertIn("ln -sf ../../../AppRun usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2-h", script)



class TestVerifiedKdenliveResolute(unittest.TestCase):
    """v1.0.34: Kdenlive-resolute = --draft + wrapped helpers, MLT paths and the KDE platform theme.

    v1.0.45: helpers and MLT/frei0r/LADSPA paths are automatic (v1.0.35), loader_in_bin (v1.0.44 draft).
    """

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Kdenlive-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        # auto_wrap_bins wraps melt-7, kdenlive_render, ffprobe, ... (v1.0.35).
        self.assertEqual(recipe.wrap_bins, [])
        self.assertTrue(recipe.auto_wrap_bins and recipe.loader_in_bin)
        # v1.0.61: QT_PLUGIN_PATH/QML_IMPORT_PATH come from the build (qt6_env_defaults).
        self.assertNotIn("QML_IMPORT_PATH", recipe.env)
        self.assertEqual(recipe.env["QT_QPA_PLATFORMTHEME"], "kde")
        # AppRun sets these itself for bundled MLT/frei0r/LADSPA (media_env_defaults).
        for key in ("MLT_REPOSITORY", "MLT_DATA", "FREI0R_PATH", "LADSPA_PATH"):
            self.assertNotIn(key, recipe.env)
        for pkg in ("plasma-integration", "qt6-image-formats-plugins", "frei0r-plugins"):
            self.assertIn(pkg, recipe.ingredients.packages)
        self.assertIn("breeze-wallpaper", recipe.ingredients.exclude)



class TestVerifiedGimpResolute(unittest.TestCase):
    """v1.0.36: Gimp-resolute = --draft + GIMP/GEGL/babl paths + plug-ins wrapped by pattern."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Gimp-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertEqual(recipe.wrap_bins, ["usr/lib/x86_64-linux-gnu/gimp/3.0/plug-ins/*/*",
                                            "usr/lib/x86_64-linux-gnu/gimp/3.0/extensions/*/*",
                                            "usr/lib/x86_64-linux-gnu/gimp/gimp-debug-tool-3.2"])
        self.assertTrue(recipe.loader_in_bin)
        for key in ("GIMP3_DATADIR", "GIMP3_SYSCONFDIR", "GIMP3_PLUGINDIR", "GIMP3_LOCALEDIR"):
            self.assertTrue(recipe.env[key].startswith("$HERE/"), key)
        # v1.0.59: the build sets GEGL_PATH and BABL_PATH (appdir.path_env_defaults).
        self.assertNotIn("GEGL_PATH", recipe.env)
        self.assertNotIn("BABL_PATH", recipe.env)
        self.assertEqual(recipe.env["GIMP3_SYSCONFDIR"], "$HERE/etc/gimp/3.0")



class TestVerifiedKritaResolute(unittest.TestCase):
    """v1.0.37: Krita-resolute = --draft + QML modules; v1.0.43: loader_in_bin instead of KRITA_PLUGIN_PATH + prefix symlinks."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Krita-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        # v1.0.43: loader_in_bin replaces KRITA_PLUGIN_PATH and the prefix symlinks.
        self.assertTrue(recipe.loader_in_bin)
        self.assertNotIn("KRITA_PLUGIN_PATH", recipe.env)
        script = "\n".join(recipe.script)
        self.assertNotIn("usr/lib/share", script)
        self.assertIn("ln -s x86_64-linux-gnu/mlt-7 usr/lib/mlt-7", script)
        for pkg in ("qml6-module-qtquick-controls", "python3-pyqt6", "libheif-plugin-aomenc"):
            self.assertIn(pkg, recipe.ingredients.packages)



class TestVerifiedObsStudioResolute(unittest.TestCase):
    """v1.0.38: Obs-studio-resolute = --draft + obs-plugins + libobs/obs-ffmpeg binpatch + wrapped obs-ffmpeg-mux."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Obs-studio-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertIn("obs-plugins", recipe.ingredients.packages)
        for f in ("usr/lib/x86_64-linux-gnu/libobs.so.30",
                  "usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg.so"):
            self.assertIn(f, recipe.binpatch_files)
        self.assertIn("usr/lib/x86_64-linux-gnu/obs-plugins/obs-ffmpeg/obs-ffmpeg-mux", recipe.wrap_bins)



class TestAutoWrapKeyV1035(unittest.TestCase):
    def test_auto_wrap_bins_defaults_on_and_can_be_disabled(self):
        base = "app: Demo\ningredients:\n  dist: trixie\n  packages:\n    - demo\n"
        self.assertTrue(load_recipe_text(base).auto_wrap_bins)
        self.assertFalse(load_recipe_text("auto_wrap_bins: false\n" + base).auto_wrap_bins)

if __name__ == "__main__":
    unittest.main()


class TestVerifiedInkscapeResolute(unittest.TestCase):
    """v1.0.40: Inkscape-resolute = --draft + INKSCAPE_COMMAND + python3-gi + wrapped GLib helpers."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Inkscape-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertEqual(recipe.env.get("INKSCAPE_COMMAND"), "$HERE/AppRun")
        for pkg in ("python3-lxml", "python3-numpy", "python3-scour", "python3-gi",
                    "python3-pyparsing", "python3-pil", "python3-zstandard"):
            self.assertIn(pkg, recipe.ingredients.packages)
        # v1.0.49: libgpg-error0 is bundled by the build's host check, not listed.
        self.assertNotIn("libgpg-error0", recipe.ingredients.include_debs)


class TestVerifiedBlenderResolute(unittest.TestCase):
    """v1.0.41: Blender-resolute = --draft + Blender's Python home/resources + Python 3.14 fixes (v1.0.43: home via loader_in_bin)."""

    def test_recipe(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Blender-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        # v1.0.43: loader_in_bin replaces BLENDER_SYSTEM_PYTHON.
        self.assertTrue(recipe.loader_in_bin)
        self.assertNotIn("BLENDER_SYSTEM_PYTHON", recipe.env)
        self.assertEqual(recipe.env.get("BLENDER_SYSTEM_RESOURCES"), "$HERE/usr/lib/blender")
        for pkg in ("python3-numpy", "python3-requests", "python3-openimageio", "python3-zstandard"):
            self.assertIn(pkg, recipe.ingredients.packages)
        self.assertNotIn("libamdhip64-7", recipe.ingredients.packages)
        script = "\n".join(recipe.script)
        self.assertIn('hasattr(cls, "__annotate__")', script)
        self.assertIn('"cast_shadow"', script)


class TestVerifiedDarktableResolute(unittest.TestCase):
    """v1.0.54: Darktable-resolute is the plain --draft output, without the geotagging module."""

    def test_recipe(self):
        """The recipe keeps the draft's settings and leaves the host's zone.tab alone."""
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "verified_yml/resolute_on_trixy/Darktable-resolute.yml"
        recipe = load_recipe_text(path.read_text(encoding="utf-8"))
        self.assertTrue(recipe.bundle_libc)
        self.assertTrue(recipe.loader_in_bin)
        self.assertEqual(recipe.ingredients.dist, "resolute")
        self.assertIn("darktable", recipe.ingredients.packages)
        self.assertIn("usr/lib/x86_64-linux-gnu/darktable/libdarktable.so", recipe.binpatch_files)
        self.assertFalse(any("geotagging" in f for f in recipe.binpatch_files))
        self.assertEqual(recipe.script, [])


class TestDiaRecipesV1056(unittest.TestCase):
    """v1.0.56: Dia as a native trixie recipe and a forky-on-trixie one."""

    def test_dia_recipes(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "verified_yml"
        native = load_recipe_text((root / "trixy_on_trixy/Dia.yml").read_text())
        self.assertEqual(native.ingredients.dist, "trixie")
        self.assertFalse(native.bundle_libc)
        self.assertIn("dia-shapes", native.ingredients.packages)
        forky = load_recipe_text((root / "forky_on_trixy/Dia-forky.yml").read_text())
        self.assertEqual(forky.ingredients.dist, "forky")
        self.assertTrue(forky.bundle_libc)
        self.assertIn("usr/bin/dia", forky.binpatch_files)
        self.assertIn("python3", forky.ingredients.packages)


class TestVerifiedNativeRecipesV1050(unittest.TestCase):
    """v1.0.50: the same 28 apps as native trixie and native forky recipes."""

    NAMES = {
        "Bluefish", "Brasero", "DvdStyler", "Font-Manager", "GhostWriter", "Gnome-disk-utility",
        "Grsync", "Grub-customizer", "Gthumb", "Hardinfo2", "Hexchat", "Htmldoc", "Mumble",
        "Mupdf", "Okular", "Pdfarranger", "Pdfbooklet", "Qdirstat", "Qgis", "Qpwgraph", "Sigil",
        "Smplayer", "Uget", "Vlc", "Weasis", "WebHTTrack", "Xsane", "Zoom",
    }

    def _dir(self, name):
        from pathlib import Path
        return Path(__file__).resolve().parent.parent / "verified_yml" / name

    # Native recipes added later for one suite only (v1.0.56: Dia, asked for trixie;
    # v1.1.1: Links2, built by the user on trixie; v1.1.2: Gnuplot, Genius and Gnome-genius, likewise;
    # v1.1.3: the seven plain drafts the user asked to test on trixie; v1.1.4: Emacs).
    EXTRA = {"trixy_on_trixy": {"Dia", "Links2", "Gnuplot", "Genius", "Gnome-genius", "Gparted",
                                "Gsmartcontrol", "Handbrake", "Simplescreenrecorder", "Stellarium",
                                "Tuxpaint", "Wesnoth", "Emacs", "Catfish", "Octave", "Lmms", "Neovim"},
             "forky_on_forky": set()}

    def test_both_directories_hold_the_same_apps(self):
        for sub in ("trixy_on_trixy", "forky_on_forky"):
            names = {p.stem for p in self._dir(sub).glob("*.yml")}
            self.assertEqual(names, self.NAMES | self.EXTRA[sub], sub)

    def test_recipes_are_native(self):
        # Fallback suites for packages the target suite lacks (pydeb2ai takes the highest
        # version, so the target suite still wins for everything it has).
        fallback = {("forky_on_forky", "Hexchat"): "trixie", ("forky_on_forky", "Xsane"): "trixie"}
        for sub, dist in (("trixy_on_trixy", "trixie"), ("forky_on_forky", "forky")):
            for yml in sorted(self._dir(sub).glob("*.yml")):
                recipe = load_recipe_text(yml.read_text(encoding="utf-8"))
                self.assertFalse(recipe.bundle_libc, yml.name)
                self.assertFalse(recipe.loader_in_bin, yml.name)
                self.assertEqual(recipe.ingredients.dist, dist, yml.name)
                self.assertTrue(recipe.ingredients.sources, yml.name)
                allowed = {dist, fallback.get((sub, yml.stem))}
                for line in recipe.ingredients.sources:
                    suite = line.split()[2].split("-")[0]
                    self.assertIn(suite, allowed, f"{sub}/{yml.name}: {line}")

    def test_forky_smplayer_filters_removed_mpv_option(self):
        recipe = load_recipe_text((self._dir("forky_on_forky") / "Smplayer.yml").read_text())
        script = "\n".join(recipe.script)
        self.assertIn("--input-x11-keyboard", script)
        self.assertIn('exec "$HERE_BIN/mpv.bin" "$@"', script)
        self.assertNotIn("ld-linux", script)
        trixie = load_recipe_text((self._dir("trixy_on_trixy") / "Smplayer.yml").read_text())
        self.assertEqual(trixie.script, [])
