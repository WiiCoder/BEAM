from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from beam import terminal
from beam.discovery import discover_codex


CODEX_FIXTURE_NOW = datetime.fromtimestamp(1_782_897_300_000 / 1000)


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


def codex_background_rows(session_id: str, cwd: str, prompt: str, exited: bool = False) -> list[dict]:
    rows = codex_rows(session_id, cwd, prompt, "task_started")
    rows.extend(
        [
            {
                "timestamp": "2026-07-01T08:02:00Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "exec_command",
                    "arguments": json.dumps(
                        {
                            "cmd": "./scripts/build-release.sh > /tmp/beam-build-release.log 2>&1",
                            "workdir": cwd,
                            "yield_time_ms": 30000,
                        }
                    ),
                    "call_id": "call-build",
                },
            },
            {
                "timestamp": "2026-07-01T08:02:30Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call-build",
                    "output": "Chunk ID: abc\nWall time: 30.001 seconds\nProcess running with session ID 42\nOutput:\n",
                },
            },
        ]
    )
    if exited:
        rows.extend(
            [
                {
                    "timestamp": "2026-07-01T08:03:00Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "name": "write_stdin",
                        "arguments": json.dumps({"session_id": 42, "chars": ""}),
                        "call_id": "call-poll",
                    },
                },
                {
                    "timestamp": "2026-07-01T08:03:05Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call-poll",
                        "output": "Chunk ID: def\nWall time: 4.2 seconds\nProcess exited with code 0\nOutput:\n",
                    },
                },
            ]
        )
    return rows


def codex_plan_call(plan: list[dict], explanation: str = "") -> dict:
    args: dict[str, object] = {"plan": plan}
    if explanation:
        args["explanation"] = explanation
    return {
        "timestamp": "2026-07-01T08:02:00Z",
        "type": "response_item",
        "payload": {
            "type": "function_call",
            "name": "update_plan",
            "arguments": json.dumps(args, ensure_ascii=False),
            "call_id": "call-plan",
        },
    }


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


