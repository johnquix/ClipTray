"""Cross-desktop clipboard monitoring, image handling, and auto-paste backends."""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import time
from typing import Callable, Mapping

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QProcess, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusInterface, QDBusReply, QDBusServiceWatcher
from PyQt6.QtGui import QClipboard, QImage
from PyQt6.QtWidgets import QApplication

from cliptray.history import MAX_IMAGE_BYTES, PNG_SIGNATURE, parse_png_dimensions

DBUS_SERVICE = "org.cliptray.GnomeClipboard"
DBUS_PATH = "/org/cliptray/GnomeClipboard"
DBUS_INTERFACE = "org.cliptray.ClipTray.GnomeClipboard1"
IMAGE_MIME_TYPES = ("image/png", "image/jpeg", "image/webp", "image/bmp")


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


def normalize_image_to_png(raw_bytes: bytes, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, int, int] | None:
    """Validate and convert image bytes into a bounded PNG payload + dimensions."""
    if not raw_bytes:
        return None
    if raw_bytes[:8] == PNG_SIGNATURE:
        if len(raw_bytes) > max_bytes:
            return None
        width, height = parse_png_dimensions(raw_bytes)
        if width > 0 and height > 0:
            return (raw_bytes, width, height)

    image = QImage.fromData(raw_bytes)
    if image.isNull():
        return None
    return qimage_to_png(image, max_bytes=max_bytes)


def qimage_to_png(image: QImage, max_bytes: int = MAX_IMAGE_BYTES) -> tuple[bytes, int, int] | None:
    """Encode a QImage as PNG bytes if within max_bytes."""
    if image.isNull():
        return None
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    ok = image.save(buf, "PNG")
    png_bytes = bytes(buf.data())
    buf.close()
    if not ok or not png_bytes or len(png_bytes) > max_bytes:
        return None
    return (png_bytes, image.width(), image.height())


def image_digest(data: bytes) -> str:
    """Return SHA-256 hex digest for deduplicating image payloads."""
    return hashlib.sha256(data).hexdigest()


def _x11_xtest_ctrl_v() -> bool:
    """Simulate Ctrl+V on X11 using libX11 + libXtst without external binaries."""
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        xtst = ctypes.CDLL("libXtst.so.6")
    except OSError:
        return False

    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XFlush.argtypes = [ctypes.c_void_p]
    x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    x11.XKeysymToKeycode.restype = ctypes.c_uint
    xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeKeyEvent.restype = ctypes.c_int

    display = x11.XOpenDisplay(None)
    if not display:
        return False
    try:
        ctrl_code = x11.XKeysymToKeycode(display, 0xFFE3)  # XK_Control_L
        v_code = x11.XKeysymToKeycode(display, 0x0076)  # XK_v
        if not ctrl_code or not v_code:
            return False
        xtst.XTestFakeKeyEvent(display, ctrl_code, 1, 0)
        xtst.XTestFakeKeyEvent(display, v_code, 1, 0)
        xtst.XTestFakeKeyEvent(display, v_code, 0, 0)
        xtst.XTestFakeKeyEvent(display, ctrl_code, 0, 0)
        x11.XFlush(display)
        return True
    finally:
        x11.XCloseDisplay(display)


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


class ClipboardBackend(QObject):
    """Base interface for clipboard capture, restore, and paste simulation."""

    clipboard_text_changed = pyqtSignal(str)
    clipboard_image_changed = pyqtSignal(bytes, int, int)
    status_changed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._guard = RestoreGuard()

    def start(self) -> None:
        """Start monitoring the system clipboard."""

    def stop(self) -> None:
        """Stop monitoring and clean up subprocesses or signal hooks."""

    def set_text(self, text: str) -> bool:
        """Write text to the active clipboard; return True on success."""
        raise NotImplementedError

    def set_image(self, png_bytes: bytes) -> bool:
        """Write PNG image bytes to the active clipboard; return True on success."""
        raise NotImplementedError

    def paste_active(self) -> bool:
        """Simulate Ctrl+V into the active window; return True when dispatched."""
        return False

    def _emit_if_external_text(self, text: str) -> None:
        if not text or not text.strip():
            return
        if self._guard.should_ignore(("text", text)):
            return
        self.clipboard_text_changed.emit(text)

    def _emit_if_external_image(self, png_bytes: bytes, width: int, height: int) -> None:
        if not png_bytes:
            return
        digest = image_digest(png_bytes)
        if self._guard.should_ignore(("image", digest)):
            return
        self.clipboard_image_changed.emit(png_bytes, width, height)


