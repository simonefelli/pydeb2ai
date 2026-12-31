"""A tiny X11 client in plain Python, for the smoke test's window check (v1.0.63).

The smoke test starts the app on its own Xvfb display. To tell "the app runs and shows a
window" from "the app runs but nothing ever appears", and to learn the window's
`WM_CLASS` (what docks and task bars match against the `.desktop` file's
`StartupWMClass=`), it has to ask the X server. Tools such as `xwininfo`/`xprop`
(Debian `x11-utils`) or the `python3-xlib` module would do, but pydeb2ai uses only the
standard library and must not need more packages, so this module speaks the few X11
protocol requests it needs over the display's Unix socket:

  * the connection set-up (no authorization: the smoke test's Xvfb runs without `-auth`,
    and a server without an authority file accepts local clients);
  * `QueryTree` (the top-level windows, children of the root window: there is no window
    manager on the test display, so nothing reparents them);
  * `GetWindowAttributes` (is the window mapped and viewable?), `GetGeometry` (its size);
  * `InternAtom` + `GetProperty` (`WM_CLASS`, `_NET_WM_NAME`/`WM_NAME`, `_NET_WM_ICON`);
  * `GetImage` of the root window, saved as a PNG with `zlib` (the screenshot next to the
    log).

Everything here only reads; nothing is ever changed on the display. Any protocol problem
raises `X11Error`, which the smoke test turns into an INFO line.
"""
import os
import re
import socket
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


class X11Error(Exception):
    """The display could not be reached or answered something this client cannot read."""


@dataclass
class WindowInfo:
    """One viewable top-level window of the test display."""

    wid: int
    width: int
    height: int
    wm_class: Tuple[str, str]   # (instance, class), e.g. ("gimp", "Gimp"); ("", "") if unset
    title: str
    has_icon: bool              # the window sets _NET_WM_ICON (its own icon pixels)


# Request opcodes (X11 protocol, chapter "Requests").
_GET_WINDOW_ATTRIBUTES = 3
_QUERY_TREE = 15
_INTERN_ATOM = 16
_GET_PROPERTY = 20
_GET_GEOMETRY = 14
_GET_IMAGE = 73
# Predefined atoms.
_ATOM_WM_NAME = 39
_ATOM_WM_CLASS = 67
# GetWindowAttributes map-state value of a window that is mapped and all of whose
# ancestors are mapped.
_VIEWABLE = 2
_Z_PIXMAP = 2


def _pad(n: int) -> int:
    """Bytes of padding that bring `n` up to a multiple of 4."""
    return (4 - n % 4) % 4


def _display_number(display: str) -> int:
    """Return N of a local display name ":N" or ":N.S"."""
    name = display.split(":", 1)[-1].split(".", 1)[0]
    if not name.isdigit():
        raise X11Error(f"not a local display: {display!r}")
    return int(name)


