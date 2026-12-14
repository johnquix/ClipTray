"""Offline tests for backend detection, image normalization, restore guard, and auto-paste."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for path in (str(ROOT_DIR), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

from cliptray.history import ClipboardHistory
from cliptray.platform_info import (
    RestoreGuard,
    detect_autopaste_support,
    detect_backend_mode,
    escape_menu_text,
)
from tests.test_history import make_minimal_png

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    from cliptray.backends import ClipboardBackend, normalize_image_to_png
    from cliptray.tray import ClipTrayApp

    HAS_PYQT6 = True
except ImportError:
    HAS_PYQT6 = False
    QApplication = None  # type: ignore[assignment]
    ClipboardBackend = object  # type: ignore[assignment,misc]


if HAS_PYQT6:

    class _FakeBackend(ClipboardBackend):
        def __init__(self) -> None:
            super().__init__()
            self.set_text_calls: list[str] = []
            self.set_image_calls: list[bytes] = []
            self.paste_calls = 0

        def set_text(self, text: str) -> bool:
            self.set_text_calls.append(text)
            return True

        def set_image(self, png_bytes: bytes) -> bool:
            self.set_image_calls.append(png_bytes)
            return True

        def paste_active(self) -> bool:
            self.paste_calls += 1
            return True


class TestBackendsAndTrayHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([]) if HAS_PYQT6 else None

    def test_detect_backend_mode_selects_gnome_wayland(self) -> None:
        mode = detect_backend_mode(
            {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "GNOME", "WAYLAND_DISPLAY": "wayland-0"}
        )
        self.assertEqual(mode, "gnome-wayland")

    def test_detect_backend_mode_selects_wayland_data_control_for_kde(self) -> None:
        mode = detect_backend_mode(
            {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE", "WAYLAND_DISPLAY": "wayland-0"}
        )
        self.assertEqual(mode, "wayland-data-control")

    def test_detect_backend_mode_selects_x11_for_x11_sessions(self) -> None:
        self.assertEqual(
            detect_backend_mode({"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "GNOME"}),
            "x11",
        )
        self.assertEqual(
            detect_backend_mode({"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "KDE"}),
            "x11",
        )

    def test_detect_autopaste_support_reports_gnome_bridge_on_gnome_wayland(self) -> None:
        ok, method = detect_autopaste_support("gnome-wayland")
        self.assertTrue(ok)
        self.assertIn("cliptray-gnome@local", method)

    @unittest.skipUnless(HAS_PYQT6, "PyQt6 not installed")
    def test_normalize_image_to_png_accepts_valid_png_and_rejects_oversized(self) -> None:
        png = make_minimal_png(10, 6)
        parsed = normalize_image_to_png(png, max_bytes=1024)
        self.assertEqual(parsed, (png, 10, 6))
        self.assertIsNone(normalize_image_to_png(png, max_bytes=10))
        self.assertIsNone(normalize_image_to_png(b"not-an-image"))

    def test_restore_guard_suppresses_immediate_text_and_image_echoes_once(self) -> None:
        now = [100.0]
        guard = RestoreGuard(ttl_seconds=1.5, clock=lambda: now[0])
        guard.mark_restored("vendor@example.com")
        self.assertTrue(guard.should_ignore("vendor@example.com"))
        self.assertFalse(guard.should_ignore("vendor@example.com"))

        guard.mark_restored(("image", "abc123"))
        self.assertTrue(guard.should_ignore(("image", "abc123")))
        self.assertFalse(guard.should_ignore(("image", "abc123")))

    def test_restore_guard_allows_different_text_and_expires_after_ttl(self) -> None:
        now = [100.0]
        guard = RestoreGuard(ttl_seconds=1.5, clock=lambda: now[0])
        guard.mark_restored("first")
        self.assertFalse(guard.should_ignore("different"))

        guard.mark_restored("second")
        now[0] = 102.0
        self.assertFalse(guard.should_ignore("second"))

    def test_escape_menu_text_doubles_ampersands_for_qt_labels(self) -> None:
        self.assertEqual(escape_menu_text("https://example.com?a=1&b=2"), "https://example.com?a=1&&b=2")

    @unittest.skipUnless(HAS_PYQT6, "PyQt6 not installed")
    def test_tray_restore_triggers_autopaste_when_enabled_and_skips_when_disabled(self) -> None:
        assert self._app is not None
        png = make_minimal_png(5, 5)
        history = ClipboardHistory()
        history.add_text("hello")
        history.add_image(png)

        backend = _FakeBackend()
        tray = ClipTrayApp(history=history, backend=backend, auto_paste=True, paste_delay_ms=0)
        tray._restore_index(1)  # "hello"
        self._app.processEvents()
        self.assertEqual(backend.set_text_calls, ["hello"])
        self.assertEqual(backend.paste_calls, 1)

        tray_no_paste = ClipTrayApp(history=history, backend=backend, auto_paste=False, paste_delay_ms=0)
        tray_no_paste._restore_index(1)  # png moved to index 1 after "hello" was promoted
        self._app.processEvents()
        self.assertEqual(backend.set_image_calls, [png])
        self.assertEqual(backend.paste_calls, 1)


if __name__ == "__main__":
    unittest.main()
