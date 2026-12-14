Status: active

# ClipTray

## Overview

ClipTray keeps a rolling history of the last 20 unique text items copied or cut to the system clipboard and surfaces them in a single-click system tray menu across both GNOME and KDE Plasma (Wayland and X11). Selecting an item restores its exact original text to the active clipboard so the user can immediately paste it.

## Key behaviors

- **20-item rolling history:** Holds at most 20 unique text entries, newest first. Empty or whitespace-only copies are ignored; copying or restoring an existing entry moves it to the top without creating duplicates.
- **Single-line menu previews:** Collapses line breaks and repeated whitespace into single spaces and truncates previews cleanly at 55 characters while preserving exact original text on restore.
- **Restoring without loop duplication:** Writing a restored item to the clipboard suppresses re-capturing that same event as a new external copy, while promoting the selected item to index 0.
- **Private local persistence:** Saves history atomically to `$XDG_DATA_HOME/cliptray/history.json` (fallback `~/.local/share/cliptray/history.json`) with file permissions `0o600`. `Clear History` (or `cliptray clear`) empties both memory and disk.
- **Cross-desktop backends:**
  - **GNOME Wayland:** Communicates over Session D-Bus (`org.cliptray.GnomeClipboard`) with a companion GNOME Shell extension (`cliptray-gnome@local`) using `Meta.Selection`.
  - **KDE Plasma / wlroots Wayland:** Watches clipboard changes via `wl-paste --watch` and restores via `wl-copy` (falling back cleanly when absent).
  - **X11 (GNOME / KDE):** Uses `QClipboard.dataChanged` with a lightweight poll fallback.

## External contracts

- CLI entry point: `cliptray <subcommand>` (`run`, `list`, `clear`, `install`, `uninstall`, `doctor`, `-V/--version`, `--help`).
- Standard flags: `-n/--limit`, `--json`, `--dry-run` (on `clear`, `install`, `uninstall`), `--debug`.
- Exit codes: `0` success, `1` runtime error, `2` usage/validation/missing dependency error.

## See also

- `./tests/test_history.py` — 20-item cap, deduplication, whitespace handling, single-line previews, atomic `0o600` persistence.
- `./tests/test_backends.py` — desktop/session backend detection and restore-loop suppression.
- `./tests/test_cli.py` — CLI `--help`, `--version`, `--json`, `--dry-run`, `list`, `clear`, `doctor`, and exit codes.
