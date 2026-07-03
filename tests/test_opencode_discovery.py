from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from beam.discovery import discover_opencode


OPENCODE_FIXTURE_NOW = datetime.fromtimestamp(1_782_874_200)


def create_opencode_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            create table session (
                id text primary key,
                project_id text not null,
                slug text not null,
                directory text not null,
                title text not null,
                version text not null,
                time_created integer not null,
                time_updated integer not null
            );
            create table message (
                id text primary key,
                session_id text not null,
                time_created integer not null,
                time_updated integer not null,
                data text not null
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def insert_session(conn: sqlite3.Connection, session_id: str, title: str, cwd: str, updated: int) -> None:
    conn.execute(
        """
        insert into session (id, project_id, slug, directory, title, version, time_created, time_updated)
        values (?, 'project', ?, ?, ?, 'test', ?, ?)
        """,
        (session_id, session_id, cwd, title, updated - 100, updated),
    )
    conn.execute(
        """
        insert into message (id, session_id, time_created, time_updated, data)
        values (?, ?, ?, ?, ?)
        """,
        (
            f"msg-{session_id}",
            session_id,
            updated - 50,
            updated,
            json.dumps(
                {
                    "role": "assistant",
                    "time": {"completed": updated},
                    "finish": "stop",
                }
            ),
        ),
    )


class OpenCodeDiscoveryTests(unittest.TestCase):
    def test_only_latest_session_in_live_directory_stays_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = str(Path(tmp) / "beam")
            db_path = Path(tmp) / "opencode.db"
            create_opencode_db(db_path)
            conn = sqlite3.connect(db_path)
            try:
                insert_session(conn, "old-session", "title before resume", cwd, 1_782_874_000)
                insert_session(conn, "resumed-session", "title after resume", cwd, 1_782_874_100)
                conn.commit()
            finally:
                conn.close()

            with (
                patch("beam.config.opencode_db_path", return_value=db_path),
                patch("beam.discovery_opencode.opencode_live_dirs", return_value={cwd}),
            ):
                tasks = {task["id"]: task for task in discover_opencode(now=OPENCODE_FIXTURE_NOW)}

        self.assertEqual(tasks["session:opencode:resumed-session"]["title"], "title after resume")
        self.assertEqual(tasks["session:opencode:resumed-session"]["status"], "needs_input")
        self.assertEqual(tasks["session:opencode:old-session"]["title"], "title before resume")
        self.assertEqual(tasks["session:opencode:old-session"]["status"], "stale")


if __name__ == "__main__":
    unittest.main()
