"""Offline tests for the ClipTray CLI subcommands and flags."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
CLI_BIN = str(REPO_ROOT / "cliptray")


def run_cli(*args: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, CLI_BIN, *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


class TestCli(unittest.TestCase):
    def test_root_help_and_version_exit_zero(self) -> None:
        help_res = run_cli("--help")
        self.assertEqual(help_res.returncode, 0)
        self.assertIn("Examples:", help_res.stdout)

        run_help = run_cli("run", "--help")
        self.assertEqual(run_help.returncode, 0)
        self.assertIn("--no-auto-paste", run_help.stdout)

        ver_res = run_cli("--version")
        self.assertEqual(ver_res.returncode, 0)
        self.assertIn("cliptray ", ver_res.stdout)

    def test_list_json_and_limit_respects_flags_for_text_and_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            img_dir = data_dir / "cliptray" / "images"
            img_dir.mkdir(parents=True)
            (img_dir / "deadbeef.png").write_bytes(b"\x89PNG\r\n\x1a\n")

            history_file = data_dir / "cliptray" / "history.json"
            history_file.write_text(
                json.dumps(
                    [
                        {"kind": "image", "sha256": "deadbeef", "width": 32, "height": 16, "byte_size": 2048},
                        "one",
                        "two",
                    ]
                ),
                encoding="utf-8",
            )

            res = run_cli("list", "-n", "2", "--json", env_overrides={"XDG_DATA_HOME": str(data_dir)})
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload[0]["kind"], "image")
            self.assertEqual(payload[0]["width"], 32)
            self.assertEqual(payload[1]["text"], "one")

    def test_list_invalid_limit_exits_two(self) -> None:
        res = run_cli("list", "-n", "0")
        self.assertEqual(res.returncode, 2)
        self.assertIn("Error:", res.stderr)

    def test_clear_dry_run_preserves_history_and_clear_empties_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            history_file = data_dir / "cliptray" / "history.json"
            history_file.parent.mkdir(parents=True)
            history_file.write_text(json.dumps(["a", "b"]), encoding="utf-8")

            dry = run_cli("clear", "--dry-run", "--json", env_overrides={"XDG_DATA_HOME": str(data_dir)})
            self.assertEqual(dry.returncode, 0)
            self.assertTrue(json.loads(dry.stdout)["dry_run"])
            self.assertEqual(json.loads(history_file.read_text(encoding="utf-8")), ["a", "b"])

            real = run_cli("clear", "--json", env_overrides={"XDG_DATA_HOME": str(data_dir)})
            self.assertEqual(real.returncode, 0)
            self.assertEqual(json.loads(real.stdout)["cleared_count"], 2)
            self.assertEqual(json.loads(history_file.read_text(encoding="utf-8")), [])

    def test_doctor_json_reports_expected_fields_including_autopaste(self) -> None:
        res = run_cli(
            "doctor",
            "--json",
            env_overrides={"XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_TYPE": "wayland"},
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertEqual(payload["backend_mode"], "gnome-wayland")
        self.assertTrue(payload["auto_paste"]["supported"])
        self.assertIn("tools", payload)
        self.assertIn("gnome", payload)

    def test_install_and_uninstall_round_trip_in_temp_xdg_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            config = Path(tmp) / "config"
            data = Path(tmp) / "data"
            env = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(config),
                "XDG_DATA_HOME": str(data),
                "PATH": "/nonexistent",
            }

            dry = run_cli("install", "--dry-run", "--json", env_overrides=env)
            self.assertEqual(dry.returncode, 0)
            self.assertFalse((config / "autostart" / "cliptray.desktop").exists())

            inst = run_cli("install", "--json", env_overrides=env)
            self.assertEqual(inst.returncode, 0, inst.stderr)
            self.assertTrue((home / ".local" / "bin" / "cliptray").is_symlink())
            self.assertTrue((config / "autostart" / "cliptray.desktop").exists())
            self.assertTrue((data / "gnome-shell" / "extensions" / "cliptray-gnome@local" / "extension.js").exists())

            uninst = run_cli("uninstall", "--json", env_overrides=env)
            self.assertEqual(uninst.returncode, 0, uninst.stderr)
            self.assertFalse((home / ".local" / "bin" / "cliptray").exists())
            self.assertFalse((config / "autostart" / "cliptray.desktop").exists())
            self.assertFalse((data / "gnome-shell" / "extensions" / "cliptray-gnome@local").exists())

    def test_cli_works_without_pyqt6_and_run_exits_two(self) -> None:
        from cliptray import cli

        with mock.patch.dict(sys.modules, {"PyQt6": None, "PyQt6.QtWidgets": None, "cliptray.tray": None}):
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["doctor", "--json"])
            self.assertEqual(code, 0)
            self.assertIn("backend_mode", json.loads(out.getvalue()))

            err = io.StringIO()
            with redirect_stderr(err):
                run_code = cli.main(["run"])
            self.assertEqual(run_code, 2)
            self.assertIn("PyQt6", err.getvalue())


if __name__ == "__main__":
    unittest.main()
