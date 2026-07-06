from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from beam.discovery import discover_claude


def write_json(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


class ClaudeDiscoveryTitleTests(unittest.TestCase):
    def test_live_new_session_without_prompt_is_titled_new_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            sessions.mkdir()
            projects.mkdir()
            session_file = sessions / "session-1.json"
            write_json(
                session_file,
                {
                    "sessionId": "session-1",
                    "cwd": str(root / "beam"),
                    "status": "idle",
                    "pid": 0,
                    "updatedAt": "2026-07-01T08:00:00Z",
                },
            )

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
            ):
                tasks = discover_claude()

        self.assertEqual(tasks[0]["title"], "New Chat")

    def test_old_live_status_file_takes_precedence_over_active_empty_project_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            project_dir = projects / "-tmp-beam"
            sessions.mkdir()
            project_dir.mkdir(parents=True)
            cwd = "/tmp/beam"
            status_file = sessions / "12345.json"
            log_file = project_dir / "live-session.jsonl"
            write_json(
                status_file,
                {
                    "sessionId": "live-session",
                    "cwd": cwd,
                    "status": "idle",
                    "pid": 12345,
                    "updatedAt": "2026-07-01T08:00:00Z",
                    "statusUpdatedAt": "2026-07-01T08:00:00Z",
                },
            )
            write_jsonl(
                log_file,
                [
                    {
                        "sessionId": "live-session",
                        "cwd": cwd,
                        "type": "summary",
                        "summary": "/clear",
                    }
                ],
            )
            old = 1_782_874_100
            fresh = 1_783_022_400
            os.utime(status_file, (old, old))
            os.utime(log_file, (fresh, fresh))

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
                patch("beam.discovery.pid_exists", return_value=True),
            ):
                tasks = discover_claude()

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], "session:claude:live-session")
        self.assertEqual(tasks[0]["title"], "New Chat")
        self.assertEqual(tasks[0]["status"], "needs_input")
        self.assertEqual(tasks[0]["message"], "Claude status: idle")

    def test_live_session_uses_latest_project_log_after_slash_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            project_dir = projects / "-tmp-beam"
            sessions.mkdir()
            project_dir.mkdir(parents=True)
            cwd = "/tmp/beam"
            status_file = sessions / "window-1.json"
            old_log = project_dir / "old-session.jsonl"
            resumed_log = project_dir / "resumed-session.jsonl"
            write_json(
                status_file,
                {
                    "sessionId": "old-session",
                    "cwd": cwd,
                    "status": "idle",
                    "pid": 0,
                    "updatedAt": "2026-07-01T08:00:00Z",
                },
            )
            write_jsonl(
                old_log,
                [
                    {
                        "sessionId": "old-session",
                        "cwd": cwd,
                        "type": "user",
                        "message": {"content": "title before resume"},
                    }
                ],
            )
            write_jsonl(
                resumed_log,
                [
                    {
                        "sessionId": "resumed-session",
                        "cwd": cwd,
                        "type": "user",
                        "message": {"content": "title after resume"},
                    }
                ],
            )
            now = 1_782_874_100
            os.utime(old_log, (now - 10, now - 10))
            os.utime(resumed_log, (now, now))

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
            ):
                tasks = discover_claude()

        self.assertEqual(tasks[0]["id"], "session:claude:resumed-session")
        self.assertEqual(tasks[0]["title"], "title after resume")

    def test_project_log_new_session_without_prompt_is_titled_new_chat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            project_dir = projects / "-Users-apple-Data-workspace-company-beam"
            sessions.mkdir()
            project_dir.mkdir(parents=True)
            session_file = project_dir / "session-1.jsonl"
            write_jsonl(
                session_file,
                [
                    {
                        "sessionId": "session-1",
                        "cwd": str(root / "beam"),
                        "type": "summary",
                        "summary": "/new",
                    }
                ],
            )

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
            ):
                tasks = discover_claude()

        self.assertEqual(tasks[0]["title"], "New Chat")

    def test_project_log_without_live_process_is_stale_even_when_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            project_dir = projects / "-tmp-beam"
            sessions.mkdir()
            project_dir.mkdir(parents=True)
            session_file = project_dir / "session-1.jsonl"
            write_jsonl(
                session_file,
                [
                    {
                        "sessionId": "session-1",
                        "cwd": "/tmp/beam",
                        "type": "user",
                        "message": {"content": "<command-name>/clear</command-name>"},
                    },
                    {"type": "last-prompt", "sessionId": "session-1"},
                ],
            )

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
                patch("beam.discovery.claude_live_process", return_value={}),
            ):
                tasks = discover_claude()

        self.assertEqual(tasks[0]["title"], "New Chat")
        self.assertEqual(tasks[0]["status"], "stale")

    def test_local_command_stdout_is_not_used_as_title(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            project_dir = projects / "-tmp-beam"
            sessions.mkdir()
            project_dir.mkdir(parents=True)
            session_file = project_dir / "session-1.jsonl"
            write_jsonl(
                session_file,
                [
                    {
                        "sessionId": "session-1",
                        "cwd": "/tmp/beam",
                        "type": "user",
                        "message": {
                            "content": "<local-command-stdout>Set model to 1m Fable 5"
                            " (claude-fable-5-1m)</local-command-stdout>"
                        },
                    }
                ],
            )

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
                patch("beam.discovery.claude_live_process", return_value={"pid": 12345}),
            ):
                tasks = discover_claude()

        self.assertEqual(tasks[0]["title"], "New Chat")

    def test_live_project_log_new_session_without_prompt_needs_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sessions = root / "sessions"
            projects = root / "projects"
            project_dir = projects / "-tmp-beam"
            sessions.mkdir()
            project_dir.mkdir(parents=True)
            session_file = project_dir / "session-1.jsonl"
            write_jsonl(
                session_file,
                [
                    {
                        "sessionId": "session-1",
                        "cwd": "/tmp/beam",
                        "type": "user",
                        "message": {"content": "<command-name>/new</command-name>"},
                    }
                ],
            )

            with (
                patch("beam.config.claude_sessions_dir", return_value=sessions),
                patch("beam.config.claude_projects_dir", return_value=projects),
                patch("beam.discovery.claude_live_process", return_value={"pid": 12345}),
            ):
                tasks = discover_claude()

        self.assertEqual(tasks[0]["title"], "New Chat")
        self.assertEqual(tasks[0]["status"], "needs_input")
        self.assertEqual(tasks[0]["pid"], 12345)


if __name__ == "__main__":
    unittest.main()
