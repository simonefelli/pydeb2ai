"""Debian Policy Manual section 5.6.12 version comparison utilities.

Provides exact version ordering without shelling out to `dpkg --compare-versions`,
so the in-memory APT resolver can pick the highest-versioned package (including
epochs like `1:2.0` and pre-release tilde suffixes like `1.0~rc1 < 1.0`).
"""

from functools import cmp_to_key
import re
from typing import List, Tuple

# Splits a version segment into alternating runs of ASCII digits and non-digits.
_PART_RE = re.compile(r"(\d+|\D+)")


def split_version(version: str) -> Tuple[int, str, str]:
    """Split a Debian version string into (epoch, upstream_version, debian_revision).

    Example: "1:2.4.2+dfsg-1~bpo13+1" -> (1, "2.4.2+dfsg", "1~bpo13+1")
    """
    v = version.strip()
    # Epoch is optional and separated from the rest by the FIRST colon.
    if ":" in v:
        ep_str, rest = v.split(":", 1)
        try:
            epoch = int(ep_str)
        except ValueError:
            # Non-numeric prefix before ":" is treated as part of upstream_version.
            epoch = 0
            rest = v
    else:
        epoch = 0
        rest = v

    # Debian revision is optional and separated by the LAST hyphen so upstream
    # versions containing hyphens (e.g. "1.0-beta-2") split cleanly.
    if "-" in rest:
        upstream, revision = rest.rsplit("-", 1)
    else:
        upstream, revision = rest, ""
    return epoch, upstream, revision


def _char_order(ch: str) -> int:
    """Map a single non-digit character to its Debian Policy §5.6.12 sort rank.

    Ordering rule (lowest to highest):
      1. '~' (-1) — sorts before everything, even the end of a string (rank 0)
      2. End-of-string (0, handled by caller in `_cmp_non_digit`)
      3. ASCII letters A-Z, a-z (ord(ch))
      4. All other non-digit characters such as '.', '+', '-' (ord(ch) + 256)
    """
    if ch == "~":
        return -1
    # Policy says "letters" meaning ASCII A-Za-z; str.isalpha() alone would also
    # accept non-ASCII letters and rank them below punctuation incorrectly.
    if ch.isascii() and ch.isalpha():
        return ord(ch)
    return ord(ch) + 256


def _cmp_non_digit(a: str, b: str) -> int:
    """Compare two non-digit version segments lexicographically per §5.6.12."""
    la, lb = len(a), len(b)
    i = 0
    while i < la or i < lb:
        # Rank 0 represents end-of-string so "1.0~rc1" (ca=-1) < "1.0" (cb=0).
        ca = _char_order(a[i]) if i < la else 0
        cb = _char_order(b[i]) if i < lb else 0
        if ca != cb:
            return -1 if ca < cb else 1
        i += 1
    return 0


def _cmp_part(a: str, b: str) -> int:
    """Compare two upstream_version or debian_revision strings.

    Alternates strictly between non-digit comparison (`_cmp_non_digit`) and
    numeric integer comparison so "1.10" sorts after "1.2" and leading zeros
    are ignored ("1.01" == "1.1").
    """
    if a == b:
        return 0

    pa = _PART_RE.findall(a)
    pb = _PART_RE.findall(b)

    def normalize(parts: List[str]) -> List[str]:
        """Pad alternating [non-digit, digit, ...] slots so both lists align by index.

        Debian Policy §5.6.12 always begins with a non-digit segment (empty "" if
        the string starts with a digit), followed by a numeric segment ("0" if
        missing), repeating until both sides are exhausted.
        """
        out: List[str] = []
        expect_digit = False
        for p in parts:
            is_digit = p[0].isdigit()
            if is_digit != expect_digit:
                # Insert placeholder for the skipped slot so parity stays aligned.
                out.append("0" if expect_digit else "")
                expect_digit = not expect_digit
            out.append(p)
            expect_digit = not expect_digit
        return out

    na = normalize(pa)
    nb = normalize(pb)
    max_len = max(len(na), len(nb))
    for i in range(max_len):
        # Even indices are non-digit segments; odd indices are numeric segments.
        is_digit = (i % 2 == 1)
        sa = na[i] if i < len(na) else ("0" if is_digit else "")
        sb = nb[i] if i < len(nb) else ("0" if is_digit else "")
        if is_digit:
            ia, ib = int(sa or "0"), int(sb or "0")
            if ia != ib:
                return -1 if ia < ib else 1
        else:
            c = _cmp_non_digit(sa, sb)
            if c != 0:
                return c
    return 0


def compare_versions(v1: str, v2: str) -> int:
    """Compare two Debian version strings. Returns -1 (v1<v2), 0 (==), or 1 (v1>v2)."""
    e1, u1, r1 = split_version(v1)
    e2, u2, r2 = split_version(v2)
    # 1. Epoch takes absolute precedence (e.g. "1:0.1" > "9.9").
    if e1 != e2:
        return -1 if e1 < e2 else 1
    # 2. Compare upstream_version segments.
    cu = _cmp_part(u1, u2)
    if cu != 0:
        return cu
    # 3. Break ties with debian_revision.
    return _cmp_part(r1, r2)


# Key adapter suitable for `max(..., key=version_sort_key)` and `sorted(...)`.
version_sort_key = cmp_to_key(compare_versions)
