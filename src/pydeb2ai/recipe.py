"""Zero-dependency YAML recipe parser and schema validator for pydeb2ai.

Supports:
  - Standard nested YAML mappings and lists with exact line-number tracking
  - Inline '#' comment stripping on non-script keys (preserving URL#fragment)
  - Multiline YAML block scalars (|, |-, |+, >, >-, >+) for scripts and values
  - Flow-style sequences on one line (`wrap_bins: [mpv, ffmpeg]`, `exclude: []`)
  - 100% compatibility with legacy pkg2appimage raw bash lines in script: blocks
    (which may contain ': ', '#', or unescaped quotes without YAML quoting)
  - Optional top-level 'env:' mapping for declarative AppRun environment vars
  - Optional top-level 'runtime:' backend selector ('appimagetool' or 'uruntime')
  - Optional top-level 'wrap_bins:' list for auto-wrapping helper ELF binaries
  - Optional 'binpatch_files:' / 'chdir_usr:' / 'prune_docs:' keys that replace the
    most common boilerplate `script:` lines (targeted /usr relocation, AppRun `cd`,
    and removing documentation dirs)
  - Strict schema validation catching mistakes like unindented 'exclude:'
"""

from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("pydeb2ai.recipe")


class RecipeError(Exception):
    """Raised when a recipe YAML file is malformed or fails schema validation."""


# YAML key paths whose values are executed as raw bash commands. Inside these
# paths, inline '#' comments and ': ' colons are left untouched so shell lines
# such as `printf '#!/bin/sh\n'` or `sed 's|a: b|c|'` work without YAML quoting.
SCRIPT_SECTIONS = {
    ("script",),
    ("post_script",),
    ("ingredients", "script"),
    ("ingredients", "post_script"),
}

# Allowed top-level recipe keys enforced when allow_unknown_keys=False.
VALID_TOP_KEYS = {
    "app",
    "lowerapp",
    "union",
    "binpatch",
    "binpatch_files",
    "chdir_usr",
    "prune_docs",
    "bundle_libc",
    "loader_in_bin",
    "enable_di",
    "updateinformation",
    "output",
    "runtime",
    "wrap_bins",
    "auto_wrap_bins",
    "host_check",
    "restore_host_env",
    "smoke_test",
    "startup_wm_class",
    "auto_binpatch_files",
    "root_launcher",
    "ingredients",
    "env",
    "script",
    "post_script",
    "include_debs",
    "include_libs",
}

# Supported packaging runtimes (SquashFS via appimagetool or DwarFS via uruntime).
VALID_RUNTIMES = ("appimagetool", "uruntime")

# Allowed keys nested beneath `ingredients:`.
VALID_INGREDIENTS_KEYS = {
    "dist",
    "sources",
    "ppas",
    "packages",
    "package",
    "debs",
    "ghreleases",
    "exclude",
    "include_debs",
    "include_libs",
    "pretend",
    "script",
    "post_script",
}

# Matches YAML block-scalar headers like `|`, `|-`, `|+`, `>`, `>-`, `>2`.
_BLOCK_SCALAR_RE = re.compile(r"^([|>])([-+])?(\d+)?$")
# Matches a YAML mapping line `key: value` or `key:` while allowing dots/hyphens.
_KEY_VAL_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?:\s+(.*)|\s*)$")
# `env:` keys become `export KEY=...` lines in a /bin/sh AppRun, so they must be
# valid POSIX shell identifiers (a hyphen or dot would make AppRun fail to start).
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Escape sequences recognized inside YAML double-quoted scalars.
_DQ_ESCAPES = {"\\": "\\", '"': '"', "/": "/", "n": "\n", "t": "\t", "r": "\r", "0": "\0"}
# Top-level / ingredients keys whose value must be a list (or scalar), never a mapping.
_LIST_KEYS = {
    "wrap_bins", "binpatch_files", "include_debs", "include_libs", "sources", "ppas", "packages",
    "debs", "ghreleases", "exclude", "pretend",
}


