"""Offline tests for backend detection, restore loop suppression, and menu escaping."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cliptray.backends import RestoreGuard, detect_backend_mode
from cliptray.tray import escape_menu_text


class TestBackendsAndTrayHelpers(unittest.TestCase):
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

    def test_restore_guard_suppresses_immediate_echo_only_once(self) -> None:
        now = [100.0]
        guard = RestoreGuard(ttl_seconds=1.5, clock=lambda: now[0])
        guard.mark_restored("vendor@example.com")

        self.assertTrue(guard.should_ignore("vendor@example.com"))
        self.assertFalse(guard.should_ignore("vendor@example.com"))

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


if __name__ == "__main__":
    unittest.main()
