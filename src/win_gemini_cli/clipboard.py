"""Native Windows clipboard helper with lock-free change detection and 64-bit safe Win32 calls."""

from __future__ import annotations

import ctypes
import hashlib
import io
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PIL import Image

CF_UNICODETEXT = 13
CF_DIB = 8
GMEM_MOVEABLE = 0x0002


class ClipboardError(RuntimeError):
    """Raised when the Windows clipboard cannot be accessed or updated."""


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL

    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL

    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wintypes.BOOL

    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE

    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL

    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL

    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p

    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL

    _kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalSize.restype = ctypes.c_size_t


class _OpenClipboardContext:
    """Retry-capable Win32 clipboard context manager."""

    def __init__(self, retries: int = 15, delay: float = 0.025) -> None:
        self._retries = retries
        self._delay = delay
        self._opened = False

    def __enter__(self) -> _OpenClipboardContext:
        if sys.platform != "win32":
            raise ClipboardError("Win32 clipboard is only supported on Windows.")
        last_err = 0
        for _ in range(self._retries):
            if _user32.OpenClipboard(None):
                self._opened = True
                return self
            last_err = ctypes.get_last_error()
            time.sleep(self._delay)
        raise ClipboardError(f"Could not open Windows clipboard (Win32 error {last_err}).")

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._opened:
            _user32.CloseClipboard()
            self._opened = False


def get_sequence_number() -> int:
    """Return Windows clipboard sequence counter without acquiring clipboard locks."""
    if sys.platform != "win32":
        return 0
    return int(_user32.GetClipboardSequenceNumber())


def get_text(retries: int = 15, delay: float = 0.025) -> str | None:
    """Read CF_UNICODETEXT from the Windows clipboard, or None if no text is present."""
    with _OpenClipboardContext(retries=retries, delay=delay):
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            err = ctypes.get_last_error()
            raise ClipboardError(f"GlobalLock failed reading clipboard (Win32 error {err}).")
        try:
            text = ctypes.wstring_at(ptr)
            return text.replace("\r\n", "\n")
        finally:
            _kernel32.GlobalUnlock(handle)


def _write_global_bytes(fmt: int, payload: bytes, retries: int = 15, delay: float = 0.025) -> None:
    """Allocate a movable global buffer, copy payload into it, and publish to clipboard."""
    h_mem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
    if not h_mem:
        err = ctypes.get_last_error()
        raise ClipboardError(f"GlobalAlloc failed (Win32 error {err}).")

    ptr = _kernel32.GlobalLock(h_mem)
    if not ptr:
        err = ctypes.get_last_error()
        _kernel32.GlobalFree(h_mem)
        raise ClipboardError(f"GlobalLock failed (Win32 error {err}).")

    try:
        ctypes.memmove(ptr, payload, len(payload))
    finally:
        _kernel32.GlobalUnlock(h_mem)

    try:
        with _OpenClipboardContext(retries=retries, delay=delay):
            if not _user32.EmptyClipboard():
                err = ctypes.get_last_error()
                raise ClipboardError(f"EmptyClipboard failed (Win32 error {err}).")
            result = _user32.SetClipboardData(fmt, h_mem)
            if not result:
                err = ctypes.get_last_error()
                raise ClipboardError(f"SetClipboardData failed (Win32 error {err}).")
            # Ownership of h_mem transfers to Windows once SetClipboardData succeeds.
            h_mem = None
    finally:
        if h_mem:
            _kernel32.GlobalFree(h_mem)


def set_text(text: str, retries: int = 15, delay: float = 0.025) -> None:
    """Write UTF-16LE text (CF_UNICODETEXT) to the Windows clipboard."""
    normalized = text.replace("\r\n", "\n").replace("\n", "\r\n")
    encoded = normalized.encode("utf-16-le") + b"\x00\x00"
    _write_global_bytes(CF_UNICODETEXT, encoded, retries=retries, delay=delay)


def set_image_file(path: str | Path, retries: int = 15, delay: float = 0.025) -> None:
    """Copy an image file onto the Windows clipboard as CF_DIB so Ctrl+V pastes it in Chrome."""
    img_path = Path(path)
    with Image.open(img_path) as im:
        rgb = im.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="BMP")
    bmp_bytes = buf.getvalue()
    # BMP starts with a 14-byte BITMAPFILEHEADER; CF_DIB expects BITMAPINFOHEADER onward.
    dib_bytes = bmp_bytes[14:]
    _write_global_bytes(CF_DIB, dib_bytes, retries=retries, delay=delay)


class ClipboardRelayState:
    """Tracks clipboard sequence numbers and content hashes to avoid self-trigger loops."""

    def __init__(self) -> None:
        self.last_seq: int = get_sequence_number()
        self.last_outbound_text: str | None = None
        self.last_outbound_hash: str | None = None
        self.seen_inbound_hashes: set[str] = set()

    def publish_outbound(self, text: str) -> None:
        """Copy text to the clipboard and record its hash/sequence so watcher skips it."""
        set_text(text)
        self.last_outbound_text = text
        self.last_outbound_hash = _hash_text(text)
        self.last_seq = get_sequence_number()

    def remember_outbound(self, text: str) -> None:
        """Record a message delivered some other way (typed into Gemini) so [r] can still copy it."""
        self.last_outbound_text = text
        self.last_outbound_hash = _hash_text(text)

    def sync_sequence(self) -> None:
        """Advance stored sequence number to current clipboard state without processing it."""
        self.last_seq = get_sequence_number()

    def poll_new_text(self) -> str | None:
        """Return newly copied clipboard text if sequence changed and it is not outbound/seen."""
        seq = get_sequence_number()
        if seq == self.last_seq:
            return None
        self.last_seq = seq
        try:
            text = get_text()
        except ClipboardError:
            return None
        if not text or not text.strip():
            return None
        digest = _hash_text(text)
        if digest == self.last_outbound_hash or digest in self.seen_inbound_hashes:
            return None
        return text

    def mark_processed(self, text: str) -> None:
        """Remember an inbound clipboard payload so we do not execute it twice."""
        self.seen_inbound_hashes.add(_hash_text(text))
