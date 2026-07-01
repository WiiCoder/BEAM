from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config
from .state import pid_exists
from .terminal import (
    ancestor_pids,
    codex_live_pids_by_cwd,
    enrich_task_location,
    opencode_live_dirs,
    process_parent_map,
    session_holder_pids,
)


DISCOVERY_WINDOW_HOURS = int(os.environ.get("BEAM_DISCOVERY_HOURS", "24"))
ACTIVE_MINUTES = int(os.environ.get("BEAM_ACTIVE_MINUTES", "20"))
MAX_PER_TOOL = int(os.environ.get("BEAM_MAX_DISCOVERED", "8"))
NEW_CHAT_TITLE = "New Chat"


def discover_tasks() -> dict[str, dict[str, Any]]:
    tasks: dict[str, dict[str, Any]] = {}
    for task in discover_codex() + discover_claude() + discover_opencode():
        if task.get("status") in ("running", "needs_input"):
            enrich_task_location(task)
        tasks[task["id"]] = task
    link_subsessions(tasks)
    return tasks


def link_subsessions(tasks: dict[str, dict[str, Any]]) -> None:
    """Nest agent-spawned sessions under the session that launched them.

    When Claude Code runs codex through its MCP server (e.g. a background review), the
    codex rollout is held open by a process descended from the Claude process, so the
    rollout holder pid's ancestry passes through the Claude session's pid. We map each
    live Claude session by pid, then walk every other session's holder pid up the
    process tree; an ancestor match means "Claude launched this", and we record the
    Claude session as its parent so the UI can show it as a child instead of a
    free-standing card.

    Mutates `tasks` in place, setting ``parent_id`` on matched children. Sessions with
    no live holder pid (closed windows) can't be walked and stay top-level.
    """
    # pid -> claude session id. On the off chance a stale session file still claims a
    # live pid, keep the most recently updated one so we link to the current session.
    claude_pids: dict[int, str] = {}
    newest: dict[int, str] = {}
    for task in tasks.values():
        if task.get("tool") != "claude":
            continue
        pid = task.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            continue
        updated = str(task.get("updated_at") or "")
        if pid not in claude_pids or updated >= newest[pid]:
            claude_pids[pid] = task["id"]
            newest[pid] = updated
    if not claude_pids:
        return
    parents = process_parent_map()
    ancestor_cache: dict[int, str] = {}
    for task in tasks.values():
        if task.get("tool") == "claude":
            continue
        pid = task.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            continue
        if pid not in ancestor_cache:
            parent_id = ""
            for ancestor in ancestor_pids(pid, parents):
                if ancestor in claude_pids:
                    parent_id = claude_pids[ancestor]
                    break
            ancestor_cache[pid] = parent_id
        parent_id = ancestor_cache[pid]
        if parent_id and parent_id != task["id"]:
            task["parent_id"] = parent_id


def discover_codex() -> list[dict[str, Any]]:
    root = config.codex_sessions_dir()
    files = recent_files(root, "*.jsonl")[:MAX_PER_TOOL] if root.exists() else []
    resume_signals = latest_codex_resume_signals()
    threads = recent_codex_threads(set(resume_signals))
    for row in threads:
        row["resume_at_ms"] = resume_signals.get(str(row.get("id") or ""), 0)
    paths = unique_paths(
        files
        + [
            Path(str(row["rollout_path"]))
            for row in threads
            if str(row.get("rollout_path") or "")
        ]
    )
    if not paths and not threads:
        return []
    # One bulk lsof: which rollout files are still held open (i.e. window alive).
    holders = session_holder_pids(paths)
    live_pids_by_cwd = codex_live_pids_by_cwd() if threads else {}
    latest_thread_by_cwd = latest_codex_thread_by_cwd(threads)
    active_thread_by_cwd = active_codex_thread_by_cwd(threads, resume_signals, latest_thread_by_cwd)
    tasks: dict[str, dict[str, Any]] = {}
    for row in threads:
        task = codex_task_from_thread(row, holders, live_pids_by_cwd, active_thread_by_cwd)
        if task:
            tasks[task["id"]] = task
    for path in files:
        task = codex_task_from_rollout(path, holders)
        tasks.setdefault(task["id"], task)
    return sorted(tasks.values(), key=lambda task: str(task.get("updated_at") or ""), reverse=True)[:MAX_PER_TOOL]


