from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config
from .discovery_core import (
    DISCOVERY_WINDOW_HOURS,
    MAX_PER_TOOL,
    NEW_CHAT_TITLE,
    clean_title_text,
    discovered_task,
    first_jsonl_payload,
    is_meaningful_user_prompt,
    parse_epoch,
    parse_time,
    recent_files,
    tail_jsonl_objects,
)
from .terminal import codex_live_pids_by_cwd, session_holder_pids

PLAN_STATUSES = {"pending", "in_progress", "completed"}


def discover_codex(now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now()
    root = config.codex_sessions_dir()
    files = recent_files(root, "*.jsonl")[:MAX_PER_TOOL] if root.exists() else []
    resume_signals = latest_codex_resume_signals()
    threads = recent_codex_threads(set(resume_signals), now=now)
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
        task = codex_task_from_thread(row, holders, live_pids_by_cwd, active_thread_by_cwd, now=now)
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
    task = discovered_task(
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
    plan = codex_plan_metadata(events)
    if plan:
        task["plan"] = plan
    if status == "running":
        task.update(codex_background_terminal_metadata(events))
    return task


def codex_task_from_thread(
    row: dict[str, Any],
    holders: dict[str, int],
    live_pids_by_cwd: dict[str, int],
    active_thread_by_cwd: dict[str, dict[str, Any]],
    now: datetime | None = None,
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
    updated = updated or now or datetime.now()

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
    task = discovered_task(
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
    plan = codex_plan_metadata(events)
    if plan:
        task["plan"] = plan
    if status == "running":
        task.update(codex_background_terminal_metadata(events))
    return task


def recent_codex_threads(
    extra_ids: set[str] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    now = now or datetime.now()
    cutoff_ms = int((now - timedelta(hours=DISCOVERY_WINDOW_HOURS)).timestamp() * 1000)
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


def codex_background_terminal_metadata(events: list[dict[str, Any]]) -> dict[str, Any]:
    terminal = codex_background_terminal(events)
    return {"background_terminal": terminal} if terminal else {}


def codex_background_terminal(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the newest still-running Codex background terminal, if any.

    Codex writes long-running shell commands as an ``exec_command`` call whose output
    says ``Process running with session ID N``. Later ``write_stdin`` polls for that
    same session ID until an output says ``Process exited``.
    """
    exec_calls: dict[str, dict[str, Any]] = {}
    stdin_sessions: dict[str, int] = {}
    active: dict[int, dict[str, Any]] = {}

    for obj in events:
        if obj.get("type") != "response_item":
            continue
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue

        payload_type = payload.get("type")
        if payload_type == "function_call":
            name = str(payload.get("name") or "")
            call_id = str(payload.get("call_id") or "")
            args = parse_codex_tool_args(payload.get("arguments"))
            if not call_id:
                continue
            if name == "exec_command":
                cmd = clean_terminal_command(args.get("cmd"))
                if cmd:
                    exec_calls[call_id] = {"cmd": cmd}
            elif name == "write_stdin":
                session_id = parse_background_session_id(args.get("session_id"))
                if session_id:
                    stdin_sessions[call_id] = session_id
            continue

        if payload_type != "function_call_output":
            continue

        call_id = str(payload.get("call_id") or "")
        output = str(payload.get("output") or "")
        if call_id in exec_calls:
            session_id = background_session_from_output(output)
            if session_id:
                active[session_id] = {**exec_calls[call_id], "session_id": session_id}
            continue

        session_id = stdin_sessions.get(call_id)
        if not session_id:
            continue
        if background_process_exited(output):
            active.pop(session_id, None)
        elif background_session_from_output(output):
            info = active.pop(session_id, {"cmd": "", "session_id": session_id})
            info["session_id"] = session_id
            active[session_id] = info

    if not active:
        return None
    newest_session_id = next(reversed(active))
    terminal = dict(active[newest_session_id])
    terminal["count"] = len(active)
    return terminal


def parse_codex_tool_args(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def codex_plan_metadata(events: list[dict[str, Any]]) -> dict[str, Any]:
    for obj in reversed(events):
        if obj.get("type") != "response_item":
            continue
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("type") != "function_call" or payload.get("name") != "update_plan":
            continue
        args = parse_codex_tool_args(payload.get("arguments"))
        plan = args.get("plan")
        if not isinstance(plan, list):
            continue
        items = codex_plan_items(plan)
        if not items:
            continue
        completed = sum(1 for item in items if item["status"] == "completed")
        open_count = len(items) - completed
        metadata: dict[str, Any] = {
            "items": items,
            "open": open_count,
            "completed": completed,
            "total": len(items),
        }
        explanation = clean_plan_text(args.get("explanation"), limit=180)
        if explanation:
            metadata["explanation"] = explanation
        return metadata
    return {}


def codex_plan_items(plan: list[Any]) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for raw in plan:
        if not isinstance(raw, dict):
            continue
        step = clean_plan_text(raw.get("step"), limit=180)
        if not step:
            continue
        status = str(raw.get("status") or "pending")
        if status not in PLAN_STATUSES:
            status = "pending"
        items.append({"step": step, "status": status})
    return items


def clean_plan_text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").replace("\n", " ").split())
    if len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def parse_background_session_id(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def background_session_from_output(output: str) -> int:
    match = re.search(r"Process running with session ID (\d+)", output)
    return int(match.group(1)) if match else 0


def background_process_exited(output: str) -> bool:
    return "Process exited with code " in output or "Process exited with signal " in output


def clean_terminal_command(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return " ".join(text.split())
