"""Command-line interface and desktop integration helpers for ClipTray."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from cliptray import __version__
from cliptray.history import MAX_HISTORY_ITEMS, ClipboardHistory, format_entry_label, get_history_path
from cliptray.platform_info import (
    DBUS_INTERFACE,
    DBUS_PATH,
    DBUS_SERVICE,
    detect_autopaste_support,
    detect_backend_mode,
)

GNOME_EXT_UUID = "cliptray-gnome@local"
APPINDICATOR_EXT_UUID = "appindicatorsupport@rgcjonas.gmail.com"


def get_repo_root() -> Path:
    """Return the repository root containing bundled assets."""
    return Path(__file__).resolve().parents[2]


def get_user_paths(env: Mapping[str, str] | None = None) -> dict[str, Path]:
    """Resolve XDG and local user installation paths."""
    source = env if env is not None else os.environ
    xdg_config = source.get("XDG_CONFIG_HOME", "").strip()
    xdg_data = source.get("XDG_DATA_HOME", "").strip()

    config_home = Path(xdg_config) if xdg_config else Path.home() / ".config"
    data_home = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"

    return {
        "bin_link": Path.home() / ".local" / "bin" / "cliptray",
        "autostart_file": config_home / "autostart" / "cliptray.desktop",
        "gnome_ext_dir": data_home / "gnome-shell" / "extensions" / GNOME_EXT_UUID,
        "history_file": get_history_path(source),
    }


def _gnome_extension_installed(uuid: str, env: Mapping[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    xdg_data = source.get("XDG_DATA_HOME", "").strip()
    user_data = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    candidates = [
        user_data / "gnome-shell" / "extensions" / uuid,
        Path("/usr/share/gnome-shell/extensions") / uuid,
    ]
    return any(path.exists() for path in candidates)


def _enabled_gnome_extensions() -> set[str] | None:
    if not shutil.which("gnome-extensions"):
        return None
    try:
        res = subprocess.run(
            ["gnome-extensions", "list", "--enabled"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0:
        return None
    return {line.strip() for line in res.stdout.splitlines() if line.strip()}


def collect_diagnostics(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Collect read-only environment and dependency status for doctor output."""
    source = env if env is not None else os.environ
    paths = get_user_paths(source)
    enabled_exts = _enabled_gnome_extensions()
    mode = detect_backend_mode(source)
    autopaste_ok, autopaste_method = detect_autopaste_support(mode)

    return {
        "version": __version__,
        "desktop": source.get("XDG_CURRENT_DESKTOP", "") or "unknown",
        "session_type": source.get("XDG_SESSION_TYPE", "") or "unknown",
        "backend_mode": mode,
        "auto_paste": {
            "supported": autopaste_ok,
            "method": autopaste_method,
        },
        "tools": {
            "wl_paste": shutil.which("wl-paste") is not None,
            "wl_copy": shutil.which("wl-copy") is not None,
            "ydotool": shutil.which("ydotool") is not None,
            "wtype": shutil.which("wtype") is not None,
            "xdotool": shutil.which("xdotool") is not None,
            "gnome_extensions": shutil.which("gnome-extensions") is not None,
        },
        "gnome": {
            "appindicator_installed": _gnome_extension_installed(APPINDICATOR_EXT_UUID, source),
            "appindicator_enabled": (
                APPINDICATOR_EXT_UUID in enabled_exts if enabled_exts is not None else None
            ),
            "cliptray_bridge_installed": _gnome_extension_installed(GNOME_EXT_UUID, source),
            "cliptray_bridge_enabled": (
                GNOME_EXT_UUID in enabled_exts if enabled_exts is not None else None
            ),
            "dbus_target": f"{DBUS_SERVICE} {DBUS_PATH} ({DBUS_INTERFACE})",
        },
        "paths": {
            "bin_link": str(paths["bin_link"]),
            "bin_installed": paths["bin_link"].exists(),
            "autostart_file": str(paths["autostart_file"]),
            "autostart_installed": paths["autostart_file"].exists(),
            "history_file": str(paths["history_file"]),
            "history_exists": paths["history_file"].exists(),
        },
    }


