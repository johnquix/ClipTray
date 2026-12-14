"""Rolling 20-item text and small-image clipboard history with XDG persistence."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping

MAX_HISTORY_ITEMS = 20
MAX_PREVIEW_CHARS = 55
MAX_IMAGE_BYTES = 2 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class HistoryEntry:
    """Single clipboard history entry (text or PNG image)."""

    kind: Literal["text", "image"]
    text: str = ""
    sha256: str = ""
    width: int = 0
    height: int = 0
    byte_size: int = 0

    @property
    def identity(self) -> tuple[str, str]:
        """Return a unique deduplication key for this entry."""
        return ("text", self.text) if self.kind == "text" else ("image", self.sha256)

    def to_dict(self) -> dict[str, object]:
        """Serialize entry metadata to a JSON-compatible dict."""
        if self.kind == "text":
            return {"kind": "text", "text": self.text}
        return {
            "kind": "image",
            "sha256": self.sha256,
            "width": self.width,
            "height": self.height,
            "byte_size": self.byte_size,
        }


def get_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the XDG data directory for ClipTray."""
    source = env if env is not None else os.environ
    xdg_data = source.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "cliptray"


def get_history_path(env: Mapping[str, str] | None = None) -> Path:
    """Return the persistent JSON path for clipboard history."""
    return get_data_dir(env) / "history.json"


def parse_png_dimensions(data: bytes) -> tuple[int, int]:
    """Read (width, height) from a PNG IHDR chunk, or (0, 0) if invalid."""
    if len(data) < 24 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        return (0, 0)
    width, height = struct.unpack(">II", data[16:24])
    return (int(width), int(height))


def format_byte_size(byte_size: int) -> str:
    """Format a byte count concisely for tray menu labels."""
    if byte_size < 1024:
        return f"{byte_size} B"
    if byte_size < 1024 * 1024:
        return f"{round(byte_size / 1024)} KB"
    return f"{byte_size / (1024 * 1024):.1f} MB"


def format_preview(text: str, max_chars: int = MAX_PREVIEW_CHARS) -> str:
    """Collapse whitespace to a single line and truncate for tray menu display."""
    collapsed = " ".join(text.split())
    if max_chars <= 0:
        return ""
    if len(collapsed) <= max_chars:
        return collapsed
    if max_chars == 1:
        return "…"
    return collapsed[: max_chars - 1].rstrip() + "…"


def format_entry_label(entry: HistoryEntry, max_chars: int = MAX_PREVIEW_CHARS) -> str:
    """Return a clean single-line menu label for either a text or image entry."""
    if entry.kind == "text":
        return format_preview(entry.text, max_chars=max_chars)
    size_str = format_byte_size(entry.byte_size)
    if entry.width > 0 and entry.height > 0:
        return f"[Image {entry.width}×{entry.height} • {size_str}]"
    return f"[Image • {size_str}]"