def _strip_inline_comment(val: str) -> str:
    """Strip YAML inline comments (' # ...') outside quotes while preserving URL#frag.

    YAML only treats `#` as a comment starter when it is at column 0 or preceded
    by whitespace (` ` or `\t`). URLs like `https://example.com/repo#frag` are
    therefore preserved intact.
    """
    in_single = False
    in_double = False
    i = 0
    n = len(val)
    while i < n:
        ch = val[i]
        # Skip escaped characters inside double-quoted strings (e.g. `\"`, `\\`).
        if ch == "\\" and in_double and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or val[i - 1] in (" ", "\t"):
                return val[:i].rstrip()
        i += 1
    return val.rstrip()


def _unescape_double_quoted(inner: str) -> str:
    """Decode YAML double-quoted escapes (`\\"`, `\\\\`, `\\n`, `\\t`, ...) in one pass.

    A single left-to-right pass is required: chained `str.replace()` calls would
    turn `\\\\"` (escaped backslash + closing text) into the wrong characters.
    Unknown escapes such as `\\$` are kept verbatim so shell-ish values survive.
    """
    out: List[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in _DQ_ESCAPES:
                out.append(_DQ_ESCAPES[nxt])
            else:
                out.append(ch + nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _unquote(val: str) -> str:
    """Unquote a YAML single- or double-quoted scalar if wrapped on both ends."""
    val = val.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return _unescape_double_quoted(val[1:-1])
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        # In YAML single-quoted strings, '' represents a literal single quote.
        return val[1:-1].replace("''", "'")
    return val


def _split_flow_items(inner: str) -> List[str]:
    """Split the inside of a `[a, "b, c", 'd']` flow sequence on top-level commas."""
    items: List[str] = []
    buf: List[str] = []
    in_single = in_double = False
    i = 0
    while i < len(inner):
        ch = inner[i]
        # Same quote tracking as _strip_inline_comment: commas inside quotes are part of the
        # item.
        if ch == "\\" and in_double and i + 1 < len(inner):
            buf.append(inner[i : i + 2])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "," and not in_single and not in_double:
            items.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    items.append("".join(buf))
    return [_unquote(item) for item in items if item.strip()]


def _parse_flow_sequence(val: str) -> Optional[List[str]]:
    """Return the items of a one-line YAML flow sequence (`[a, b]`), else None.

    Only plain scalars and quoted strings are supported (no nested `[...]`/`{...}`),
    which covers every list-valued recipe key. Comments must already be stripped.
    """
    v = val.strip()
    if len(v) < 2 or v[0] != "[" or v[-1] != "]":
        return None
    inner = v[1:-1]
    # Nested flow collections are not supported; returning None keeps the value as a plain
    # string.
    if "[" in inner or "{" in inner:
        return None
    return _split_flow_items(inner)


def _parse_bool(val: Any) -> bool:
    """Coerce a YAML scalar (bool, int, or string) into a Python boolean."""
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    return str(val).strip().lower() in ("true", "yes", "1", "on")


def _parse_block_scalar(
    lines: List[str], start_idx: int, parent_indent: int, style: str, chomp: str
) -> Tuple[str, int]:
    """Read a YAML literal (|) or folded (>) block scalar starting at start_idx.

    Determines the content indentation from the first non-blank line strictly
    more indented than `parent_indent`, collects lines until indentation drops
    below that level, and applies chomping (`-` strip, `+` keep, `` clip).
    """
    collected: List[Tuple[int, str]] = []
    block_indent: Optional[int] = None
    idx = start_idx

    # Collect lines while they stay at least as indented as the first content line; blank lines
    # are kept as placeholders because they may be inside the block.
    while idx < len(lines):
        raw = lines[idx].rstrip("\r\n")
        stripped = raw.lstrip(" ")
        if stripped == "":
            # Sentinel (-1, "") lets us distinguish trailing blank lines for `+` chomp.
            collected.append((-1, ""))
            idx += 1
            continue
        indent = len(raw) - len(stripped)
        if block_indent is None:
            if indent <= parent_indent:
                break
            block_indent = indent
        elif indent < block_indent:
            break
        collected.append((indent, raw[block_indent:]))
        idx += 1

    # Pop trailing blank lines so we can handle chomp indicators uniformly below.
    trailing_blanks = 0
    while collected and collected[-1][0] == -1:
        collected.pop()
        trailing_blanks += 1

    text_lines = [content for _, content in collected]
    if style == "|":
        # Literal block: preserve every newline verbatim.
        result = "\n".join(text_lines)
    else:
        # Folded block: join consecutive non-indented text lines with spaces.
        out_parts: List[str] = []
        for i, line in enumerate(text_lines):
            if i == 0:
                out_parts.append(line)
            elif line == "" or text_lines[i - 1] == "" or line.startswith(" "):
                out_parts.append("\n" + line)
            else:
                out_parts.append(" " + line)
        result = "".join(out_parts)

    # Apply YAML chomping indicator to trailing newlines.
    if chomp == "+":
        result += "\n" * (trailing_blanks + (1 if text_lines else 0))
    elif chomp == "":
        # Default "clip" keeps exactly one trailing newline if content is non-empty.
        if result:
            result += "\n"
    return result, idx


def parse_yaml_document(text: str) -> Tuple[Dict[str, Any], Dict[Tuple[str, ...], int]]:
    """Parse a recipe YAML document into (data_dict, line_number_map).

    `line_number_map` maps each key path tuple (e.g. `("ingredients", "exclude")`)
    to its 1-based source line number for actionable validation errors.
    """
    lines = text.splitlines()
    for lineno, raw in enumerate(lines, 1):
        # YAML forbids tabs for indentation; reject them up front with a line number instead of
        # a confusing structure error later.
        if raw.startswith("\t"):
            raise RecipeError(f"Line {lineno}: Tabs are not allowed for YAML indentation.")

    line_map: Dict[Tuple[str, ...], int] = {}

    def parse_block(
        idx: int, min_indent: int, path: Tuple[str, ...]
    ) -> Tuple[Any, int]:
        """Recursively parse an indented YAML mapping or sequence block."""
        while idx < len(lines):
            raw = lines[idx]
            stripped = raw.strip()
            if stripped == "" or stripped.startswith("#"):
                idx += 1
                continue
            break

        if idx >= len(lines):
            return None, idx

        first_raw = lines[idx]
        first_stripped = first_raw.lstrip(" ")
        base_indent = len(first_raw) - len(first_stripped)
        if base_indent < min_indent:
            return None, idx

        # The first content line decides the block type: a '- item' sequence or a 'key: value'
        # mapping. Inside script sections values stay raw bash.
        is_seq = first_stripped == "-" or first_stripped.startswith("- ")
        in_script = path in SCRIPT_SECTIONS

        if is_seq:
            # Parse a YAML sequence (`- item`).
            items: List[str] = []
            while idx < len(lines):
                raw = lines[idx]
                stripped = raw.strip()
                if stripped == "" or stripped.startswith("#"):
                    idx += 1
                    continue
                indent = len(raw) - len(raw.lstrip(" "))
                if indent < base_indent:
                    break
                # Deeper indentation inside a list item would be a nested mapping, which no
                # recipe key uses.
                if indent > base_indent:
                    raise RecipeError(
                        f"Line {idx + 1}: Unexpected indentation inside list under '{'.'.join(path)}'."
                    )
                cur = raw[indent:]
                if not (cur == "-" or cur.startswith("- ")):
                    break

                # A list item may itself start a block scalar ('- |'), the usual way to write a
                # multi-line script step.
                after_dash = cur[1:].lstrip(" ") if len(cur) > 1 else ""
                m_blk = _BLOCK_SCALAR_RE.match(after_dash)
                if m_blk:
                    style, chomp = m_blk.group(1), m_blk.group(2) or ""
                    val, idx = _parse_block_scalar(lines, idx + 1, indent, style, chomp)
                    items.append(val)
                    continue

                if in_script:
                    # Keep raw bash lines verbatim (do not strip `#` or outer quotes).
                    if after_dash != "":
                        items.append(after_dash)
                else:
                    cleaned = _strip_inline_comment(after_dash)
                    cleaned = _unquote(cleaned)
                    if cleaned != "":
                        items.append(cleaned)
                idx += 1
            return items, idx

        # Parse a YAML mapping (`key: value`).
        mapping: Dict[str, Any] = {}
        while idx < len(lines):
            raw = lines[idx]
            stripped = raw.strip()
            if stripped == "" or stripped.startswith("#"):
                idx += 1
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if indent < base_indent:
                break
            # A deeper line here means a value was continued without a block scalar; refuse it
            # rather than guess.
            if indent > base_indent:
                raise RecipeError(
                    f"Line {idx + 1}: Unexpected indentation (expected {base_indent} spaces, got {indent})."
                )
            cur = raw[indent:]
            if cur.startswith("- ") or cur == "-":
                break

            m_kv = _KEY_VAL_RE.match(cur)
            if not m_kv:
                raise RecipeError(f"Line {idx + 1}: Invalid YAML mapping line: {cur!r}")

            key = m_kv.group(1)
            raw_val = m_kv.group(2) if m_kv.group(2) is not None else ""
            key_path = path + (key,)
            # Remember where each key is so validation errors can name the line.
            line_map[key_path] = idx + 1

            val_no_comment = _strip_inline_comment(raw_val)
            m_blk = _BLOCK_SCALAR_RE.match(val_no_comment)
            if m_blk:
                style, chomp = m_blk.group(1), m_blk.group(2) or ""
                blk_val, idx = _parse_block_scalar(lines, idx + 1, indent, style, chomp)
                mapping[key] = blk_val
                continue

            if val_no_comment == "":
                # Empty RHS: look ahead for a nested mapping or sequence block.
                next_idx = idx + 1
                while next_idx < len(lines):
                    ns = lines[next_idx].strip()
                    if ns == "" or ns.startswith("#"):
                        next_idx += 1
                        continue
                    break
                if next_idx < len(lines):
                    next_indent = len(lines[next_idx]) - len(lines[next_idx].lstrip(" "))
                    next_cur = lines[next_idx][next_indent:]
                    is_nested_seq = next_cur == "-" or next_cur.startswith("- ")
                    # YAML allows sequences under a mapping key at the same indent level.
                    if next_indent > indent or (next_indent == indent and is_nested_seq):
                        nested_val, idx = parse_block(next_idx, next_indent, key_path)
                        mapping[key] = nested_val
                        continue
                mapping[key] = None
                idx += 1
            else:
                # A scalar on the same line: raw text for script keys, unquoted text for env:
                # values (never split as a list, so '[' can appear in a value), a list for '[a,
                # b]', otherwise a plain string.
                flow_items = _parse_flow_sequence(val_no_comment)
                if key_path in SCRIPT_SECTIONS:
                    # Raw bash: keep the value byte-for-byte (including `#` and quotes).
                    mapping[key] = raw_val
                elif path == ("env",):
                    mapping[key] = _unquote(val_no_comment)
                elif flow_items is not None:
                    # `wrap_bins: [mpv]` / `exclude: []` -> real Python lists.
                    mapping[key] = flow_items
                else:
                    mapping[key] = _unquote(val_no_comment)
                idx += 1

        return mapping, idx

    parsed, _ = parse_block(0, 0, ())
    if not isinstance(parsed, dict):
        raise RecipeError("Recipe root must be a YAML mapping (e.g. 'app: myapp').")
    return parsed, line_map


def _check_list_value(val: Any, key_path: Tuple[str, ...], line_map: Dict[Tuple[str, ...], int]) -> None:
    """Reject a mapping where a list is expected (e.g. `packages:` holding `foo: bar`)."""
    if isinstance(val, dict):
        lineno = line_map.get(key_path, "?")
        raise RecipeError(
            f"Line {lineno}: '{'.'.join(key_path)}' must be a list (use '- item' lines), not a mapping."
        )


def _as_list(val: Any) -> List[str]:
    """Normalize a YAML list or scalar into a list of non-empty strings."""
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x) for x in val if x is not None and str(x) != ""]
    if isinstance(val, str):
        return [val] if val != "" else []
    return [str(val)]