def _desktop_entry_text(exec_path: Path) -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=ClipTray\n"
        "Comment=Minimal 20-item clipboard history tray\n"
        f"Exec={exec_path} run\n"
        "Icon=edit-paste\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def run_install(dry_run: bool = False, as_json: bool = False) -> int:
    """Install user binary symlink, XDG autostart entry, and GNOME bridge extension."""
    repo_root = get_repo_root()
    source_bin = repo_root / "cliptray"
    source_ext = repo_root / "gnome-extension" / GNOME_EXT_UUID
    paths = get_user_paths()

    actions: list[str] = []
    warnings: list[str] = []

    actions.append(f"link {paths['bin_link']} -> {source_bin}")
    actions.append(f"write {paths['autostart_file']}")
    if source_ext.exists():
        actions.append(f"copy {source_ext} -> {paths['gnome_ext_dir']}")

    if not dry_run:
        paths["bin_link"].parent.mkdir(parents=True, exist_ok=True)
        if paths["bin_link"].exists() or paths["bin_link"].is_symlink():
            paths["bin_link"].unlink()
        paths["bin_link"].symlink_to(source_bin)

        paths["autostart_file"].parent.mkdir(parents=True, exist_ok=True)
        paths["autostart_file"].write_text(_desktop_entry_text(paths["bin_link"]), encoding="utf-8")

        if source_ext.exists():
            paths["gnome_ext_dir"].parent.mkdir(parents=True, exist_ok=True)
            if paths["gnome_ext_dir"].exists():
                shutil.rmtree(paths["gnome_ext_dir"])
            shutil.copytree(source_ext, paths["gnome_ext_dir"])

        if shutil.which("gnome-extensions"):
            for uuid in (APPINDICATOR_EXT_UUID, GNOME_EXT_UUID):
                if _gnome_extension_installed(uuid):
                    res = subprocess.run(
                        ["gnome-extensions", "enable", uuid],
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                        check=False,
                    )
                    if res.returncode == 0:
                        actions.append(f"enable gnome extension {uuid}")
                    else:
                        warnings.append(
                            f"Could not enable {uuid} automatically (may require active GNOME session or re-login)."
                        )

    payload = {"dry_run": dry_run, "actions": actions, "warnings": warnings}
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        prefix = "[dry-run] " if dry_run else ""
        for action in actions:
            print(f"{prefix}{action}")
        for warn in warnings:
            print(f"Warning: {warn}", file=sys.stderr)
        if not dry_run and source_ext.exists() and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
            print("Note: Log out and back in so GNOME Shell reloads the updated extension.", file=sys.stderr)
    return 0


def run_uninstall(dry_run: bool = False, as_json: bool = False) -> int:
    """Remove ClipTray symlink, autostart entry, and local GNOME extension."""
    paths = get_user_paths()
    removed: list[str] = []

    for key in ("bin_link", "autostart_file", "gnome_ext_dir"):
        target = paths[key]
        if target.exists() or target.is_symlink():
            removed.append(str(target))
            if not dry_run:
                if target.is_dir() and not target.is_symlink():
                    shutil.rmtree(target)
                else:
                    target.unlink()

    if not dry_run and shutil.which("gnome-extensions"):
        subprocess.run(
            ["gnome-extensions", "disable", GNOME_EXT_UUID],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )

    payload = {
        "dry_run": dry_run,
        "removed": removed,
        "history_preserved": str(paths["history_file"]),
    }
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        prefix = "[dry-run] " if dry_run else ""
        if removed:
            for item in removed:
                print(f"{prefix}remove {item}")
        else:
            print("Nothing to remove.")
        print(f"History file left intact at {paths['history_file']} (run 'cliptray clear' to wipe).", file=sys.stderr)
    return 0


def run_list(limit: int, as_json: bool, storage_path: Path | None = None) -> int:
    """Print stored clipboard history items."""
    if limit < 1:
        print("Error: --limit must be at least 1", file=sys.stderr)
        return 2
    history = ClipboardHistory(storage_path=storage_path or get_history_path())
    history.load()
    entries = history.entries[:limit]

    if as_json:
        rows = []
        for i, entry in enumerate(entries, start=1):
            row: dict[str, Any] = {
                "index": i,
                "kind": entry.kind,
                "preview": format_entry_label(entry),
            }
            if entry.kind == "text":
                row["text"] = entry.text
            else:
                row["sha256"] = entry.sha256
                row["width"] = entry.width
                row["height"] = entry.height
                row["byte_size"] = entry.byte_size
            rows.append(row)
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    if not entries:
        print("Clipboard history is empty.")
        return 0

    for i, entry in enumerate(entries, start=1):
        print(f"{i:>2}. {format_entry_label(entry)}")
    return 0


def run_clear(dry_run: bool, as_json: bool, storage_path: Path | None = None) -> int:
    """Clear stored clipboard history."""
    path = storage_path or get_history_path()
    history = ClipboardHistory(storage_path=path)
    history.load()
    count = len(history.entries)

    if not dry_run:
        history.clear()

    if as_json:
        print(json.dumps({"dry_run": dry_run, "cleared_count": count, "path": str(path)}, indent=2))
    else:
        prefix = "[dry-run] " if dry_run else ""
        print(f"{prefix}Cleared {count} item(s) from {path}")
    return 0