class QtClipboardBackend(ClipboardBackend):
    """Clipboard backend using Qt's QClipboard (X11 and local fallback)."""

    def __init__(self, clipboard: QClipboard | None = None, poll_ms: int = 1000, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._clipboard = clipboard or QApplication.clipboard()
        self._last_token: tuple[str, str] | None = None
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(poll_ms)
        self._poll_timer.timeout.connect(self._check_clipboard)

    def start(self) -> None:
        self._clipboard.dataChanged.connect(self._check_clipboard)
        self._poll_timer.start()
        self._check_clipboard()

    def stop(self) -> None:
        self._poll_timer.stop()
        try:
            self._clipboard.dataChanged.disconnect(self._check_clipboard)
        except TypeError:
            pass

    def set_text(self, text: str) -> bool:
        self._guard.mark_restored(("text", text))
        self._last_token = ("text", text)
        self._clipboard.setText(text)
        return True

    def set_image(self, png_bytes: bytes) -> bool:
        image = QImage.fromData(png_bytes, "PNG")
        if image.isNull():
            return False
        digest = image_digest(png_bytes)
        self._guard.mark_restored(("image", digest))
        self._last_token = ("image", digest)
        self._clipboard.setImage(image)
        return True

    def paste_active(self) -> bool:
        if shutil.which("xdotool"):
            try:
                res = subprocess.run(
                    ["xdotool", "key", "--clearmodifiers", "ctrl+v"],
                    capture_output=True,
                    timeout=1.0,
                    check=False,
                )
                return res.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        return _x11_xtest_ctrl_v()

    @pyqtSlot()
    def _check_clipboard(self) -> None:
        mime = self._clipboard.mimeData()
        if mime is None:
            return
        if mime.hasText():
            text = mime.text()
            token = ("text", text)
            if text and token != self._last_token:
                self._last_token = token
                self._emit_if_external_text(text)
            return
        if mime.hasImage():
            normalized = qimage_to_png(self._clipboard.image())
            if normalized is None:
                return
            png_bytes, width, height = normalized
            token = ("image", image_digest(png_bytes))
            if token != self._last_token:
                self._last_token = token
                self._emit_if_external_image(png_bytes, width, height)


class WlClipboardBackend(ClipboardBackend):
    """Wayland clipboard backend using wl-paste --watch and wl-copy (KDE/wlroots)."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._watcher: QProcess | None = None
        self._fallback: QtClipboardBackend | None = None
        self._last_token: tuple[str, str] | None = None

    def start(self) -> None:
        if not shutil.which("wl-paste") or not shutil.which("wl-copy"):
            msg = "wl-clipboard not found; falling back to Qt clipboard polling."
            print(f"Warning: {msg}", file=sys.stderr)
            self.status_changed.emit(msg)
            self._start_fallback()
            return

        self._watcher = QProcess(self)
        self._watcher.readyReadStandardOutput.connect(self._on_watch_output)
        self._watcher.errorOccurred.connect(self._on_watch_error)
        self._watcher.start("wl-paste", ["--watch", "echo", "1"])
        self._fetch_current_selection()

    def stop(self) -> None:
        if self._fallback is not None:
            self._fallback.stop()
            self._fallback = None
        if self._watcher is not None:
            self._watcher.kill()
            self._watcher.waitForFinished(1000)
            self._watcher = None

    def set_text(self, text: str) -> bool:
        if self._fallback is not None:
            return self._fallback.set_text(text)

        self._guard.mark_restored(("text", text))
        self._last_token = ("text", text)
        return self._run_wl_copy([], text.encode("utf-8"))

    def set_image(self, png_bytes: bytes) -> bool:
        if self._fallback is not None:
            return self._fallback.set_image(png_bytes)

        digest = image_digest(png_bytes)
        self._guard.mark_restored(("image", digest))
        self._last_token = ("image", digest)
        return self._run_wl_copy(["--type", "image/png"], png_bytes)

    def paste_active(self) -> bool:
        if shutil.which("ydotool"):
            try:
                res = subprocess.run(
                    ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"],
                    capture_output=True,
                    timeout=1.0,
                    check=False,
                )
                return res.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        if shutil.which("wtype"):
            try:
                res = subprocess.run(
                    ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"],
                    capture_output=True,
                    timeout=1.0,
                    check=False,
                )
                return res.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        return False

    def _run_wl_copy(self, extra_args: list[str], payload: bytes) -> bool:
        try:
            proc = subprocess.Popen(
                ["wl-copy", *extra_args],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            assert proc.stdin is not None
            proc.stdin.write(payload)
            proc.stdin.close()
            return True
        except OSError as exc:
            print(f"Warning: wl-copy failed: {exc}", file=sys.stderr)
            return False

    def _start_fallback(self) -> None:
        if self._fallback is not None:
            return
        self._fallback = QtClipboardBackend(parent=self)
        self._fallback.clipboard_text_changed.connect(self._on_fallback_text)
        self._fallback.clipboard_image_changed.connect(self._on_fallback_image)
        self._fallback.start()

    @pyqtSlot()
    def _on_watch_output(self) -> None:
        if self._watcher is None:
            return
        self._watcher.readAllStandardOutput()
        self._fetch_current_selection()

    @pyqtSlot(QProcess.ProcessError)
    def _on_watch_error(self, _error: QProcess.ProcessError) -> None:
        msg = "wl-paste watcher failed; falling back to Qt clipboard."
        print(f"Warning: {msg}", file=sys.stderr)
        self.status_changed.emit(msg)
        self._start_fallback()

    def _fetch_current_selection(self) -> None:
        try:
            types_res = subprocess.run(
                ["wl-paste", "--list-types"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return

        if types_res.returncode != 0:
            return
        mime_types = {line.strip() for line in types_res.stdout.splitlines() if line.strip()}

        if any(t.startswith("text/plain") for t in mime_types):
            mime_arg = "text/plain;charset=utf-8" if "text/plain;charset=utf-8" in mime_types else "text/plain"
            raw = self._read_wl_paste(mime_arg, no_newline=True)
            if raw is None:
                return
            text = raw.decode("utf-8", errors="replace")
            token = ("text", text)
            if text and token != self._last_token:
                self._last_token = token
                self._emit_if_external_text(text)
            return

        image_mime = next((m for m in IMAGE_MIME_TYPES if m in mime_types), None)
        if image_mime is None:
            return
        raw_img = self._read_wl_paste(image_mime, no_newline=False)
        if raw_img is None:
            return
        normalized = normalize_image_to_png(raw_img)
        if normalized is None:
            return
        png_bytes, width, height = normalized
        token = ("image", image_digest(png_bytes))
        if token != self._last_token:
            self._last_token = token
            self._emit_if_external_image(png_bytes, width, height)

    def _read_wl_paste(self, mime_type: str, no_newline: bool) -> bytes | None:
        args = ["wl-paste"]
        if no_newline:
            args.append("--no-newline")
        args.extend(["--type", mime_type])
        try:
            res = subprocess.run(args, capture_output=True, timeout=1.5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return res.stdout if res.returncode == 0 else None

    @pyqtSlot(str)
    def _on_fallback_text(self, text: str) -> None:
        token = ("text", text)
        if not text or token == self._last_token:
            return
        self._last_token = token
        self._emit_if_external_text(text)

    @pyqtSlot(bytes, int, int)
    def _on_fallback_image(self, png_bytes: bytes, width: int, height: int) -> None:
        token = ("image", image_digest(png_bytes))
        if not png_bytes or token == self._last_token:
            return
        self._last_token = token
        self._emit_if_external_image(png_bytes, width, height)


class GnomeDbusBackend(ClipboardBackend):
    """GNOME Wayland backend talking to cliptray-gnome@local over Session D-Bus."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._bus = QDBusConnection.sessionBus()
        self._watcher: QDBusServiceWatcher | None = None
        self._qt_fallback = QtClipboardBackend(parent=self)
        self._qt_fallback.clipboard_text_changed.connect(self._on_dbus_text_changed)
        self._qt_fallback.clipboard_image_changed.connect(self._on_fallback_image)
        self._last_token: tuple[str, str] | None = None
        self._text_connected = False
        self._image_connected = False

    def start(self) -> None:
        self._qt_fallback.start()
        self._text_connected = self._bus.connect(
            DBUS_SERVICE,
            DBUS_PATH,
            DBUS_INTERFACE,
            "ClipboardTextChanged",
            self._on_dbus_text_changed,
        )
        self._image_connected = self._bus.connect(
            DBUS_SERVICE,
            DBUS_PATH,
            DBUS_INTERFACE,
            "ClipboardImageChanged",
            self._on_dbus_image_changed,
        )
        self._watcher = QDBusServiceWatcher(
            DBUS_SERVICE,
            self._bus,
            QDBusServiceWatcher.WatchModeFlag.WatchForRegistration,
            self,
        )
        self._watcher.serviceRegistered.connect(self._sync_initial_from_extension)

        if self._is_extension_ready():
            self._sync_initial_from_extension()
        else:
            msg = "GNOME clipboard bridge extension not active; run 'cliptray install' and re-login."
            print(f"Warning: {msg}", file=sys.stderr)
            self.status_changed.emit(msg)

    def stop(self) -> None:
        self._qt_fallback.stop()
        if self._text_connected:
            self._bus.disconnect(
                DBUS_SERVICE,
                DBUS_PATH,
                DBUS_INTERFACE,
                "ClipboardTextChanged",
                self._on_dbus_text_changed,
            )
            self._text_connected = False
        if self._image_connected:
            self._bus.disconnect(
                DBUS_SERVICE,
                DBUS_PATH,
                DBUS_INTERFACE,
                "ClipboardImageChanged",
                self._on_dbus_image_changed,
            )
            self._image_connected = False

    def set_text(self, text: str) -> bool:
        self._guard.mark_restored(("text", text))
        self._last_token = ("text", text)
        iface = self._make_interface()
        if iface.isValid():
            reply = QDBusReply(iface.call("SetClipboardText", text))
            if reply.isValid() and bool(reply.value()):
                self._qt_fallback._guard.mark_restored(("text", text))
                self._qt_fallback._last_token = ("text", text)
                return True
        return self._qt_fallback.set_text(text)

    def set_image(self, png_bytes: bytes) -> bool:
        digest = image_digest(png_bytes)
        self._guard.mark_restored(("image", digest))
        self._last_token = ("image", digest)
        iface = self._make_interface()
        if iface.isValid():
            reply = QDBusReply(iface.call("SetClipboardImage", QByteArray(png_bytes), "image/png"))
            if reply.isValid() and bool(reply.value()):
                self._qt_fallback._guard.mark_restored(("image", digest))
                self._qt_fallback._last_token = ("image", digest)
                return True
        return self._qt_fallback.set_image(png_bytes)

    def paste_active(self) -> bool:
        iface = self._make_interface()
        if not iface.isValid():
            return False
        reply = QDBusReply(iface.call("PasteShortcut"))
        return reply.isValid() and bool(reply.value())

    def _make_interface(self) -> QDBusInterface:
        return QDBusInterface(DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE, self._bus)

    def _is_extension_ready(self) -> bool:
        return self._make_interface().isValid()

    @pyqtSlot(str)
    def _sync_initial_from_extension(self, _service: str = "") -> None:
        iface = self._make_interface()
        if not iface.isValid():
            return
        text_reply = QDBusReply(iface.call("GetClipboardText"))
        if text_reply.isValid():
            text = str(text_reply.value())
            if text:
                self._on_dbus_text_changed(text)
                return
        img_reply = QDBusReply(iface.call("GetClipboardImage"))
        if img_reply.isValid():
            raw = img_reply.value()
            if raw:
                self._on_dbus_image_changed(QByteArray(raw))

    @pyqtSlot(str)
    def _on_dbus_text_changed(self, text: str) -> None:
        token = ("text", text)
        if not text or token == self._last_token:
            return
        self._last_token = token
        self._emit_if_external_text(text)

    @pyqtSlot(QByteArray)
    def _on_dbus_image_changed(self, data: QByteArray) -> None:
        raw = bytes(data)
        if not raw:
            return
        normalized = normalize_image_to_png(raw)
        if normalized is None:
            return
        png_bytes, width, height = normalized
        self._on_fallback_image(png_bytes, width, height)

    @pyqtSlot(bytes, int, int)
    def _on_fallback_image(self, png_bytes: bytes, width: int, height: int) -> None:
        token = ("image", image_digest(png_bytes))
        if not png_bytes or token == self._last_token:
            return
        self._last_token = token
        self._emit_if_external_image(png_bytes, width, height)


def create_backend(env: Mapping[str, str] | None = None, parent: QObject | None = None) -> ClipboardBackend:
    """Instantiate the best clipboard backend for the active desktop session."""
    mode = detect_backend_mode(env)
    if mode == "gnome-wayland":
        return GnomeDbusBackend(parent=parent)
    if mode == "wayland-data-control":
        return WlClipboardBackend(parent=parent)
    return QtClipboardBackend(parent=parent)