def _as_script_lines(val: Any) -> List[str]:
    """Normalize `script:` / `post_script:` entries into raw bash command blocks.

    Emits a helpful warning when a single-line entry looks wrapped in outer YAML
    quotes, since pkg2appimage/pydeb2ai executes single-line entries as raw bash.
    """
    if val is None:
        return []
    # Script items keep surrounding whitespace; only empty single-line values are dropped.
    if isinstance(val, list):
        items = [str(x) for x in val if x is not None]
    elif isinstance(val, str):
        items = [val] if val.strip() else []
    else:
        items = [str(val)]
    for item in items:
        s = item.strip()
        if "\n" not in s and len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
            log.warning(
                "Script line appears wrapped in outer %s quotes: %s "
                "(single-line script entries are executed as raw bash and should not be YAML-quoted)",
                s[0],
                s,
            )
    return items


@dataclass
class Ingredients:
    """Parsed `ingredients:` section defining sources, packages, debs, and filters."""
    # Field names match the recipe keys under ingredients:; see manual.md for their meaning.
    dist: str = ""
    sources: List[str] = field(default_factory=list)
    ppas: List[str] = field(default_factory=list)
    packages: List[str] = field(default_factory=list)
    package: str = ""
    debs: List[str] = field(default_factory=list)
    ghreleases: List[str] = field(default_factory=list)
    exclude: List[str] = field(default_factory=list)
    include_debs: List[str] = field(default_factory=list)
    include_libs: List[str] = field(default_factory=list)
    pretend: List[str] = field(default_factory=list)
    script: List[str] = field(default_factory=list)
    post_script: List[str] = field(default_factory=list)