def write_codex_logs(home: Path, rows: list[dict]) -> Path:
    db_path = home / "logs_2.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            create table logs (
                id integer primary key autoincrement,
                ts integer not null,
                ts_nanos integer not null,
                level text not null,
                target text not null,
                feedback_log_body text,
                thread_id text,
                process_uuid text,
                estimated_bytes integer not null default 0
            )
            """
        )
        for row in rows:
            ts_ms = int(row["ts_ms"])
            conn.execute(
                """
                insert into logs (
                    ts, ts_nanos, level, target, feedback_log_body,
                    thread_id, process_uuid, estimated_bytes
                )
                values (?, ?, 'INFO', ?, ?, ?, 'test-process', 0)
                """,
                (
                    ts_ms // 1000,
                    (ts_ms % 1000) * 1_000_000,
                    "codex_app_server::thread_state",
                    'app_server.request{rpc.method="thread/resume"}:resume_running_thread',
                    row["thread_id"],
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
                    tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

        self.assertEqual(tasks["session:codex:new"]["pid"], 123)
        self.assertEqual(tasks["session:codex:new"]["status"], "running")
        self.assertEqual(tasks["session:codex:new"]["title"], "fix stale codex session")
        self.assertEqual(tasks["session:codex:old"]["pid"], 0)
        self.assertEqual(tasks["session:codex:old"]["status"], "stale")
        self.assertEqual(tasks["session:codex:old"]["title"], "release BEAM.app")

    def test_running_background_terminal_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sessions"
            day = root / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(Path(tmp) / "beam")
            rollout = day / "rollout-build.jsonl"
            write_jsonl(rollout, codex_background_rows("build", cwd, "package release"))

            with (
                patch("beam.config.codex_sessions_dir", return_value=root),
                patch("beam.discovery_codex.session_holder_pids", return_value={str(rollout): 123}),
                patch("beam.discovery_codex.codex_live_pids_by_cwd", return_value={}),
            ):
                tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

        terminal_info = tasks["session:codex:build"]["background_terminal"]
        self.assertEqual(terminal_info["session_id"], 42)
        self.assertEqual(terminal_info["count"], 1)
        self.assertEqual(
            terminal_info["cmd"],
            "./scripts/build-release.sh > /tmp/beam-build-release.log 2>&1",
        )

    def test_exited_background_terminal_is_not_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sessions"
            day = root / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(Path(tmp) / "beam")
            rollout = day / "rollout-build.jsonl"
            write_jsonl(rollout, codex_background_rows("build", cwd, "package release", exited=True))

            with (
                patch("beam.config.codex_sessions_dir", return_value=root),
                patch("beam.discovery_codex.session_holder_pids", return_value={str(rollout): 123}),
                patch("beam.discovery_codex.codex_live_pids_by_cwd", return_value={}),
            ):
                tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

        self.assertNotIn("background_terminal", tasks["session:codex:build"])

    def test_latest_update_plan_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sessions"
            day = root / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(Path(tmp) / "beam")
            rollout = day / "rollout-plan.jsonl"
            rows = codex_rows("plan", cwd, "add plan chip", "task_started")
            rows.append(
                codex_plan_call(
                    [
                        {"step": "Read session card code", "status": "completed"},
                        {"step": "Add plan badge", "status": "in_progress"},
                    ],
                    "old plan",
                )
            )
            rows.append(
                codex_plan_call(
                    [
                        {"step": "Read session card code", "status": "completed"},
                        {"step": "Add plan badge", "status": "in_progress"},
                        {"step": "Run focused tests", "status": "pending"},
                    ],
                    "latest plan",
                )
            )
            write_jsonl(rollout, rows)

            with (
                patch("beam.config.codex_sessions_dir", return_value=root),
                patch("beam.discovery_codex.session_holder_pids", return_value={str(rollout): 123}),
                patch("beam.discovery_codex.codex_live_pids_by_cwd", return_value={}),
            ):
                tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

        plan = tasks["session:codex:plan"]["plan"]
        self.assertEqual(plan["open"], 2)
        self.assertEqual(plan["completed"], 1)
        self.assertEqual(plan["total"], 3)
        self.assertEqual(plan["explanation"], "latest plan")
        self.assertEqual(
            plan["items"],
            [
                {"step": "Read session card code", "status": "completed"},
                {"step": "Add plan badge", "status": "in_progress"},
                {"step": "Run focused tests", "status": "pending"},
            ],
        )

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
                patch("beam.discovery_codex.session_holder_pids", return_value={}),
                patch("beam.discovery_codex.codex_live_pids_by_cwd", return_value={cwd: 123}),
            ):
                tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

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
                patch("beam.discovery_codex.session_holder_pids", return_value={str(old): 123}),
                patch("beam.discovery_codex.codex_live_pids_by_cwd", return_value={cwd: 123}),
            ):
                tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

        self.assertEqual(tasks["session:codex:new"]["title"], "New Chat")
        self.assertEqual(tasks["session:codex:new"]["pid"], 123)
        self.assertEqual(tasks["session:codex:new"]["status"], "needs_input")
        self.assertEqual(tasks["session:codex:old"]["title"], "title before slash new")
        self.assertEqual(tasks["session:codex:old"]["pid"], 0)
        self.assertEqual(tasks["session:codex:old"]["status"], "stale")

    def test_resume_log_moves_liveness_to_resumed_thread_without_rollout_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sessions = home / "sessions"
            day = sessions / "2026" / "07" / "01"
            day.mkdir(parents=True)
            cwd = str(home / "beam")
            resumed_id = "00000000-0000-0000-0000-000000000001"
            newer_id = "00000000-0000-0000-0000-000000000002"
            resumed = day / f"rollout-{resumed_id}.jsonl"
            newer = day / f"rollout-{newer_id}.jsonl"
            write_jsonl(resumed, codex_rows(resumed_id, cwd, "title before resume", "task_complete"))
            write_jsonl(newer, codex_rows(newer_id, cwd, "title after slash new", "task_complete"))
            filler_rows = []
            for index in range(9):
                filler_id = f"00000000-0000-0000-0000-{index + 10:012d}"
                filler = day / f"rollout-{filler_id}.jsonl"
                write_jsonl(filler, codex_rows(filler_id, cwd, f"newer inactive {index}", "task_complete"))
                filler_rows.append(
                    {
                        "id": filler_id,
                        "rollout_path": str(filler),
                        "cwd": cwd,
                        "title": f"newer inactive {index}",
                        "first_user_message": f"newer inactive {index}",
                        "updated_ms": 1_782_897_110_000 + index,
                    }
                )
            now = time.time()
            os.utime(resumed, (now - 20, now - 20))
            os.utime(newer, (now - 10, now - 10))
            write_codex_state(
                home,
                [
                    {
                        "id": newer_id,
                        "rollout_path": str(newer),
                        "cwd": cwd,
                        "title": "title after slash new",
                        "first_user_message": "title after slash new",
                        "updated_ms": 1_782_897_150_000,
                    },
                    {
                        "id": resumed_id,
                        "rollout_path": str(resumed),
                        "cwd": cwd,
                        "title": "title before resume",
                        "first_user_message": "title before resume",
                        "updated_ms": 1_782_897_000_000,
                    },
                ]
                + filler_rows,
            )
            write_codex_logs(home, [{"thread_id": resumed_id, "ts_ms": 1_782_897_200_000}])

            with (
                patch("beam.config.codex_sessions_dir", return_value=sessions),
                patch("beam.discovery_codex.session_holder_pids", return_value={str(newer): 123}),
                patch("beam.discovery_codex.codex_live_pids_by_cwd", return_value={cwd: 123}),
            ):
                tasks = {task["id"]: task for task in discover_codex(now=CODEX_FIXTURE_NOW)}

        resumed_task = tasks[f"session:codex:{resumed_id}"]
        newer_task = tasks[f"session:codex:{newer_id}"]
        self.assertEqual(resumed_task["title"], "title before resume")
        self.assertEqual(resumed_task["pid"], 123)
        self.assertEqual(resumed_task["status"], "needs_input")
        self.assertEqual(newer_task["title"], "title after slash new")
        self.assertEqual(newer_task["pid"], 0)
        self.assertEqual(newer_task["status"], "stale")


if __name__ == "__main__":
    unittest.main()