def codex_task_from_rollout(path: Path, holders: dict[str, int]) -> dict[str, Any]:
    meta = first_jsonl_payload(path, wanted_type="session_meta")
    cwd = str(meta.get("cwd") or "")
    session_id = str(meta.get("session_id") or meta.get("id") or path.stem)
    prompt = first_codex_user_prompt(path)
    updated = datetime.fromtimestamp(path.stat().st_mtime)
    pid = holders.get(str(path), 0)
    # source == "mcp" means codex was spawned programmatically (e.g. Claude Code's
    # background code review), so no human is attached to prompt — a finished turn
    # is "done", not "needs_input".
    interactive = str(meta.get("source") or "") != "mcp"
    events = tail_jsonl_objects(path, max_lines=200)
    status = codex_status(events, alive=pid > 0, interactive=interactive)
    # Time a running turn from its true start (the rollout's task_started) so the GUI
    # timer is exact and survives a restart, mirroring Claude's statusUpdatedAt.
    status_changed = codex_turn_started_at(events) if status == "running" else None
    return discovered_task(
        tool="codex",
        task_id=f"session:codex:{session_id}",
        title=prompt or NEW_CHAT_TITLE,
        cwd=cwd,
        status=status,
        message="Codex status inferred from session events",
        updated_at=updated,
        source=str(path),
        pid=pid,
        status_changed_at=status_changed,
    )


