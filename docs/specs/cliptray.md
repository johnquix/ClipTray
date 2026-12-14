Status: active

# ClipTray

## Overview

ClipTray keeps a rolling history of the last 20 unique clipboard items (text and small images) and surfaces them in a single-click system tray menu across both GNOME and KDE Plasma (Wayland and X11). Selecting an item restores it to the active clipboard and automatically triggers `Ctrl+V` into the active field on screen.

## Key behaviors

- **20-item rolling history:** Holds at most 20 unique entries (text or small PNG images up to 2 MB), newest first. Empty/whitespace-only text and oversized images (> 2 MB) are ignored; copying or selecting an existing item moves it to the top without creating duplicates.
- **Readable previews & image thumbnails:** Text entries collapse line breaks and repeated whitespace into single spaces truncated at 55 characters. Image entries display a scaled thumbnail icon beside dimensions and size (e.g. `[Image 320×180 • 24 KB]`).
- **Auto-paste on click:** Clicking any item restores it to the active clipboard, closes the menu, waits briefly (~120 ms) for window focus to return, and triggers `Ctrl+V` when paste injection is available (`--no-auto-paste` disables keystroke injection). If keystroke injection is unavailable, the item remains in the clipboard ready to paste manually.
- **Restoring without loop duplication:** Writing a restored text or image item to the clipboard suppresses re-capturing that echo as a new external copy while promoting the selected item to index 0.
- **Private local persistence:** Saves history metadata atomically to `$XDG_DATA_HOME/cliptray/history.json` (`0o600`) and image PNGs to `$XDG_DATA_HOME/cliptray/images/<sha256>.png` (`0o600`), pruning orphaned PNGs when items roll off or on `clear()`.
- **Cross-desktop backends:**
  - **GNOME Wayland:** Communicates over Session D-Bus (`org.cliptray.GnomeClipboard`) with `cliptray-gnome@local` (`Meta.Selection` for text/images and `Clutter.VirtualInputDevice` for `Ctrl+V`).
  - **KDE Plasma / wlroots Wayland:** Captures/restores text and images via `wl-paste --watch` and `wl-copy`, and simulates `Ctrl+V` via `ydotool` or `wtype` when available.
  - **X11 (GNOME / KDE):** Uses `QClipboard` for text/images and `xdotool` or `libXtst` for `Ctrl+V`.

## External contracts

- CLI entry point: `cliptray <subcommand>` (`run [--no-persist] [--no-auto-paste]`, `list`, `clear`, `install`, `uninstall`, `doctor`, `-V/--version`, `--help`).
- Standard flags: `-n/--limit`, `--json`, `--dry-run` (on `clear`, `install`, `uninstall`), `--debug`.
- Exit codes: `0` success, `1` runtime error, `2` usage/validation/missing dependency error.

## See also

- `./tests/test_history.py` — 20-item cap, text/image deduplication, 2 MB image cap, PNG persistence (`0o600`), orphan cleanup, backwards-compatible JSON loading.
- `./tests/test_backends.py` — desktop/session backend detection, restore-loop suppression (text & image), auto-paste dispatch, and menu label escaping.
- `./tests/test_cli.py` — CLI `--help`, `--version`, `--json`, `--dry-run`, `list`, `clear`, `doctor`, and exit codes.
