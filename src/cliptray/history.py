"""Rolling 20-item text clipboard history with XDG persistence."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Mapping

MAX_HISTORY_ITEMS = 20
MAX_PREVIEW_CHARS = 55


def get_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the XDG data directory for ClipTray."""
    source = env if env is not None else os.environ
    xdg_data = source.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return base / "cliptray"


def get_history_path(env: Mapping[str, str] | None = None) -> Path:
    """Return the persistent JSON path for clipboard history."""
    return get_data_dir(env) / "history.json"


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


class ClipboardHistory:
    """Bounded, deduplicated, newest-first list of copied text entries."""

    def __init__(
        self,
        max_items: int = MAX_HISTORY_ITEMS,
        storage_path: Path | None = None,
    ) -> None:
        if max_items < 1:
            raise ValueError("max_items must be at least 1")
        self.max_items = max_items
        self.storage_path = storage_path
        self._items: list[str] = []

    @property
    def items(self) -> list[str]:
        """Return a shallow copy of stored items ordered newest first."""
        return list(self._items)

    def add(self, text: str) -> bool:
        """Insert text at the front, deduplicating repeats and enforcing max_items."""
        if not isinstance(text, str) or not text.strip():
            return False
        if self._items and self._items[0] == text:
            return False

        self._items = [item for item in self._items if item != text]
        self._items.insert(0, text)
        if len(self._items) > self.max_items:
            self._items = self._items[: self.max_items]

        self.save()
        return True

    def select(self, index: int) -> str | None:
        """Promote the item at index to the front and return its exact text."""
        if index < 0 or index >= len(self._items):
            return None
        chosen = self._items.pop(index)
        self._items.insert(0, chosen)
        self.save()
        return chosen

    def clear(self) -> None:
        """Remove all stored history items from memory and disk."""
        self._items.clear()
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

        deduped: list[str] = []
        seen: set[str] = set()
        for entry in payload:
            if not isinstance(entry, str) or not entry.strip() or entry in seen:
                continue
            seen.add(entry)
            deduped.append(entry)
            if len(deduped) >= self.max_items:
                break
        self._items = deduped

    def save(self) -> None:
        """Atomically persist history to disk with owner-only (0o600) permissions."""
        if self.storage_path is None:
            return

        parent = self.storage_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

        fd, tmp_name = tempfile.mkstemp(prefix=".history-", suffix=".tmp", dir=str(parent))
        tmp_path = Path(tmp_name)
        try:
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._items, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp_path, self.storage_path)
            os.chmod(self.storage_path, 0o600)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
