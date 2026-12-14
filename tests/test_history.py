"""Offline behavioral tests for ClipboardHistory text and small-image storage."""

from __future__ import annotations

import json
import os
import stat
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cliptray.history import (
    MAX_HISTORY_ITEMS,
    PNG_SIGNATURE,
    ClipboardHistory,
    format_entry_label,
    format_preview,
)


def make_minimal_png(width: int = 2, height: int = 2, fill_byte: int = 0) -> bytes:
    """Build a valid minimal RGBA PNG byte sequence without GUI dependencies."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_rows = b"".join(b"\x00" + bytes([fill_byte, 128, 255, 255]) * width for _ in range(height))
    idat = zlib.compress(raw_rows)
    return PNG_SIGNATURE + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


class TestHistoryBehavior(unittest.TestCase):
    def test_enforces_20_item_cap_keeping_newest_first(self) -> None:
        history = ClipboardHistory()
        for i in range(1, 26):
            self.assertTrue(history.add(f"item-{i}"))

        self.assertEqual(len(history.entries), MAX_HISTORY_ITEMS)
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
        self.assertEqual(history.entries, [])

    def test_select_promotes_chosen_item_and_preserves_multiline_exact_text(self) -> None:
        multiline = "Line 1\n\nLine 2\tindented"
        history = ClipboardHistory()
        history.add(multiline)
        history.add("Subject line")
        history.add("Body text")

        chosen = history.select(2)
        assert chosen is not None
        self.assertEqual(chosen.kind, "text")
        self.assertEqual(chosen.text, multiline)
        self.assertEqual(history.entries[0].text, multiline)
        self.assertIsNone(history.select(99))

    def test_format_preview_collapses_newlines_and_truncates_with_ellipsis(self) -> None:
        self.assertEqual(format_preview("hello\n  world\t!"), "hello world !")
        long_text = "A" * 80
        preview = format_preview(long_text, max_chars=20)
        self.assertEqual(len(preview), 20)
        self.assertTrue(preview.endswith("…"))

    def test_stores_small_png_image_and_deduplicates_by_hash(self) -> None:
        png_a = make_minimal_png(12, 8, fill_byte=10)
        png_b = make_minimal_png(4, 4, fill_byte=90)
        history = ClipboardHistory()

        self.assertTrue(history.add_image(png_a))
        self.assertFalse(history.add_image(png_a))
        self.assertTrue(history.add_text("hello"))
        self.assertTrue(history.add_image(png_a))

        self.assertEqual(len(history.entries), 2)
        top = history.entries[0]
        self.assertEqual(top.kind, "image")
        self.assertEqual((top.width, top.height), (12, 8))
        self.assertEqual(history.get_image_bytes(top), png_a)
        self.assertIn("12×8", format_entry_label(top))

        self.assertTrue(history.add_image(png_b))
        self.assertEqual(len(history.entries), 3)

    def test_ignores_images_exceeding_max_image_bytes(self) -> None:
        png = make_minimal_png(4, 4)
        history = ClipboardHistory(max_image_bytes=10)
        self.assertFalse(history.add_image(png))
        self.assertEqual(history.entries, [])

    def test_persists_text_and_images_atomically_with_0o600_and_prunes_orphans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cliptray" / "history.json"
            png = make_minimal_png(6, 5)
            writer = ClipboardHistory(max_items=2, storage_path=path)
            writer.add_image(png)
            writer.add_text("first")

            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            img_files = list((path.parent / "images").glob("*.png"))
            self.assertEqual(len(img_files), 1)
            self.assertEqual(stat.S_IMODE(os.stat(img_files[0]).st_mode), 0o600)

            reader = ClipboardHistory(max_items=2, storage_path=path)
            reader.load()
            self.assertEqual(len(reader.entries), 2)
            self.assertEqual(reader.get_image_bytes(reader.entries[1]), png)

            writer.add_text("second")
            writer.add_text("third")
            self.assertEqual(list((path.parent / "images").glob("*.png")), [])

    def test_load_supports_legacy_plain_string_history_and_ignores_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            path.write_text(json.dumps(["legacy-one", "legacy-two"]), encoding="utf-8")
            history = ClipboardHistory(storage_path=path)
            history.load()
            self.assertEqual(history.items, ["legacy-one", "legacy-two"])

            path.write_text("{not valid json", encoding="utf-8")
            corrupt = ClipboardHistory(storage_path=path)
            corrupt.load()
            self.assertEqual(corrupt.entries, [])

    def test_clear_removes_items_and_image_files_from_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            history = ClipboardHistory(storage_path=path)
            history.add_image(make_minimal_png(3, 3))
            history.add_text("alpha")
            history.clear()

            self.assertEqual(history.entries, [])
            self.assertEqual(list((path.parent / "images").glob("*.png")), [])
            reloaded = ClipboardHistory(storage_path=path)
            reloaded.load()
            self.assertEqual(reloaded.entries, [])


if __name__ == "__main__":
    unittest.main()
