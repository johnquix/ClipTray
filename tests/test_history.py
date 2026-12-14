"""Offline behavioral tests for ClipboardHistory and preview formatting."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cliptray.history import MAX_HISTORY_ITEMS, ClipboardHistory, format_preview


class TestHistoryBehavior(unittest.TestCase):
    def test_enforces_20_item_cap_keeping_newest_first(self) -> None:
        history = ClipboardHistory()
        for i in range(1, 26):
            self.assertTrue(history.add(f"item-{i}"))

        self.assertEqual(len(history.items), MAX_HISTORY_ITEMS)
        self.assertEqual(history.items[0], "item-25")
        self.assertEqual(history.items[-1], "item-6")

    def test_deduplicates_repeat_copies_by_moving_to_front(self) -> None:
        history = ClipboardHistory()
        history.add("vendor@example.com")
        history.add("Subject: Q1 Quote")
        history.add("Body paragraph")

        self.assertFalse(history.add("Body paragraph"))
        self.assertTrue(history.add("vendor@example.com"))
        self.assertEqual(
            history.items,
            ["vendor@example.com", "Body paragraph", "Subject: Q1 Quote"],
        )

    def test_ignores_empty_and_whitespace_only_entries(self) -> None:
        history = ClipboardHistory()
        self.assertFalse(history.add(""))
        self.assertFalse(history.add("   \n\t  "))
        self.assertEqual(history.items, [])

    def test_select_promotes_chosen_item_and_preserves_multiline_exact_text(self) -> None:
        multiline = "Line 1\n\nLine 2\tindented"
        history = ClipboardHistory()
        history.add(multiline)
        history.add("Subject line")
        history.add("Body text")

        chosen = history.select(2)
        self.assertEqual(chosen, multiline)
        self.assertEqual(history.items[0], multiline)
        self.assertIsNone(history.select(99))

    def test_format_preview_collapses_newlines_and_truncates_with_ellipsis(self) -> None:
        self.assertEqual(format_preview("hello\n  world\t!"), "hello world !")
        long_text = "A" * 80
        preview = format_preview(long_text, max_chars=20)
        self.assertEqual(len(preview), 20)
        self.assertTrue(preview.endswith("…"))

    def test_persists_atomically_with_0o600_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cliptray" / "history.json"
            writer = ClipboardHistory(storage_path=path)
            writer.add("first")
            writer.add("second\nline")

            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)

            reader = ClipboardHistory(storage_path=path)
            reader.load()
            self.assertEqual(reader.items, ["second\nline", "first"])

    def test_load_ignores_corrupt_json_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            path.write_text("{not valid json", encoding="utf-8")
            history = ClipboardHistory(storage_path=path)
            history.load()
            self.assertEqual(history.items, [])

    def test_clear_removes_items_from_memory_and_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            history = ClipboardHistory(storage_path=path)
            history.add("alpha")
            history.add("beta")
            history.clear()

            self.assertEqual(history.items, [])
            reloaded = ClipboardHistory(storage_path=path)
            reloaded.load()
            self.assertEqual(reloaded.items, [])


if __name__ == "__main__":
    unittest.main()