def _write_atomic_bytes(target: Path, payload: bytes) -> None:
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}-", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class ClipboardHistory:
    """Bounded, deduplicated, newest-first list of copied text and small images."""

    def __init__(
        self,
        max_items: int = MAX_HISTORY_ITEMS,
        storage_path: Path | None = None,
        max_image_bytes: int = MAX_IMAGE_BYTES,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        if max_image_bytes < 1:
            raise ValueError("max_image_bytes must be at least 1")
        self.max_items = max_items
        self.storage_path = storage_path
        self.max_image_bytes = max_image_bytes
        self._entries: list[HistoryEntry] = []
        self._memory_images: dict[str, bytes] = {}

    @property
    def entries(self) -> list[HistoryEntry]:
        """Return a shallow copy of stored HistoryEntry objects ordered newest first."""
        return list(self._entries)

    @property
    def items(self) -> list[str]:
        """Return single-line display previews for stored entries ordered newest first."""
        return [
            entry.text if entry.kind == "text" else format_entry_label(entry)
            for entry in self._entries
        ]

    @property
    def images_dir(self) -> Path | None:
        """Directory storing PNG image payloads alongside history.json."""
        if self.storage_path is None:
            return None
        return self.storage_path.parent / "images"

    def add(self, text: str) -> bool:
        """Insert a text entry at the front, deduplicating repeats."""
        return self.add_text(text)

    def add_text(self, text: str) -> bool:
        """Insert text at the front, deduplicating repeats and enforcing max_items."""
        if not isinstance(text, str) or not text.strip():
            return False
        return self._insert_entry(HistoryEntry(kind="text", text=text))

    def add_image(self, png_bytes: bytes, width: int = 0, height: int = 0) -> bool:
        """Insert a PNG image entry if within max_image_bytes, deduplicating by SHA-256."""
        if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
            return False
        raw = bytes(png_bytes)
        if len(raw) > self.max_image_bytes:
            return False

        if width <= 0 or height <= 0:
            parsed_w, parsed_h = parse_png_dimensions(raw)
            width = width or parsed_w
            height = height or parsed_h

        digest = hashlib.sha256(raw).hexdigest()
        entry = HistoryEntry(
            kind="image",
            sha256=digest,
            width=width,
            height=height,
            byte_size=len(raw),
        )
        if self._entries and self._entries[0].identity == entry.identity:
            return False

        if self.images_dir is not None:
            img_path = self.images_dir / f"{digest}.png"
            if not img_path.exists():
                _write_atomic_bytes(img_path, raw)
        else:
            self._memory_images[digest] = raw

        return self._insert_entry(entry)

    def get_image_bytes(self, entry: HistoryEntry) -> bytes | None:
        """Return the PNG bytes for an image entry, or None if unavailable."""
        if entry.kind != "image" or not entry.sha256:
            return None
        if entry.sha256 in self._memory_images:
            return self._memory_images[entry.sha256]
        if self.images_dir is None:
            return None
        img_path = self.images_dir / f"{entry.sha256}.png"
        if not img_path.exists():
            return None
        try:
            return img_path.read_bytes()
        except OSError:
            return None

    def select(self, index: int) -> HistoryEntry | None:
        """Promote the entry at index to the front and return it."""
        if index < 0 or index >= len(self._entries):
            return None
        chosen = self._entries.pop(index)
        self._entries.insert(0, chosen)
        self.save()
        return chosen

    def clear(self) -> None:
        """Remove all stored history items and cached image files from memory and disk."""
        self._entries.clear()
        self._memory_images.clear()
        self.save()

    def load(self) -> None:
        """Load saved history from disk, ignoring missing or malformed files."""
        if self.storage_path is None or not self.storage_path.exists():
            return

        try:
            raw = self.storage_path.read_text(encoding="utf-8")
            payload = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Warning: could not read {self.storage_path}: {exc}", file=sys.stderr)
            return

        if not isinstance(payload, list):
            print(f"Warning: ignoring invalid history format in {self.storage_path}", file=sys.stderr)
            return

        loaded: list[HistoryEntry] = []
        seen: set[tuple[str, str]] = set()
        for raw_item in payload:
            entry = self._parse_loaded_item(raw_item)
            if entry is None or entry.identity in seen:
                continue
            seen.add(entry.identity)
            loaded.append(entry)
            if len(loaded) >= self.max_items:
                break
        self._entries = loaded

    def save(self) -> None:
        """Atomically persist history metadata to disk (0o600) and prune orphan PNGs."""
        if self.storage_path is None:
            return

        serialized = json.dumps([e.to_dict() for e in self._entries], ensure_ascii=False, indent=2) + "\n"
        _write_atomic_bytes(self.storage_path, serialized.encode("utf-8"))
        self._prune_orphan_images()

    def _insert_entry(self, entry: HistoryEntry) -> bool:
        if self._entries and self._entries[0].identity == entry.identity:
            return False

        self._entries = [item for item in self._entries if item.identity != entry.identity]
        self._entries.insert(0, entry)
        if len(self._entries) > self.max_items:
            evicted = self._entries[self.max_items :]
            self._entries = self._entries[: self.max_items]
            if self.images_dir is None:
                active = {e.sha256 for e in self._entries if e.kind == "image"}
                for old in evicted:
                    if old.kind == "image" and old.sha256 not in active:
                        self._memory_images.pop(old.sha256, None)

        self.save()
        return True

    def _parse_loaded_item(self, raw_item: object) -> HistoryEntry | None:
        if isinstance(raw_item, str):
            return HistoryEntry(kind="text", text=raw_item) if raw_item.strip() else None
        if not isinstance(raw_item, dict):
            return None

        kind = raw_item.get("kind")
        if kind == "text":
            text = raw_item.get("text")
            if isinstance(text, str) and text.strip():
                return HistoryEntry(kind="text", text=text)
            return None

        if kind == "image":
            sha = raw_item.get("sha256")
            if not isinstance(sha, str) or not sha:
                return None
            if self.images_dir is not None and not (self.images_dir / f"{sha}.png").exists():
                return None
            return HistoryEntry(
                kind="image",
                sha256=sha,
                width=int(raw_item.get("width") or 0),
                height=int(raw_item.get("height") or 0),
                byte_size=int(raw_item.get("byte_size") or 0),
            )
        return None

    def _prune_orphan_images(self) -> None:
        if self.images_dir is None or not self.images_dir.exists():
            return
        active = {e.sha256 for e in self._entries if e.kind == "image"}
        for png_file in self.images_dir.glob("*.png"):
            if png_file.stem not in active:
                try:
                    png_file.unlink()
                except OSError:
                    pass
