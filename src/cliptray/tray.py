"""Minimal PyQt6 system tray icon and 20-item clipboard menu."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QColor, QCursor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from cliptray.backends import ClipboardBackend, create_backend
from cliptray.history import ClipboardHistory, HistoryEntry, format_entry_label, get_history_path


def make_clipboard_icon() -> QIcon:
    """Return the themed edit-paste icon or a crisp drawn monochrome fallback."""
    themed = QIcon.fromTheme("edit-paste")
    if not themed.isNull():
        return themed

    icon = QIcon()
    for size in (24, 48):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        stroke = max(1.5, size / 14.0)
        pen = QPen(QColor("#ECEFF4"), stroke)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        pad = size * 0.2
        board_w = size - 2 * pad
        board_h = size * 0.68
        board_y = size * 0.22
        painter.drawRoundedRect(int(pad), int(board_y), int(board_w), int(board_h), 3, 3)

        clip_w = board_w * 0.48
        clip_x = (size - clip_w) / 2
        clip_h = size * 0.14
        painter.drawRoundedRect(int(clip_x), int(board_y - clip_h * 0.55), int(clip_w), int(clip_h), 2, 2)
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def escape_menu_text(text: str) -> str:
    """Escape ampersands so Qt does not turn text characters into mnemonics."""
    return text.replace("&", "&&")


def make_thumbnail_icon(png_bytes: bytes, size: int = 24) -> QIcon:
    """Create a scaled QIcon thumbnail from PNG bytes, or empty QIcon if invalid."""
    pixmap = QPixmap()
    if not png_bytes or not pixmap.loadFromData(png_bytes, "PNG"):
        return QIcon()
    scaled = pixmap.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    return QIcon(scaled)


class ClipTrayApp:
    """Coordinates ClipboardHistory, backend events, and the QSystemTrayIcon menu."""

    def __init__(
        self,
        history: ClipboardHistory,
        backend: ClipboardBackend,
        auto_paste: bool = True,
        paste_delay_ms: int = 120,
    ) -> None:
        self.history = history
        self.backend = backend
        self.auto_paste = auto_paste
        self.paste_delay_ms = paste_delay_ms

        self.tray = QSystemTrayIcon()
        self.tray.setIcon(make_clipboard_icon())
        self.tray.setToolTip("ClipTray (last 20 clipboard items)")

        self.menu = QMenu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)

        self.backend.clipboard_text_changed.connect(self._on_clipboard_text)
        self.backend.clipboard_image_changed.connect(self._on_clipboard_image)
        self.backend.status_changed.connect(self._on_status_changed)

        self.rebuild_menu()

    def start(self) -> None:
        """Show the tray icon and begin watching the clipboard."""
        self.tray.show()
        self.backend.start()

    def stop(self) -> None:
        """Stop watching the clipboard and hide the tray icon."""
        self.backend.stop()
        self.tray.hide()

    def rebuild_menu(self) -> None:
        """Regenerate the flat 20-item tray menu."""
        self.menu.clear()
        entries = self.history.entries

        if not entries:
            empty_action = QAction("Clipboard history is empty", self.menu)
            empty_action.setEnabled(False)
            self.menu.addAction(empty_action)
        else:
            for index, entry in enumerate(entries):
                self.menu.addAction(self._build_entry_action(index, entry))

        self.menu.addSeparator()

        clear_action = QAction("Clear History", self.menu)
        clear_action.setEnabled(bool(entries))
        clear_action.triggered.connect(self._clear_history)
        self.menu.addAction(clear_action)

        quit_action = QAction("Quit", self.menu)
        quit_action.triggered.connect(self._quit)
        self.menu.addAction(quit_action)

    def _build_entry_action(self, index: int, entry: HistoryEntry) -> QAction:
        label = escape_menu_text(f"{index + 1}. {format_entry_label(entry)}")
        action = QAction(label, self.menu)
        if entry.kind == "text":
            action.setToolTip(entry.text[:300])
        else:
            raw = self.history.get_image_bytes(entry)
            if raw:
                action.setIcon(make_thumbnail_icon(raw))
            action.setToolTip(format_entry_label(entry))
        action.triggered.connect(lambda _checked=False, i=index: self._restore_index(i))
        return action

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.Context,
        ):
            self.menu.popup(QCursor.pos())

    def _on_clipboard_text(self, text: str) -> None:
        if self.history.add_text(text):
            self.rebuild_menu()

    def _on_clipboard_image(self, png_bytes: bytes, width: int, height: int) -> None:
        if self.history.add_image(png_bytes, width=width, height=height):
            self.rebuild_menu()

    def _on_status_changed(self, message: str) -> None:
        self.tray.setToolTip(f"ClipTray — {message}")

    def _restore_index(self, index: int) -> None:
        chosen = self.history.select(index)
        if chosen is None:
            return

        restored = False
        if chosen.kind == "text":
            restored = self.backend.set_text(chosen.text)
        else:
            raw = self.history.get_image_bytes(chosen)
            if raw:
                restored = self.backend.set_image(raw)

        self.rebuild_menu()
        if restored and self.auto_paste:
            QTimer.singleShot(self.paste_delay_ms, self.backend.paste_active)

    def _clear_history(self) -> None:
        self.history.clear()
        self.rebuild_menu()

    def _quit(self) -> None:
        self.stop()
        app = QApplication.instance()
        if app is not None:
            app.quit()


def wait_for_system_tray(app: QApplication, timeout_seconds: float = 5.0, poll_interval: float = 0.25) -> bool:
    """Wait briefly at login/autostart for the desktop panel tray to register."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while not QSystemTrayIcon.isSystemTrayAvailable():
        if time.monotonic() >= deadline:
            return False
        app.processEvents()
        time.sleep(poll_interval)
    return True


def run_tray(persist: bool = True, auto_paste: bool = True, storage_path: Path | None = None) -> int:
    """Launch the ClipTray Qt event loop and return its exit code."""
    app = QApplication(sys.argv)
    app.setApplicationName("cliptray")
    app.setQuitOnLastWindowClosed(False)

    if not wait_for_system_tray(app):
        print(
            "Error: No system tray detected in this session. "
            "On GNOME, ensure AppIndicator support is enabled ('cliptray install' or 'cliptray doctor').",
            file=sys.stderr,
        )
        return 1

    path = (storage_path or get_history_path()) if persist else None
    history = ClipboardHistory(storage_path=path)
    history.load()

    backend = create_backend()
    tray_app = ClipTrayApp(history=history, backend=backend, auto_paste=auto_paste)
    tray_app.start()
    return app.exec()
