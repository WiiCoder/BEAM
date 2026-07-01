from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from beam import terminal
from beam.discovery import discover_codex


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def codex_rows(session_id: str, cwd: str, prompt: str, tail_event: str) -> list[dict]:
    return [
        {
            "type": "session_meta",
            "payload": {
                "session_id": session_id,
                "id": session_id,
                "cwd": cwd,
                "source": "cli",
            },
        },
        {
            "timestamp": "2026-07-01T08:00:00Z",
            "type": "event_msg",
            "payload": {"type": "user_message", "message": prompt},
        },
        {
            "timestamp": "2026-07-01T08:01:00Z",
            "type": "event_msg",
            "payload": {"type": tail_event},
        },
    ]


class CodexDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        terminal._HOLDER_CACHE["at"] = 0.0
        terminal._HOLDER_CACHE["map"] = {}

    def tearDown(self) -> None:
        terminal._HOLDER_CACHE["at"] = 0.0
        terminal._HOLDER_CACHE["map"] = {}

    def test_same_pid_holding_old_and_new_rollouts_only_keeps_newest_live(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sessions"
            day = root / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(Path(tmp) / "beam")
            old = day / "rollout-old.jsonl"
            new = day / "rollout-new.jsonl"
            other = Path(tmp) / "not-a-codex-session.jsonl"
            write_jsonl(old, codex_rows("old", cwd, "release BEAM.app", "task_complete"))
            write_jsonl(new, codex_rows("new", cwd, "fix stale codex session", "task_started"))
            other.write_text("{}\n", encoding="utf-8")

            now = time.time()
            os.utime(old, (now - 20, now - 20))
            os.utime(new, (now - 10, now - 10))
            os.utime(other, (now, now))
            lsof = f"p123\nn{other}\nn{new}\nn{old}\n"

            with patch("beam.config.codex_sessions_dir", return_value=root):
                with patch("beam.terminal.subprocess.run", return_value=SimpleNamespace(stdout=lsof)):
                    tasks = {task["id"]: task for task in discover_codex()}

        self.assertEqual(tasks["session:codex:new"]["pid"], 123)
        self.assertEqual(tasks["session:codex:new"]["status"], "running")
        self.assertEqual(tasks["session:codex:new"]["title"], "fix stale codex session")
        self.assertEqual(tasks["session:codex:old"]["pid"], 0)
        self.assertEqual(tasks["session:codex:old"]["status"], "stale")
        self.assertEqual(tasks["session:codex:old"]["title"], "release BEAM.app")


if __name__ == "__main__":
    unittest.main()
