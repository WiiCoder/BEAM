from __future__ import annotations

import json
import os
import sqlite3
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


def write_codex_state(home: Path, rows: list[dict]) -> Path:
    db_path = home / "state_5.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            create table threads (
                id text primary key,
                rollout_path text not null,
                cwd text not null,
                title text not null,
                first_user_message text not null,
                source text not null,
                preview text not null default '',
                archived integer not null default 0,
                updated_at integer not null,
                updated_at_ms integer,
                recency_at_ms integer
            )
            """
        )
        for row in rows:
            updated_ms = int(row["updated_ms"])
            conn.execute(
                """
                insert into threads (
                    id, rollout_path, cwd, title, first_user_message, source,
                    preview, archived, updated_at, updated_at_ms, recency_at_ms
                )
                values (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["rollout_path"],
                    row["cwd"],
                    row.get("title", ""),
                    row.get("first_user_message", ""),
                    row.get("source", "cli"),
                    row.get("preview", ""),
                    updated_ms // 1000,
                    updated_ms,
                    updated_ms,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


class CodexDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        terminal._HOLDER_CACHE["at"] = 0.0
        terminal._HOLDER_CACHE["map"] = {}
        terminal._CODEX_PIDS_BY_CWD_CACHE["at"] = 0.0
        terminal._CODEX_PIDS_BY_CWD_CACHE["pids"] = {}

    def tearDown(self) -> None:
        terminal._HOLDER_CACHE["at"] = 0.0
        terminal._HOLDER_CACHE["map"] = {}
        terminal._CODEX_PIDS_BY_CWD_CACHE["at"] = 0.0
        terminal._CODEX_PIDS_BY_CWD_CACHE["pids"] = {}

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

    def test_new_thread_without_prompt_is_titled_new_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sessions = home / "sessions"
            day = sessions / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(home / "beam")
            rollout = day / "rollout-new.jsonl"
            write_codex_state(
                home,
                [
                    {
                        "id": "new",
                        "rollout_path": str(rollout),
                        "cwd": cwd,
                        "updated_ms": 1_782_897_000_000,
                    }
                ],
            )

            with (
                patch("beam.config.codex_sessions_dir", return_value=sessions),
                patch("beam.discovery.session_holder_pids", return_value={}),
                patch("beam.discovery.codex_live_pids_by_cwd", return_value={cwd: 123}),
            ):
                tasks = {task["id"]: task for task in discover_codex()}

        self.assertEqual(tasks["session:codex:new"]["title"], "New Chat")
        self.assertEqual(tasks["session:codex:new"]["pid"], 123)
        self.assertEqual(tasks["session:codex:new"]["status"], "needs_input")

    def test_slash_new_empty_thread_takes_liveness_from_previous_rollout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sessions = home / "sessions"
            day = sessions / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(home / "beam")
            old = day / "rollout-old.jsonl"
            new = day / "rollout-new.jsonl"
            write_jsonl(old, codex_rows("old", cwd, "title before slash new", "task_complete"))
            now = time.time()
            os.utime(old, (now - 20, now - 20))
            write_codex_state(
                home,
                [
                    {
                        "id": "new",
                        "rollout_path": str(new),
                        "cwd": cwd,
                        "updated_ms": 1_782_897_100_000,
                    },
                    {
                        "id": "old",
                        "rollout_path": str(old),
                        "cwd": cwd,
                        "title": "title before slash new",
                        "first_user_message": "title before slash new",
                        "updated_ms": 1_782_897_000_000,
                    },
                ],
            )

            with (
                patch("beam.config.codex_sessions_dir", return_value=sessions),
                patch("beam.discovery.session_holder_pids", return_value={str(old): 123}),
                patch("beam.discovery.codex_live_pids_by_cwd", return_value={cwd: 123}),
            ):
                tasks = {task["id"]: task for task in discover_codex()}

        self.assertEqual(tasks["session:codex:new"]["title"], "New Chat")
        self.assertEqual(tasks["session:codex:new"]["pid"], 123)
        self.assertEqual(tasks["session:codex:new"]["status"], "needs_input")
        self.assertEqual(tasks["session:codex:old"]["title"], "title before slash new")
        self.assertEqual(tasks["session:codex:old"]["pid"], 0)
        self.assertEqual(tasks["session:codex:old"]["status"], "stale")


if __name__ == "__main__":
    unittest.main()