class X11Connection:
    """A blocking connection to a local X server, one request at a time."""

    def __init__(self, display: str, timeout: float = 5.0) -> None:
        """Connect to local display `display` (":N") and read the server's set-up reply."""
        number = _display_number(display)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        try:
            self.sock.connect(f"/tmp/.X11-unix/X{number}")
        except OSError as exc:
            self.sock.close()
            raise X11Error(f"cannot connect to display {display}: {exc}") from exc
        self.seq = 0
        self._atoms: Dict[str, int] = {}
        try:
            self._setup()
        except Exception:
            self.sock.close()
            raise

    # --- low-level I/O ---

    def close(self) -> None:
        """Close the connection (the server forgets this client)."""
        self.sock.close()

    def __enter__(self) -> "X11Connection":
        """Use the connection in a `with` block, which closes it at the end."""
        return self

    def __exit__(self, *_exc) -> None:
        """Close the connection when the `with` block ends."""
        self.close()

    def _recv(self, n: int) -> bytes:
        """Read exactly `n` bytes."""
        buf = bytearray()
        while len(buf) < n:
            try:
                chunk = self.sock.recv(n - len(buf))
            except OSError as exc:
                raise X11Error(f"X server read failed: {exc}") from exc
            if not chunk:
                raise X11Error("X server closed the connection")
            buf += chunk
        return bytes(buf)

    def _setup(self) -> None:
        """Send the connection set-up and keep the first screen's root window and depth."""
        # 'l' = little-endian, protocol 11.0, no authorization name or data.
        self.sock.sendall(struct.pack("<BxHHHHxx", ord("l"), 11, 0, 0, 0))
        head = self._recv(8)
        status, _reason_len, _major, _minor, extra_words = struct.unpack("<BBHHH", head)
        data = self._recv(extra_words * 4)
        if status != 1:
            reason = data[: head[1]].decode("latin-1", "replace") if status == 0 else "authentication required"
            raise X11Error(f"X server refused the connection: {reason}")
        # The set-up reply (after the 8-byte head read above) is: 32 fixed bytes (release,
        # resource ids, buffer sizes; the vendor string's length at byte 16), the vendor
        # string padded to 4 bytes, one 8-byte record per pixmap format, then the screens.
        vendor_len, _max_req, n_screens, n_formats = struct.unpack_from("<HHBB", data, 16)
        if n_screens < 1:
            raise X11Error("X server has no screens")
        offset = 32 + vendor_len + _pad(vendor_len) + 8 * n_formats
        # The first screen record: root window id at +0, size in pixels at +20, root depth
        # at +38. Xvfb's test display has exactly one screen.
        (self.root,) = struct.unpack_from("<I", data, offset)
        self.screen_width, self.screen_height = struct.unpack_from("<HH", data, offset + 20)
        (self.root_depth,) = struct.unpack_from("<B", data, offset + 38)
        # Pixmap formats (depth, bits per pixel) for GetImage.
        self.formats: Dict[int, int] = {}
        fo = 32 + vendor_len + _pad(vendor_len)
        for i in range(n_formats):
            depth, bpp = struct.unpack_from("<BB", data, fo + 8 * i)
            self.formats[depth] = bpp

    def request(self, opcode: int, data_byte: int, body: bytes) -> Optional[bytes]:
        """Send one request and return its whole reply, or None for an X error.

        Events (none are selected) and errors of this request are 32-byte packets; a
        reply is 32 bytes plus 4 * its length field.
        """
        # A request is a 4-byte head (opcode, one data byte, total length in 4-byte units)
        # followed by its body, padded to a multiple of 4.
        length = (4 + len(body) + _pad(len(body))) // 4
        packet = struct.pack("<BBH", opcode, data_byte, length) + body + b"\0" * _pad(len(body))
        try:
            self.sock.sendall(packet)
        except OSError as exc:
            raise X11Error(f"X server write failed: {exc}") from exc
        # The server numbers requests from 1 in 16 bits; replies and errors carry the number
        # of the request they answer, which tells ours apart from anything else queued.
        self.seq = (self.seq + 1) & 0xFFFF
        while True:
            head = self._recv(32)
            kind = head[0]
            (seq,) = struct.unpack_from("<H", head, 2)
            if kind == 0:  # error
                if seq == self.seq:
                    return None
                continue
            if kind == 1:  # reply
                (extra,) = struct.unpack_from("<I", head, 4)
                rest = self._recv(extra * 4) if extra else b""
                if seq == self.seq:
                    return head + rest
                continue
            # An event: not asked for, skip it.

    # --- requests ---

    def intern_atom(self, name: str) -> int:
        """Return the atom of `name` (0 if the server does not know it yet)."""
        if name in self._atoms:
            return self._atoms[name]
        raw = name.encode("latin-1")
        # only-if-exists = 1: a property nobody set has no atom, and then it is unset.
        reply = self.request(_INTERN_ATOM, 1, struct.pack("<Hxx", len(raw)) + raw)
        atom = struct.unpack_from("<I", reply, 8)[0] if reply else 0
        self._atoms[name] = atom
        return atom

    def query_tree(self, window: int) -> List[int]:
        """Return the children of `window`, bottom to top."""
        reply = self.request(_QUERY_TREE, 0, struct.pack("<I", window))
        if reply is None:
            return []
        (count,) = struct.unpack_from("<H", reply, 16)
        return list(struct.unpack_from(f"<{count}I", reply, 32))

    def is_viewable(self, window: int) -> bool:
        """True when `window` is mapped and visible (map-state Viewable)."""
        reply = self.request(_GET_WINDOW_ATTRIBUTES, 0, struct.pack("<I", window))
        return bool(reply) and reply[26] == _VIEWABLE

    def geometry(self, window: int) -> Tuple[int, int]:
        """Return (width, height) of `window`, (0, 0) when it is gone."""
        reply = self.request(_GET_GEOMETRY, 0, struct.pack("<I", window))
        if reply is None:
            return 0, 0
        return struct.unpack_from("<HH", reply, 16)

    def get_property(self, window: int, prop: int, max_bytes: int = 4096) -> Tuple[bytes, int]:
        """Return (value bytes, bytes left over) of property `prop` of `window`."""
        if not prop:
            return b"", 0
        body = struct.pack("<IIIII", window, prop, 0, 0, (max_bytes + 3) // 4)
        reply = self.request(_GET_PROPERTY, 0, body)
        if reply is None:
            return b"", 0
        fmt = reply[1]
        bytes_after, value_len = struct.unpack_from("<II", reply, 12)
        size = value_len * (fmt // 8) if fmt else 0
        return reply[32:32 + size], bytes_after

    def get_image(self, window: int, width: int, height: int) -> Tuple[bytes, int]:
        """Return (pixels, bits per pixel) of a ZPixmap image of `window`."""
        body = struct.pack("<IhhHHI", window, 0, 0, width, height, 0xFFFFFFFF)
        reply = self.request(_GET_IMAGE, _Z_PIXMAP, body)
        if reply is None:
            raise X11Error("GetImage failed")
        depth = reply[1]
        return reply[32:], self.formats.get(depth, 32)

    # --- what the smoke test asks ---

    def top_windows(self) -> List[WindowInfo]:
        """Return the viewable top-level windows with their class, title and icon flag."""
        out: List[WindowInfo] = []
        net_name = self.intern_atom("_NET_WM_NAME")
        net_icon = self.intern_atom("_NET_WM_ICON")
        for wid in self.query_tree(self.root):
            if not self.is_viewable(wid):
                continue
            width, height = self.geometry(wid)
            raw_class, _ = self.get_property(wid, _ATOM_WM_CLASS)
            parts = raw_class.split(b"\0")
            wm_class = (parts[0].decode("utf-8", "replace") if parts else "",
                        parts[1].decode("utf-8", "replace") if len(parts) > 1 else "")
            raw_title, _ = self.get_property(wid, net_name)
            if not raw_title:
                raw_title, _ = self.get_property(wid, _ATOM_WM_NAME)
            _icon, icon_left = self.get_property(wid, net_icon, max_bytes=4)
            out.append(WindowInfo(wid, width, height, wm_class,
                                  _clean_title(raw_title), bool(_icon or icon_left)))
        return out

    def screenshot_png(self, path: Path) -> None:
        """Save the whole screen (root window) as a PNG file."""
        width, height = self.screen_width, self.screen_height
        pixels, bpp = self.get_image(self.root, width, height)
        if bpp != 32 or len(pixels) < width * height * 4:
            raise X11Error(f"unsupported screen format ({bpp} bits per pixel)")
        write_png_bgrx(path, pixels, width, height)


# ISO 2022 escape sequences of a COMPOUND_TEXT WM_NAME (GTK 2 apps without _NET_WM_NAME):
# ESC % G ... ESC % @ wraps UTF-8, ESC ( B / ESC - A switch character sets.
_ISO2022_ESC_RE = re.compile(rb"\x1b(?:%[G@/][0-9A-Za-z]?|[$]?[()*+,\-./][@-~])")


def _clean_title(raw: bytes) -> str:
    """Window title as text, without the COMPOUND_TEXT escape sequences."""
    return _ISO2022_ESC_RE.sub(b"", raw).decode("utf-8", "replace")


def write_png_bgrx(path: Path, pixels: bytes, width: int, height: int) -> None:
    """Write 32-bit little-endian BGRX pixels (an X ZPixmap at depth 24) as an RGB PNG."""
    rgb = bytearray(width * height * 3)
    rgb[0::3] = pixels[2:width * height * 4:4]
    rgb[1::3] = pixels[1:width * height * 4:4]
    rgb[2::3] = pixels[0:width * height * 4:4]
    stride = width * 3
    # Each PNG row starts with its filter type (0 = none).
    raw = b"".join(b"\0" + bytes(rgb[y * stride:(y + 1) * stride]) for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        """One PNG chunk: length, type, data, CRC32 of type + data."""
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(png)
    os.replace(tmp, path)
