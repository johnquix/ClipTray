"""Cross-desktop clipboard monitoring and restoration backends."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from typing import Callable, Mapping

from PyQt6.QtCore import QObject, QProcess, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusInterface, QDBusReply, QDBusServiceWatcher
from PyQt6.QtGui import QClipboard
from PyQt6.QtWidgets import QApplication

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


class RestoreGuard:
    """Suppresses self-triggered clipboard change events immediately after restore."""

    def __init__(self, ttl_seconds: float = 1.5, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._text: str | None = None
        self._expires_at: float = 0.0

    def mark_restored(self, text: str) -> None:
        """Record text we just pushed to the clipboard so echo events are ignored."""
        self._text = text
        self._expires_at = self._clock() + self.ttl_seconds

    def should_ignore(self, text: str) -> bool:
        """Return True when text matches a recently restored payload."""
        if self._text is None:
            return False
        if self._clock() > self._expires_at:
            self._text = None
            return False
        if text == self._text:
            self._text = None
            return True
        return False


class ClipboardBackend(QObject):
    """Base interface for clipboard capture and restore backends."""

    clipboard_text_changed = pyqtSignal(str)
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

    def _emit_if_external(self, text: str) -> None:
        if not text or not text.strip():
            return
        if self._guard.should_ignore(text):
            return
        self.clipboard_text_changed.emit(text)


class QtClipboardBackend(ClipboardBackend):
    """Clipboard backend using Qt's QClipboard (X11 and local fallback)."""

    def __init__(self, clipboard: QClipboard | None = None, poll_ms: int = 1000, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._clipboard = clipboard or QApplication.clipboard()
        self._last_seen = ""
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
        self._guard.mark_restored(text)
        self._last_seen = text
        self._clipboard.setText(text)
        return True

    @pyqtSlot()
    def _check_clipboard(self) -> None:
        mime = self._clipboard.mimeData()
        if mime is None or not mime.hasText():
            return
        text = mime.text()
        if not text or text == self._last_seen:
            return
        self._last_seen = text
        self._emit_if_external(text)


class WlClipboardBackend(ClipboardBackend):
    """Wayland clipboard backend using wl-paste --watch and wl-copy (KDE/wlroots)."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._watcher: QProcess | None = None
        self._fallback: QtClipboardBackend | None = None
        self._last_seen = ""

    def start(self) -> None:
        if not shutil.which("wl-paste") or not shutil.which("wl-copy"):
            msg = "wl-clipboard not found; falling back to Qt clipboard polling."
            print(f"Warning: {msg}", file=sys.stderr)
            self.status_changed.emit(msg)
            self._fallback = QtClipboardBackend(parent=self)
            self._fallback.clipboard_text_changed.connect(self._on_fallback_text)
            self._fallback.start()
            return

        self._watcher = QProcess(self)
        self._watcher.readyReadStandardOutput.connect(self._on_watch_output)
        self._watcher.errorOccurred.connect(self._on_watch_error)
        self._watcher.start("wl-paste", ["--watch", "echo", "1"])
        self._fetch_current_text()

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

        self._guard.mark_restored(text)
        self._last_seen = text
        try:
            proc = subprocess.Popen(
                ["wl-copy"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            assert proc.stdin is not None
            proc.stdin.write(text.encode("utf-8"))
            proc.stdin.close()
            return True
        except OSError as exc:
            print(f"Warning: wl-copy failed: {exc}", file=sys.stderr)
            return False

    @pyqtSlot()
    def _on_watch_output(self) -> None:
        if self._watcher is None:
            return
        self._watcher.readAllStandardOutput()
        self._fetch_current_text()

    @pyqtSlot(QProcess.ProcessError)
    def _on_watch_error(self, _error: QProcess.ProcessError) -> None:
        msg = "wl-paste watcher failed; falling back to Qt clipboard."
        print(f"Warning: {msg}", file=sys.stderr)
        self.status_changed.emit(msg)
        if self._fallback is None:
            self._fallback = QtClipboardBackend(parent=self)
            self._fallback.clipboard_text_changed.connect(self._on_fallback_text)
            self._fallback.start()

    def _fetch_current_text(self) -> None:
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
        if not any(t.startswith("text/plain") for t in mime_types):
            return

        mime_arg = "text/plain;charset=utf-8" if "text/plain;charset=utf-8" in mime_types else "text/plain"
        try:
            paste_res = subprocess.run(
                ["wl-paste", "--no-newline", "--type", mime_arg],
                capture_output=True,
                timeout=1.0,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return

        if paste_res.returncode != 0:
            return
        text = paste_res.stdout.decode("utf-8", errors="replace")
        if not text or text == self._last_seen:
            return
        self._last_seen = text
        self._emit_if_external(text)

    @pyqtSlot(str)
    def _on_fallback_text(self, text: str) -> None:
        if not text or text == self._last_seen:
            return
        self._last_seen = text
        self._emit_if_external(text)


class GnomeDbusBackend(ClipboardBackend):
    """GNOME Wayland backend talking to cliptray-gnome@local over Session D-Bus."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._bus = QDBusConnection.sessionBus()
        self._watcher: QDBusServiceWatcher | None = None
        self._qt_fallback = QtClipboardBackend(parent=self)
        self._qt_fallback.clipboard_text_changed.connect(self._on_dbus_text_changed)
        self._last_seen = ""
        self._dbus_connected = False

    def start(self) -> None:
        self._qt_fallback.start()
        self._dbus_connected = self._bus.connect(
            DBUS_SERVICE,
            DBUS_PATH,
            DBUS_INTERFACE,
            "ClipboardTextChanged",
            self._on_dbus_text_changed,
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
        if self._dbus_connected:
            self._bus.disconnect(
                DBUS_SERVICE,
                DBUS_PATH,
                DBUS_INTERFACE,
                "ClipboardTextChanged",
                self._on_dbus_text_changed,
            )
            self._dbus_connected = False

    def set_text(self, text: str) -> bool:
        self._guard.mark_restored(text)
        self._last_seen = text
        iface = self._make_interface()
        if iface.isValid():
            reply = QDBusReply(iface.call("SetClipboardText", text))
            if reply.isValid() and bool(reply.value()):
                self._qt_fallback._guard.mark_restored(text)
                self._qt_fallback._last_seen = text
                return True
        return self._qt_fallback.set_text(text)

    def _make_interface(self) -> QDBusInterface:
        return QDBusInterface(DBUS_SERVICE, DBUS_PATH, DBUS_INTERFACE, self._bus)

    def _is_extension_ready(self) -> bool:
        return self._make_interface().isValid()

    @pyqtSlot(str)
    def _sync_initial_from_extension(self, _service: str = "") -> None:
        iface = self._make_interface()
        if not iface.isValid():
            return
        reply = QDBusReply(iface.call("GetClipboardText"))
        if not reply.isValid():
            return
        text = str(reply.value())
        if text and text != self._last_seen:
            self._last_seen = text
            self._emit_if_external(text)

    @pyqtSlot(str)
    def _on_dbus_text_changed(self, text: str) -> None:
        if not text or text == self._last_seen:
            return
        self._last_seen = text
        self._emit_if_external(text)


def create_backend(env: Mapping[str, str] | None = None, parent: QObject | None = None) -> ClipboardBackend:
    """Instantiate the best clipboard backend for the active desktop session."""
    mode = detect_backend_mode(env)
    if mode == "gnome-wayland":
        return GnomeDbusBackend(parent=parent)
    if mode == "wayland-data-control":
        return WlClipboardBackend(parent=parent)
    return QtClipboardBackend(parent=parent)
