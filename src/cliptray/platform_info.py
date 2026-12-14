"""Pure-Python desktop detection, auto-paste checks, and restore guards (no Qt dependency)."""

from __future__ import annotations

import ctypes
import os
import shutil
import time
from typing import Callable, Mapping

DBUS_SERVICE = "org.cliptray.GnomeClipboard"
DBUS_PATH = "/org/cliptray/GnomeClipboard"
DBUS_INTERFACE = "org.cliptray.ClipTray.GnomeClipboard1"


def detect_backend_mode(env: Mapping[str, str] | None = None) -> str:
    """Choose the clipboard backend mode for the current desktop session."""
    source = env if env is not None else os.environ
    session_type = source.get("XDG_SESSION_TYPE", "").strip().lower()
    wayland_display = source.get("WAYLAND_DISPLAY", "").strip()
    desktop = source.get("XDG_CURRENT_DESKTOP", "").strip().upper()

    is_wayland = session_type == "wayland" or (session_type == "" and bool(wayland_display))
    if not is_wayland:
        return "x11"
    if "GNOME" in desktop:
        return "gnome-wayland"
    return "wayland-data-control"


def detect_autopaste_support(mode: str) -> tuple[bool, str]:
    """Report whether Ctrl+V simulation is available for the given backend mode."""
    if mode == "gnome-wayland":
        return (True, "cliptray-gnome@local (Clutter virtual keyboard)")
    if mode == "wayland-data-control":
        if shutil.which("ydotool"):
            return (True, "ydotool")
        if shutil.which("wtype"):
            return (True, "wtype")
        return (False, "none (install ydotool or wtype for Wayland auto-paste)")
    if shutil.which("xdotool"):
        return (True, "xdotool")
    try:
        ctypes.CDLL("libXtst.so.6")
        return (True, "libXtst")
    except OSError:
        return (False, "none (install xdotool for X11 auto-paste)")


def escape_menu_text(text: str) -> str:
    """Escape ampersands so Qt does not turn text characters into mnemonics."""
    return text.replace("&", "&&")


class RestoreGuard:
    """Suppresses self-triggered clipboard change events immediately after restore."""

    def __init__(self, ttl_seconds: float = 1.5, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._token: tuple[str, str] | None = None
        self._expires_at: float = 0.0

    def mark_restored(self, value: str | tuple[str, str]) -> None:
        """Record text or ('image', sha256) we just pushed to the clipboard."""
        self._token = ("text", value) if isinstance(value, str) else value
        self._expires_at = self._clock() + self.ttl_seconds

    def should_ignore(self, value: str | tuple[str, str]) -> bool:
        """Return True when value matches a recently restored payload."""
        if self._token is None:
            return False
        if self._clock() > self._expires_at:
            self._token = None
            return False
        token = ("text", value) if isinstance(value, str) else value
        if token == self._token:
            self._token = None
            return True
        return False