def run_doctor(as_json: bool) -> int:
    """Print desktop session and dependency diagnostics."""
    info = collect_diagnostics()
    if as_json:
        print(json.dumps(info, indent=2))
        return 0

    print(f"ClipTray {info['version']}")
    print(f"Desktop: {info['desktop']} ({info['session_type']})")
    print(f"Backend: {info['backend_mode']}")
    print(f"Auto-paste: supported={info['auto_paste']['supported']} ({info['auto_paste']['method']})")
    print(f"wl-paste/wl-copy: {'ok' if info['tools']['wl_paste'] and info['tools']['wl_copy'] else 'missing'}")
    print(
        f"GNOME AppIndicator: installed={info['gnome']['appindicator_installed']} "
        f"enabled={info['gnome']['appindicator_enabled']}"
    )
    print(
        f"GNOME ClipTray bridge: installed={info['gnome']['cliptray_bridge_installed']} "
        f"enabled={info['gnome']['cliptray_bridge_enabled']}"
    )
    print(f"Autostart entry: {info['paths']['autostart_file']} (exists={info['paths']['autostart_installed']})")
    print(f"History file: {info['paths']['history_file']} (exists={info['paths']['history_exists']})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the root CLI argument parser and subcommands."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--debug", action="store_true", help="Print full tracebacks to stderr on errors")

    parser = argparse.ArgumentParser(
        prog="cliptray",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Minimal 20-item clipboard history tray for GNOME and KDE.",
        epilog=(
            "Examples:\n"
            "  cliptray doctor\n"
            "  cliptray install --dry-run\n"
            "  cliptray run\n"
            "  cliptray run --no-auto-paste\n"
            "  cliptray list -n 10 --json\n"
            "  cliptray clear --dry-run\n\n"
            "Environment:\n"
            "  XDG_DATA_HOME       Override data directory (default ~/.local/share)\n"
            "  XDG_CONFIG_HOME     Override config directory (default ~/.config)\n"
            "  XDG_CURRENT_DESKTOP Desktop environment used for backend selection\n"
            "  XDG_SESSION_TYPE    Session type (wayland or x11)"
        ),
    )
    parser.add_argument("-V", "--version", action="version", version=f"cliptray {__version__}")

    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser(
        "run",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        help="Start the ClipTray system tray icon",
        epilog="Examples:\n  cliptray run\n  cliptray run --no-auto-paste\n  cliptray run --no-persist",
    )
    p_run.add_argument("--no-persist", action="store_true", help="Keep history only in memory for this session")
    p_run.add_argument(
        "--no-auto-paste",
        action="store_true",
        help="Copy selected item to clipboard without simulating Ctrl+V",
    )

    p_list = sub.add_parser(
        "list",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        help="Print saved clipboard history items",
        epilog="Examples:\n  cliptray list\n  cliptray list -n 5 --json",
    )
    p_list.add_argument("-n", "--limit", type=int, default=MAX_HISTORY_ITEMS, help="Maximum items to show (default 20)")
    p_list.add_argument("--json", action="store_true", help="Emit JSON output")

    p_clear = sub.add_parser(
        "clear",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        help="Clear saved clipboard history",
        epilog="Examples:\n  cliptray clear --dry-run\n  cliptray clear",
    )
    p_clear.add_argument("--dry-run", action="store_true", help="Show what would be cleared without modifying disk")
    p_clear.add_argument("--json", action="store_true", help="Emit JSON output")

    p_install = sub.add_parser(
        "install",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        help="Install user symlink, autostart entry, and GNOME Wayland bridge",
        epilog="Examples:\n  cliptray install --dry-run\n  cliptray install",
    )
    p_install.add_argument("--dry-run", action="store_true", help="Preview installation steps without writing files")
    p_install.add_argument("--json", action="store_true", help="Emit JSON output")

    p_uninstall = sub.add_parser(
        "uninstall",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        help="Remove installed user symlink, autostart entry, and GNOME extension",
        epilog="Examples:\n  cliptray uninstall --dry-run\n  cliptray uninstall",
    )
    p_uninstall.add_argument("--dry-run", action="store_true", help="Preview removal steps without deleting files")
    p_uninstall.add_argument("--json", action="store_true", help="Emit JSON output")

    p_doctor = sub.add_parser(
        "doctor",
        parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        help="Check desktop session, backend mode, and extension readiness",
        epilog="Examples:\n  cliptray doctor\n  cliptray doctor --json",
    )
    p_doctor.add_argument("--json", action="store_true", help="Emit JSON output")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    try:
        if args.command == "run":
            try:
                from cliptray.tray import run_tray
            except ImportError as exc:
                print(
                    f"Error: GUI dependencies missing ({exc}). Install PyQt6 to run the ClipTray tray icon.",
                    file=sys.stderr,
                )
                return 2

            return run_tray(
                persist=not args.no_persist,
                auto_paste=not args.no_auto_paste,
            )
        if args.command == "list":
            return run_list(limit=args.limit, as_json=args.json)
        if args.command == "clear":
            return run_clear(dry_run=args.dry_run, as_json=args.json)
        if args.command == "install":
            return run_install(dry_run=args.dry_run, as_json=args.json)
        if args.command == "uninstall":
            return run_uninstall(dry_run=args.dry_run, as_json=args.json)
        if args.command == "doctor":
            return run_doctor(as_json=args.json)
    except Exception as exc:
        if getattr(args, "debug", False):
            raise
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 2
