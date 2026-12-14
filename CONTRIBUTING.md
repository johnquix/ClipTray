# Contributing to ClipTray

## Repo Layout & Commands

```text
cliptray/
  cliptray                        # Root CLI and tray executable
  src/cliptray/                   # Core Python package (history, platform_info, backends, tray, cli)
  gnome-extension/cliptray-gnome@local/  # Companion GNOME Shell Wayland clipboard bridge
  docs/specs/                     # Behavioral feature specs
  tests/                          # Offline unit and CLI tests
```

- **Run offline test suite:** `python3 -m unittest discover -s tests -v` (Qt-only tests skip cleanly on headless hosts without `PyQt6`)
- **Check environment & backends:** `./cliptray doctor`
- **Preview installation actions:** `./cliptray install --dry-run`
- **Run tray app:** `./cliptray run`

## Coding Style

- Python 3.10+ with `PyQt6` for the tray UI and stdlib for history/CLI/XDG state.
- Prefer descriptive names over comments; use docstrings on modules, classes, and public functions.
- Keep nesting shallow with early returns and guard clauses.
- Keep `stdout` strictly for primary command output (`--json` or plain lists) and `stderr` for warnings, logs, and errors.

## UX & UI Guidelines

- Keep the tray interaction single-click simple: clicking the tray icon opens a single flat menu of up to 20 recent text items, followed only by a separator, `Clear History`, and `Quit`.
- Format menu labels as collapsed single-line previews (newlines/whitespace collapsed, truncated cleanly at 55 characters) while preserving exact original text in the clipboard payload.
- Never add heavy preferences dialogs, tabs, telemetry, or background popups.

## Privacy, Visibility & Workflow Defaults

- **Repository visibility:** `local-only` (no remote repository configured unless explicitly requested).
- **Workflow mode:** `local-branch` mode via `plan-workflow` using Conventional Commits.
- **Privacy & offline policy:** Fully offline; no network requests, no CDNs, no telemetry. Persistent clipboard history lives strictly under `$XDG_DATA_HOME/cliptray/history.json` with mode `0o600`.

## Versioning

- Semantic Versioning (`vMAJOR.MINOR.PATCH`).
