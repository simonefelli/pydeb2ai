"""Debian Policy Manual section 5.6.12 version comparison utilities."""

from functools import cmp_to_key
import re
from typing import Tuple

_PART_RE = re.compile(r"(\d+|\D+)")


def split_version(version: str) -> Tuple[int, str, str]:
    """Split a Debian version string into (epoch, upstream_version, debian_revision)."""
    v = version.strip()
    if ":" in v:
        ep_str, rest = v.split(":", 1)
        try:
            epoch = int(ep_str)
        except ValueError:
            epoch = 0
            rest = v
    else:
        epoch = 0
        rest = v

    if "-" in rest:
        upstream, revision = rest.rsplit("-", 1)
    else:
        upstream, revision = rest, ""
    return epoch, upstream, revision


def _char_order(ch: str) -> int:
    """Debian lexical ordering for non-digit characters.

    Rules: '~' sorts before everything (even end-of-string), then letters
    (ASCII order), then all other characters (ASCII order + 256).
    """
    if ch == "~":
        return -1
    if ch.isalpha():
        return ord(ch)
    return ord(ch) + 256


def _cmp_non_digit(a: str, b: str) -> int:
    """Compare non-digit version segments per Debian Policy §5.6.12 (`~` sorts first)."""
    la, lb = len(a), len(b)
    i = 0
    while i < la or i < lb:
        ca = _char_order(a[i]) if i < la else 0
        cb = _char_order(b[i]) if i < lb else 0
        if ca != cb:
            return -1 if ca < cb else 1
        i += 1
    return 0


def _cmp_part(a: str, b: str) -> int:
    """Compare two upstream or debian revision strings."""
    if a == b:
        return 0

    pa = _PART_RE.findall(a)
    pb = _PART_RE.findall(b)

    def normalize(parts):
        """Map a single character to its Debian Policy §5.6.12 sort rank."""
        out = []
        expect_digit = False
        for p in parts:
            is_digit = p[0].isdigit()
            if is_digit != expect_digit:
                out.append("0" if expect_digit else "")
                expect_digit = not expect_digit
            out.append(p)
            expect_digit = not expect_digit
        return out

    na = normalize(pa)
    nb = normalize(pb)
    max_len = max(len(na), len(nb))
    for i in range(max_len):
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
    """Compare two Debian version strings. Returns -1, 0, or 1."""
    e1, u1, r1 = split_version(v1)
    e2, u2, r2 = split_version(v2)
    if e1 != e2:
        return -1 if e1 < e2 else 1
    cu = _cmp_part(u1, u2)
    if cu != 0:
        return cu
    return _cmp_part(r1, r2)


version_sort_key = cmp_to_key(compare_versions)