def codex_task_from_thread(
    row: dict[str, Any],
    holders: dict[str, int],
    live_pids_by_cwd: dict[str, int],
    active_thread_by_cwd: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    path_text = str(row.get("rollout_path") or "")
    path = Path(path_text) if path_text else None
    meta = first_jsonl_payload(path, wanted_type="session_meta") if path and path.exists() else {}
    session_id = str(row.get("id") or meta.get("session_id") or meta.get("id") or (path.stem if path else ""))
    if not session_id:
        return None
    cwd = str(row.get("cwd") or meta.get("cwd") or "")
    prompt = first_codex_user_prompt(path) if path and path.exists() else ""
    title = prompt or codex_thread_title(row) or NEW_CHAT_TITLE
    activity_ms = max(int(row.get("sort_ms") or 0), int(row.get("resume_at_ms") or 0))
    updated = parse_epoch(activity_ms) or parse_epoch(row.get("updated_ms"))
    if not updated and path:
        try:
            updated = datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            pass
    updated = updated or datetime.now()

    pid = holders.get(path_text, 0)
    cwd_key = cwd.rstrip("/")
    latest = active_thread_by_cwd.get(cwd_key)
    if latest and latest.get("id") == row.get("id") and not pid:
        pid = live_pids_by_cwd.get(cwd_key, 0)
    elif latest and latest.get("id") != row.get("id") and pid == live_pids_by_cwd.get(cwd_key):
        # `/new` creates the next thread before it has a meaningful rollout body. In
        # that gap, Codex may still hold the previous rollout open for context; keep
        # that old rollout stale and move the live pid to the newer thread.
        pid = 0

    events = tail_jsonl_objects(path, max_lines=200) if path and path.exists() else []
    interactive = str(row.get("source") or meta.get("source") or "") != "mcp"
    if events:
        status = codex_status(events, alive=pid > 0, interactive=interactive)
    elif not interactive:
        status = "done"
    else:
        status = "needs_input" if pid > 0 else "stale"
    status_changed = codex_turn_started_at(events) if status == "running" else None
    return discovered_task(
        tool="codex",
        task_id=f"session:codex:{session_id}",
        title=title,
        cwd=cwd,
        status=status,
        message="Codex status inferred from thread state",
        updated_at=updated,
        source=path_text or str(row.get("db_path") or ""),
        pid=pid,
        status_changed_at=status_changed,
    )


def recent_codex_threads(extra_ids: set[str] | None = None) -> list[dict[str, Any]]:
    cutoff_ms = int((datetime.now() - timedelta(hours=DISCOVERY_WINDOW_HOURS)).timestamp() * 1000)
    extra_ids = {sid for sid in (extra_ids or set()) if re.fullmatch(r"[0-9a-fA-F-]{36}", sid)}
    extra_id_list = sorted(extra_ids)
    rows: list[dict[str, Any]] = []
    for db_path in codex_state_db_paths():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            extra_clause = ""
            extra_order_clause = ""
            params: list[Any] = [cutoff_ms]
            if extra_id_list:
                placeholders = ",".join("?" for _ in extra_id_list)
                extra_clause = f" or id in ({placeholders})"
                extra_order_clause = f"case when id in ({placeholders}) then 0 else 1 end,"
                params.extend(extra_id_list)
                params.extend(extra_id_list)
            params.append(MAX_PER_TOOL * 2 + len(extra_id_list))
            result = conn.execute(
                f"""
                select
                    id,
                    rollout_path,
                    cwd,
                    title,
                    first_user_message,
                    source,
                    preview,
                    coalesce(nullif(updated_at_ms, 0), updated_at * 1000) as updated_ms,
                    coalesce(
                        nullif(recency_at_ms, 0),
                        nullif(updated_at_ms, 0),
                        updated_at * 1000
                    ) as sort_ms
                from threads
                where archived = 0
                  and (
                    coalesce(
                        nullif(recency_at_ms, 0),
                        nullif(updated_at_ms, 0),
                        updated_at * 1000
                    ) >= ?
                    {extra_clause}
                  )
                order by {extra_order_clause} sort_ms desc
                limit ?
                """,
                params,
            ).fetchall()
        except sqlite3.Error:
            continue
        finally:
            try:
                conn.close()
            except UnboundLocalError:
                pass
        for row in result:
            item = dict(row)
            if not codex_rollout_path_is_safe(str(item.get("rollout_path") or "")):
                continue
            item["db_path"] = str(db_path)
            rows.append(item)

    deduped: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = str(row.get("id") or row.get("rollout_path") or "")
        if not key:
            continue
        current = deduped.get(key)
        if current is None or int(row.get("sort_ms") or 0) >= int(current.get("sort_ms") or 0):
            deduped[key] = row
    ordered = sorted(
        deduped.values(),
        key=lambda row: (str(row.get("id") or "") in extra_ids, int(row.get("sort_ms") or 0)),
        reverse=True,
    )
    return ordered[: MAX_PER_TOOL + len(extra_ids)]


def latest_codex_resume_signals() -> dict[str, int]:
    """thread id -> latest `/resume` timestamp in ms, read from Codex app logs."""
    signals: dict[str, int] = {}
    for db_path in codex_logs_db_paths():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            rows = conn.execute(
                """
                select thread_id, ts, ts_nanos
                from logs
                where target = 'codex_app_server::thread_state'
                  and feedback_log_body like '%rpc.method="thread/resume"%'
                order by ts desc, ts_nanos desc
                limit 100
                """
            ).fetchall()
        except sqlite3.Error:
            continue
        finally:
            try:
                conn.close()
            except UnboundLocalError:
                pass
        for thread_id, ts, ts_nanos in rows:
            thread_id = str(thread_id or "")
            if not re.fullmatch(r"[0-9a-fA-F-]{36}", thread_id):
                continue
            try:
                at_ms = int(ts) * 1000 + int(ts_nanos or 0) // 1_000_000
            except (TypeError, ValueError):
                continue
            signals[thread_id] = max(at_ms, signals.get(thread_id, 0))
    return signals


def codex_logs_db_paths() -> list[Path]:
    home = config.codex_sessions_dir().parent
    if not home.exists():
        return []
    paths = [path for path in home.glob("logs_*.sqlite") if path.is_file()]
    return sorted(paths, key=lambda path: path.stat().st_mtime, reverse=True)


def codex_state_db_paths() -> list[Path]:
    home = config.codex_sessions_dir().parent
    if not home.exists():
        return []
    paths = [path for path in home.glob("state_*.sqlite") if path.is_file()]
    return sorted(paths, key=lambda path: path.stat().st_mtime, reverse=True)


def latest_codex_thread_by_cwd(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        cwd = str(row.get("cwd") or "").rstrip("/")
        if not cwd:
            continue
        current = latest.get(cwd)
        if current is None or int(row.get("sort_ms") or 0) >= int(current.get("sort_ms") or 0):
            latest[cwd] = row
    return latest


def active_codex_thread_by_cwd(
    rows: list[dict[str, Any]],
    resume_signals: dict[str, int],
    fallback: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    active = dict(fallback)
    for row in rows:
        thread_id = str(row.get("id") or "")
        resumed_at = resume_signals.get(thread_id)
        if not resumed_at:
            continue
        cwd = str(row.get("cwd") or "").rstrip("/")
        if not cwd:
            continue
        current = active.get(cwd)
        current_id = str(current.get("id") or "") if current else ""
        current_activity_at = int(current.get("sort_ms") or 0) if current else 0
        current_resumed_at = resume_signals.get(current_id, 0)
        current_signal_at = max(current_activity_at, current_resumed_at)
        if current is None or resumed_at >= current_signal_at:
            active[cwd] = row
    return active


def codex_thread_title(row: dict[str, Any]) -> str:
    for key in ("first_user_message", "title", "preview"):
        candidate = clean_title_text(row.get(key))
        if is_meaningful_user_prompt(candidate):
            return candidate
    return ""


def unique_paths(paths: list[Path]) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        text = str(path)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(path)
    return result


def codex_rollout_path_is_safe(value: str) -> bool:
    if not value:
        return False
    try:
        root = config.codex_sessions_dir().resolve(strict=False)
        path = Path(value).expanduser().resolve(strict=False)
        path.relative_to(root)
    except (OSError, ValueError):
        return False
    return True


def discover_claude() -> list[dict[str, Any]]:
    session_dir = config.claude_sessions_dir()
    tasks = []
    if session_dir.exists():
        for path in recent_files(session_dir, "*.json")[:MAX_PER_TOOL]:
            try:
                obj = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            cwd = str(obj.get("cwd") or "")
            status_session_id = str(obj.get("sessionId") or path.stem)
            log_path = latest_claude_project_log(cwd) or claude_session_log(status_session_id)
            session_id = claude_log_session_id(log_path) if log_path else status_session_id
            prompt = first_claude_user_prompt(log_path) if log_path else ""
            raw_status = str(obj.get("status") or "unknown")
            pid = obj.get("pid")
            updated = parse_time(obj.get("updatedAt") or obj.get("statusUpdatedAt")) or datetime.fromtimestamp(path.stat().st_mtime)
            status_changed = parse_time(obj.get("statusUpdatedAt"))
            status = claude_status(raw_status, pid)
            # How many sub-agents are executing right now. The main Claude agent is
            # the owning session and is not included in this badge count.
            agents = claude_running_agents(session_id) if status == "running" else 0
            tasks.append(
                discovered_task(
                    tool="claude",
                    task_id=f"session:claude:{session_id}",
                    title=prompt or NEW_CHAT_TITLE,
                    cwd=cwd,
                    status=status,
                    message=f"Claude status: {raw_status}",
                    updated_at=updated,
                    source=str(path),
                    pid=pid if isinstance(pid, int) else 0,
                    agents=agents,
                    status_changed_at=status_changed,
                )
            )
    if tasks:
        return tasks

    project_root = config.claude_projects_dir()
    if not project_root.exists():
        return []
    for path in recent_files(project_root, "*.jsonl")[:MAX_PER_TOOL]:
        if path.parent.name == "subagents":
            continue
        meta = first_claude_jsonl_meta(path)
        cwd = str(meta.get("cwd") or decode_claude_project_path(path.parent.name))
        session_id = claude_log_session_id(path)
        prompt = first_claude_user_prompt(path)
        updated = datetime.fromtimestamp(path.stat().st_mtime)
        status = "running" if is_active(updated) else "stale"
        tasks.append(
            discovered_task(
                tool="claude",
                task_id=f"session:claude:{session_id}",
                title=prompt or NEW_CHAT_TITLE,
                cwd=cwd,
                status=status,
                message="discovered from Claude project log",
                updated_at=updated,
                source=str(path),
            )
        )
    return tasks


def discover_opencode() -> list[dict[str, Any]]:
    db_path = config.opencode_db_path()
    if not db_path.exists():
        return []
    cutoff = datetime.now() - timedelta(hours=DISCOVERY_WINDOW_HOURS)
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
        eligible_rows.append((session_id, title, directory, updated or datetime.now()))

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


def discovered_task(
    *,
    tool: str,
    task_id: str,
    title: str,
    cwd: str,
    status: str,
    message: str,
    updated_at: datetime,
    source: str,
    pid: int = 0,
    agents: int = 0,
    status_changed_at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "id": task_id,
        "tool": tool,
        "title": title,
        "cwd": cwd,
        "pid": pid,
        "status": status,
        "message": message,
        "agents": agents,
        "started_at": updated_at.isoformat(timespec="seconds"),
        "updated_at": updated_at.isoformat(timespec="seconds"),
        # When the session last changed status (e.g. Claude's statusUpdatedAt). For a
        # running session this is the moment the current response began, so the GUI can
        # time it. None when the tool doesn't expose a status-transition timestamp.
        "status_changed_at": status_changed_at.isoformat(timespec="seconds") if status_changed_at else None,
        "source": source,
        "discovered": True,
    }


def recent_files(root: Path, pattern: str) -> list[Path]:
    cutoff = datetime.now() - timedelta(hours=DISCOVERY_WINDOW_HOURS)
    files = []
    for path in root.rglob(pattern):
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            continue
        if mtime >= cutoff:
            files.append(path)
    return sorted(files, key=lambda path: path.stat().st_mtime, reverse=True)


def first_jsonl_payload(path: Path, wanted_type: str) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                obj = json.loads(line)
                if obj.get("type") == wanted_type and isinstance(obj.get("payload"), dict):
                    return obj["payload"]
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def first_claude_jsonl_meta(path: Path) -> dict[str, Any]:
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                obj = json.loads(line)
                if obj.get("cwd") or obj.get("sessionId"):
                    return obj
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def first_codex_user_prompt(path: Path) -> str:
    """First meaningful user prompt — the task that opened the session.

    Using the first prompt (instead of the latest) keeps the title stable and
    representative of what the session is actually about.
    """
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("type") != "event_msg":
                    continue
                payload = obj.get("payload")
                if not isinstance(payload, dict):
                    continue
                if payload.get("type") != "user_message":
                    continue
                candidate = clean_title_text(payload.get("message"))
                if is_meaningful_user_prompt(candidate):
                    return candidate
    except OSError:
        return ""
    return ""


def codex_status(events: list[dict[str, Any]], alive: bool, interactive: bool = True) -> str:
    inferred = infer_codex_status(events)
    if inferred == "failed":
        return inferred
    if not interactive and inferred == "needs_input":
        # A non-interactive (MCP-spawned) codex session has no human to prompt, so a
        # completed turn is done — never "waiting for input". Holds even while the
        # app-server keeps the rollout file open.
        return "done"
    if not alive:
        # No process holds the rollout file open: the codex window is closed, so a
        # "waiting for input" turn is a finished session, not a live prompt. Mark it
        # ended instead of leaving it green for the rest of the activity window.
        return "stale"
    return inferred or "running"


def codex_turn_started_at(events: list[dict[str, Any]]) -> datetime | None:
    """When the current codex turn began — the timestamp of the latest `task_started`.

    A running session's timer should count from the moment the turn started, not from
    when Beam first happened to poll it (which is poll-quantized and resets on a GUI
    restart). We scan the tail backwards for the most recent `task_started` — the start
    of the in-flight turn, since no `task_complete` has closed it yet — and fall back to
    the latest user submission. None when neither is in the tail window, in which case
    the GUI keeps its first-observed-running fallback.
    """
    for wanted in ("task_started", "user_message"):
        for obj in reversed(events):
            if obj.get("type") != "event_msg":
                continue
            payload = obj.get("payload")
            if isinstance(payload, dict) and payload.get("type") == wanted:
                return parse_time(obj.get("timestamp"))
    return None


def tail_jsonl_objects(path: Path, max_lines: int) -> list[dict[str, Any]]:
    """Parse only the last `max_lines` JSON lines, reading from the END of the file.

    Session logs run to several MB; the snapshot poll calls this for every codex and
    running Claude session every 2.5s, so a whole-file parse here was the bulk of the
    poll cost (and the UI jank). Reading backwards in 64 KB blocks makes the cost
    track the tail size, not the file size.
    """
    block = 65536
    data = b""
    pos = 0
    try:
        with path.open("rb") as fh:
            pos = fh.seek(0, 2)
            while pos > 0 and data.count(b"\n") <= max_lines:
                read_size = min(block, pos)
                pos -= read_size
                fh.seek(pos)
                data = fh.read(read_size) + data
    except OSError:
        return []
    lines = data.splitlines()
    if pos > 0 and lines:
        lines = lines[1:]  # we stopped mid-file: the leading line may be a fragment
    items: list[dict[str, Any]] = []
    for raw in lines[-max_lines:]:
        try:
            obj = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(obj, dict):
            items.append(obj)
    return items


def infer_codex_status(events: list[dict[str, Any]]) -> str:
    for obj in reversed(events):
        top_type = obj.get("type")
        payload = obj.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        payload_type = payload.get("type")

        if top_type in ("error", "fatal_error"):
            return "failed"
        if top_type in ("turn_aborted", "interrupted"):
            return "needs_input"

        if top_type == "event_msg":
            if payload_type == "task_complete":
                return "needs_input"
            if payload_type == "task_started":
                # The turn just opened: `task_started` is written before the turn's
                # `user_message`/`reasoning` flush, so for the window in between the
                # reverse scan would otherwise fall back to the PREVIOUS turn's
                # `task_complete` and flip an actively-starting session to 等待输入
                # (resetting its timer). `task_started` always sits after its turn's
                # prior `task_complete` and before its own, so reading it as running
                # leaves the genuine end-of-turn wait (task_complete/turn_aborted,
                # both below it in file order) intact.
                return "running"
            if payload_type == "user_message":
                return "running"
            if payload_type in ("error", "agent_error", "turn_failed"):
                return "failed"
            if payload_type in ("turn_aborted", "interrupted"):
                return "needs_input"
            if payload_type == "agent_message":
                return "running"
            continue

        if top_type != "response_item":
            continue

        if payload_type == "message":
            role = payload.get("role")
            if role in ("assistant", "user"):
                # A codex turn interleaves assistant text with tool calls and is closed
                # only by `task_complete`. An assistant `message` is therefore a mid-turn
                # progress note (a "preamble" before the next tool batch), NOT a prompt
                # for input — the same text is also logged as an `agent_message`, already
                # treated as running above. Reading it as needs_input flipped an actively
                # working session to 等待输入 (and reset its timer) during the seconds codex
                # paused after a preamble before its next tool call. The genuine
                # end-of-turn wait is caught by `task_complete` / `turn_aborted` instead.
                return "running"
            continue
        if payload_type in ("function_call", "function_call_output", "reasoning"):
            return "running"
        if payload_type in ("error", "agent_error"):
            return "failed"

    return ""


def claude_prompt_for_session(session_id: str) -> str:
    path = claude_session_log(session_id)
    return first_claude_user_prompt(path) if path else ""


def latest_claude_project_log(cwd: str) -> Path | None:
    """Newest top-level Claude project log for a cwd.

    Claude's live status JSON can keep the pre-``/resume`` session id while the
    project log has already moved to the resumed session. Treat the latest direct
    project log in that cwd as the effective live session.
    """
    if not cwd:
        return None
    project_root = config.claude_projects_dir()
    if not project_root.exists():
        return None
    candidates: list[Path] = []
    project_dir = project_root / encode_claude_project_path(cwd)
    if project_dir.exists():
        candidates.extend(path for path in project_dir.glob("*.jsonl") if path.is_file())
    else:
        for path in project_root.glob("*/*.jsonl"):
            meta = first_claude_jsonl_meta(path)
            path_cwd = str(meta.get("cwd") or decode_claude_project_path(path.parent.name))
            if path_cwd == cwd:
                candidates.append(path)
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def claude_log_session_id(path: Path) -> str:
    if path.parent.name != "subagents":
        return path.stem
    meta = first_claude_jsonl_meta(path)
    return str(meta.get("sessionId") or path.stem)


def claude_session_log(session_id: str) -> Path | None:
    project_root = config.claude_projects_dir()
    if not project_root.exists():
        return None
    matches = list(project_root.rglob(f"{session_id}.jsonl"))
    if not matches:
        return None
    return max(matches, key=lambda path: path.stat().st_mtime)


def task_notification_tool_ids(obj: dict[str, Any]) -> list[str]:
    """Launch tool-use-ids of any background-agent completions this log record delivers.

    A finished background agent reports via a ``<task-notification>`` block, but that
    block reaches the session log in one of three shapes depending on whether the main
    agent was mid-turn when it arrived:

    * a plain user message — ``message.content`` is the notification string;
    * a ``queue-operation`` enqueue — the string sits in the top-level ``content``;
    * a ``queued_command`` attachment — the string sits in ``attachment.prompt``.

    Only the first carries a ``message``, so the earlier code (which read just
    ``message.content``) never saw a notice that was queued while the main agent was
    busy — the agent stayed in the running count and the UI kept showing "N 个 agent"
    long after the sub-agent had finished. We pull the notice text from whichever field
    carries it, and deliberately ignore assistant text and tool_results: those merely
    quote such blocks (e.g. when a tool reads this very source file) and would otherwise
    retire live agents by mistake.
    """
    carriers: list[str] = []
    message = obj.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        carriers.append(message["content"])
    if isinstance(obj.get("content"), str):
        carriers.append(obj["content"])
    attachment = obj.get("attachment")
    if isinstance(attachment, dict) and isinstance(attachment.get("prompt"), str):
        carriers.append(attachment["prompt"])
    ids: list[str] = []
    for text in carriers:
        if "<task-notification>" in text:
            ids.extend(re.findall(r"<tool-use-id>\s*([^<\s]+)", text))
    return ids


def claude_running_agents(session_id: str) -> int:
    """How many sub-agents are executing in this session right now.

    Sub-agents are `Agent`/`Task` tool_use calls, and the two kinds finish differently:

    * Synchronous calls block the main agent — the tool_result *is* the sub-agent's
      output, so the result coming back means that sub-agent finished and the main
      resumes. A live foreground fan-out is thus "spawned minus returned", and while
      it's non-empty the main is suspended.

    * Background agents (``run_in_background``) do NOT block the main: their tool_result
      is only a launch acknowledgement ("Async agent launched successfully"), the main
      keeps working, and the real completion arrives later as a ``<task-notification>``
      user message carrying the same tool-use-id and a terminal status. Treating that
      launch ack as the finish (the old behaviour) retired every background agent the
      instant it started, so a running background fan-out counted as zero and the UI
      hid it entirely.

    Count = running background agents + running foreground fan-out agents. The main
    Claude agent is deliberately not counted: a plain busy session reads as 0, and
    "main + one background agent" reads as 1. Only meaningful while the session is
    busy; a live fan-out's events all sit near the tail, so scanning the last slice is
    enough.
    """
    path = claude_session_log(session_id)
    if not path:
        return 0
    foreground: set[str] = set()   # sync Agent/Task spawned, no result yet (main blocked)
    background: set[str] = set()   # background agents launched, not yet task-notified
    for obj in tail_jsonl_objects(path, max_lines=500):
        # A background agent's completion (completed / failed / killed) arrives as a
        # <task-notification>; retire it by its launch tool-use-id regardless of which
        # record shape (user message / queue-operation / queued_command) carried it.
        for tool_use_id in task_notification_tool_ids(obj):
            background.discard(tool_use_id)
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "tool_use" and item.get("name") in ("Agent", "Task"):
                if item.get("id"):
                    foreground.add(str(item["id"]))
            elif item.get("type") == "tool_result" and item.get("tool_use_id") in foreground:
                tool_use_id = str(item["tool_use_id"])
                foreground.discard(tool_use_id)
                if "Async agent launched successfully" in extract_text(item.get("content")):
                    # Launch ack, not a finish: the agent runs on in the background and
                    # reports later via a task-notification.
                    background.add(tool_use_id)
    return len(background) + len(foreground)


def first_claude_user_prompt(path: Path) -> str:
    """First meaningful user prompt — the task that opened the session.

    Using the first prompt (instead of the latest) keeps the title stable and
    representative of what the session is actually about.
    """
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("type") != "user":
                    continue
                message = obj.get("message")
                if not isinstance(message, dict):
                    continue
                candidate = clean_title_text(message.get("content"))
                if is_meaningful_user_prompt(candidate):
                    return candidate
    except OSError:
        return ""
    return ""


def clean_title_text(value: Any) -> str:
    raw_text = extract_text(value)
    if not raw_text:
        return ""
    text = " ".join(raw_text.replace("\n", " ").split())
    if len(text) > 72:
        text = text[:69].rstrip() + "..."
    return text


def extract_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif item_type in ("image", "tool_result"):
                continue
            elif "content" in item:
                nested = extract_text(item.get("content"))
                if nested:
                    parts.append(nested)
        return " ".join(parts)
    if isinstance(value, dict):
        if value.get("type") == "tool_result":
            return ""
        if isinstance(value.get("text"), str):
            return value["text"]
        return extract_text(value.get("content"))
    return ""


def is_meaningful_user_prompt(text: str) -> bool:
    if not text:
        return False
    blocked_prefixes = (
        "<environment_context>",
        "<local-command-caveat>",
        "<command-name>",
        "<user_shell_command>",
        "<?xml",
    )
    if text.startswith(blocked_prefixes):
        return False
    blocked_fragments = (
        "'tool_use_id'",
        '"tool_use_id"',
        "tool_result",
        "Async agent launched successfully",
    )
    if any(fragment in text for fragment in blocked_fragments):
        return False
    if text.startswith("[Image") and len(text) < 120:
        return False
    return True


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


def claude_status(raw_status: str, pid: Any) -> str:
    if isinstance(pid, int) and pid > 0 and not pid_exists(pid):
        return "stale"
    if raw_status in ("busy", "running"):
        return "running"
    if raw_status in ("idle", "waiting"):
        return "needs_input"
    if raw_status in ("done", "complete", "completed"):
        return "done"
    if raw_status in ("error", "failed"):
        return "failed"
    return "unknown"


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return parse_epoch(value)
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed


def parse_epoch(value: Any) -> datetime | None:
    if not isinstance(value, (int, float)):
        return None
    if value > 10_000_000_000:
        value = value / 1000
    return datetime.fromtimestamp(value)


def is_active(updated: datetime) -> bool:
    return updated >= datetime.now() - timedelta(minutes=ACTIVE_MINUTES)


def relative_age(updated: datetime) -> str:
    seconds = max(0, int((datetime.now() - updated).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m ago"
    return f"{minutes // 60}h ago"


def project_name(cwd: str) -> str:
    if not cwd:
        return "unknown project"
    return Path(cwd).name or cwd


def decode_claude_project_path(name: str) -> str:
    if not name.startswith("-"):
        return name
    return "/" + name[1:].replace("-", "/")


def encode_claude_project_path(path: str) -> str:
    if not path.startswith("/"):
        return path.replace("/", "-")
    return "-" + path[1:].replace("/", "-")
