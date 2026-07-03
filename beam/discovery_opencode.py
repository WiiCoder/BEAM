from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config
from .discovery_core import (
    DISCOVERY_WINDOW_HOURS,
    MAX_PER_TOOL,
    discovered_task,
    parse_epoch,
    project_name,
)
from .terminal import opencode_live_dirs


def discover_opencode(now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now()
    db_path = config.opencode_db_path()
    if not db_path.exists():
        return []
    cutoff = now - timedelta(hours=DISCOVERY_WINDOW_HOURS)
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return []
    try:
        rows = conn.execute(
            """
            select id, title, directory, time_updated
            from session
            order by time_updated desc
            limit ?
            """,
            (MAX_PER_TOOL,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()

    eligible_rows: list[tuple[Any, Any, Any, datetime]] = []
    for session_id, title, directory, time_updated in rows:
        updated = parse_epoch(time_updated)
        if updated and updated < cutoff:
            continue
        eligible_rows.append((session_id, title, directory, updated or now))

    # One bulk scan of running opencode processes; reused for every session below.
    live_dirs = opencode_live_dirs()
    live_session_by_cwd: dict[str, str] = {}
    for session_id, _, directory, _ in eligible_rows:
        cwd = str(directory or "")
        if cwd and dir_has_live_opencode(cwd, live_dirs):
            live_session_by_cwd.setdefault(cwd.rstrip("/"), str(session_id))

    tasks = []
    for session_id, title, directory, updated in eligible_rows:
        cwd = str(directory or "")
        alive = live_session_by_cwd.get(cwd.rstrip("/")) == str(session_id)
        status = opencode_status(db_path, session_id, updated, alive)
        tasks.append(
            discovered_task(
                tool="opencode",
                task_id=f"session:opencode:{session_id}",
                title=str(title or f"{project_name(cwd)} · OpenCode session"),
                cwd=cwd,
                status=status,
                message="discovered from OpenCode database",
                updated_at=updated,
                source=str(db_path),
            )
        )
    return tasks


def dir_has_live_opencode(directory: str, live_dirs: set[str]) -> bool:
    """Whether some running opencode process sits in this session's project tree.

    `session.directory` is the project (git worktree) root opencode resolved to, while
    a process launched from a subdirectory keeps that subdirectory as its cwd, so a
    match is "process cwd equals or is nested under the session directory".
    """
    if not directory:
        return False
    root = directory.rstrip("/")
    return any(d.rstrip("/") == root or d.startswith(root + "/") for d in live_dirs)


def opencode_status(db_path: Path, session_id: str, updated: datetime, alive: bool) -> str:
    inferred = opencode_inferred_status(db_path, session_id, updated)
    if inferred == "failed":
        # An errored turn is worth surfacing as failed even after the window closes.
        return "failed"
    if not alive:
        # No opencode process is running in this session's project: the window was
        # closed, so a finished turn is an ended session, not a live prompt waiting on
        # the user. Mark it stale instead of leaving it green. Mirrors codex_status.
        return "stale"
    return inferred or "running"


def opencode_inferred_status(db_path: Path, session_id: str, updated: datetime) -> str:
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute(
            """
            select data
            from message
            where session_id = ?
            order by time_updated desc
            limit 20
            """,
            (session_id,),
        ).fetchall()
    except sqlite3.Error:
        return ""
    finally:
        try:
            conn.close()
        except UnboundLocalError:
            pass

    for (data,) in row:
        try:
            message = json.loads(data)
        except json.JSONDecodeError:
            continue
        if message.get("role") != "assistant":
            continue
        message_time = message.get("time") if isinstance(message.get("time"), dict) else {}
        if "completed" not in message_time:
            return "running"
        finish = str(message.get("finish") or "")
        if finish in ("error", "failed"):
            return "failed"
        # A completed turn (finish "stop" or any other recognized stop reason) hands
        # control back to the user; the liveness gate decides if anyone is still there.
        return "needs_input"

    return ""