@dataclass
class Recipe:
    """Validated top-level representation of a pydeb2ai YAML recipe."""
    app: str
    lowerapp: str
    # Field names match the top-level recipe keys; see manual.md's key table. Booleans default
    # to off unless noted.
    union: bool = False
    binpatch: bool = False
    binpatch_files: List[str] = field(default_factory=list)
    chdir_usr: bool = False
    # True when the recipe sets chdir_usr: itself (v1.1.19: `chdir_usr: false` keeps the
    # build from turning it on for automatically relocated dependency libraries).
    chdir_usr_set: bool = False
    prune_docs: bool = False
    bundle_libc: bool = False
    # Under bundle_libc, start programs through a copy of ld-linux in usr/bin (v1.0.43).
    loader_in_bin: bool = False
    enable_di: bool = False
    updateinformation: str = ""
    output: str = ""
    runtime: str = ""
    wrap_bins: List[str] = field(default_factory=list)
    # Under bundle_libc, wrap every dynamically linked program in usr/bin & co. (v1.0.35).
    auto_wrap_bins: bool = True
    # Compare bundled packages' needs with the host's packages and libraries (v1.0.48).
    host_check: bool = True
    # Give host programs the app opens (xdg-open, GLib launches) the host's environment (v1.0.52).
    restore_host_env: bool = True
    # Start the finished app under Xvfb for a few seconds and report problems (v1.0.55).
    smoke_test: bool = True
    # StartupWMClass= written into the root .desktop file, so docks match the app's
    # windows to it after integration renames the file (v1.0.63; the smoke test suggests it).
    startup_wm_class: str = ""
    # When AppRun already cd's into usr/ (binpatch_files:/chdir_usr:), also relocate the
    # bundled files that name a bundled /usr dir the host lacks (v1.1.3, Stellarium's
    # libindiclient and /usr/share/indi).
    auto_binpatch_files: bool = True
    # AppDir-relative program that must run as root (GParted's usr/libexec/gpartedbin):
    # the .desktop starts a launcher that asks pkexec to run the AppImage as root (v1.1.3).
    root_launcher: str = ""
    ingredients: Ingredients = field(default_factory=Ingredients)
    env: Dict[str, str] = field(default_factory=dict)
    script: List[str] = field(default_factory=list)
    post_script: List[str] = field(default_factory=list)
    include_debs: List[str] = field(default_factory=list)
    include_libs: List[str] = field(default_factory=list)
    # The recipe text and its path, kept so the build log can record the recipe it used.
    raw_text: str = ""
    source_path: Optional[Path] = None

    @property
    def effective_chdir_usr(self) -> bool:
        """True when AppRun must `cd "$HERE/usr"` before launching the app.

        Relocated binaries (global `binpatch:` or targeted `binpatch_files:`) open
        `././share/...` relative to the working directory, so both imply it.
        """
        return self.chdir_usr or self.binpatch or bool(self.binpatch_files)

    @property
    def all_include_debs(self) -> List[str]:
        """Return deduplicated merge of `ingredients.include_debs` and top-level `include_debs`."""
        return list(dict.fromkeys(self.ingredients.include_debs + self.include_debs))

    @property
    def all_include_libs(self) -> List[str]:
        """Return deduplicated merge of `ingredients.include_libs` and top-level `include_libs`."""
        return list(dict.fromkeys(self.ingredients.include_libs + self.include_libs))


def load_recipe_text(
    text: str, source_path: Optional[Path] = None, allow_unknown_keys: bool = False
) -> Recipe:
    """Parse and validate a recipe YAML string into a typed Recipe object."""
    data, line_map = parse_yaml_document(text)

    # Strict key check (the default): a typo or a key at the wrong indentation is an error with
    # its line number, not silently ignored.
    if not allow_unknown_keys:
        for key in data:
            if key not in VALID_TOP_KEYS:
                lineno = line_map.get((key,), "?")
                hint = ""
                if key in VALID_INGREDIENTS_KEYS:
                    # Common copy-paste error: forgetting 2 spaces under `ingredients:`.
                    hint = f" (did you mean to indent '{key}:' under 'ingredients:'?)"
                raise RecipeError(f"Line {lineno}: Unknown top-level key '{key}'{hint}")

    app = str(data.get("app") or "").strip()
    if not app:
        raise RecipeError("Missing required top-level key 'app:'.")

    # lowerapp names the work directory and the main package; it defaults to the lower-cased app
    # name, as in pkg2appimage.
    lowerapp = str(data.get("lowerapp") or app.lower()).strip()

    ing_raw = data.get("ingredients") or {}
    if not isinstance(ing_raw, dict):
        lineno = line_map.get(("ingredients",), "?")
        raise RecipeError(f"Line {lineno}: 'ingredients' must be a mapping.")

    if not allow_unknown_keys:
        for key in ing_raw:
            if key not in VALID_INGREDIENTS_KEYS:
                lineno = line_map.get(("ingredients", key), "?")
                raise RecipeError(f"Line {lineno}: Unknown key '{key}' under 'ingredients:'.")

    env_raw = data.get("env") or {}
    if not isinstance(env_raw, dict):
        lineno = line_map.get(("env",), "?")
        raise RecipeError(f"Line {lineno}: 'env' must be a key: value mapping.")
    for key in env_raw:
        if not _ENV_KEY_RE.match(str(key)):
            lineno = line_map.get(("env", key), "?")
            raise RecipeError(
                f"Line {lineno}: Invalid env variable name '{key}' "
                "(must match [A-Za-z_][A-Za-z0-9_]* to be exported by AppRun)."
            )
    # A key with no value ('FOO:') is dropped rather than exported empty.
    env = {str(k): str(v) for k, v in env_raw.items() if v is not None}

    # Catch nested mappings under list-valued keys before they silently become "{...}" strings.
    for key in _LIST_KEYS:
        if key in data:
            _check_list_value(data[key], (key,), line_map)
        if key in ing_raw:
            _check_list_value(ing_raw[key], ("ingredients", key), line_map)

    ingredients = Ingredients(
        dist=str(ing_raw.get("dist") or "").strip(),
        sources=_as_list(ing_raw.get("sources")),
        ppas=_as_list(ing_raw.get("ppas")),
        packages=_as_list(ing_raw.get("packages")),
        package=str(ing_raw.get("package") or "").strip(),
        debs=_as_list(ing_raw.get("debs")),
        ghreleases=_as_list(ing_raw.get("ghreleases")),
        exclude=_as_list(ing_raw.get("exclude")),
        include_debs=_as_list(ing_raw.get("include_debs")),
        include_libs=_as_list(ing_raw.get("include_libs")),
        pretend=_as_list(ing_raw.get("pretend")),
        script=_as_script_lines(ing_raw.get("script")),
        post_script=_as_script_lines(ing_raw.get("post_script")),
    )

    runtime = str(data.get("runtime") or "").strip().lower()
    if runtime and runtime not in VALID_RUNTIMES:
        lineno = line_map.get(("runtime",), "?")
        raise RecipeError(
            f"Line {lineno}: Invalid runtime '{runtime}' (expected one of: {', '.join(VALID_RUNTIMES)})."
        )

    return Recipe(
        app=app,
        lowerapp=lowerapp,
        union=_parse_bool(data.get("union")),
        binpatch=_parse_bool(data.get("binpatch")),
        binpatch_files=_as_list(data.get("binpatch_files")),
        chdir_usr=_parse_bool(data.get("chdir_usr")),
        chdir_usr_set="chdir_usr" in data,
        prune_docs=_parse_bool(data.get("prune_docs")),
        bundle_libc=_parse_bool(data.get("bundle_libc")),
        loader_in_bin=_parse_bool(data.get("loader_in_bin")),
        enable_di=_parse_bool(data.get("enable_di")),
        updateinformation=str(data.get("updateinformation") or "").strip(),
        output=str(data.get("output") or "").strip(),
        runtime=runtime,
        wrap_bins=_as_list(data.get("wrap_bins")),
        # These default to on, so only an explicit 'false' turns them off.
        auto_wrap_bins=_parse_bool(data.get("auto_wrap_bins")) if "auto_wrap_bins" in data else True,
        host_check=_parse_bool(data.get("host_check")) if "host_check" in data else True,
        restore_host_env=(
            _parse_bool(data.get("restore_host_env")) if "restore_host_env" in data else True
        ),
        smoke_test=_parse_bool(data.get("smoke_test")) if "smoke_test" in data else True,
        startup_wm_class=str(data.get("startup_wm_class") or "").strip(),
        auto_binpatch_files=(
            _parse_bool(data.get("auto_binpatch_files")) if "auto_binpatch_files" in data else True
        ),
        root_launcher=str(data.get("root_launcher") or "").strip().lstrip("/"),
        ingredients=ingredients,
        env=env,
        script=_as_script_lines(data.get("script")),
        post_script=_as_script_lines(data.get("post_script")),
        include_debs=_as_list(data.get("include_debs")),
        include_libs=_as_list(data.get("include_libs")),
        raw_text=text,
        source_path=source_path,
    )


def load_recipe_file(path: Path, allow_unknown_keys: bool = False) -> Recipe:
    """Read, parse, and validate a YAML recipe file from disk."""
    # `surrogateescape` preserves any non-UTF-8 bytes embedded in raw bash script lines.
    text = path.read_text(encoding="utf-8", errors="surrogateescape")
    return load_recipe_text(text, source_path=path.resolve(), allow_unknown_keys=allow_unknown_keys)
