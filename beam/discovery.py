from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .discovery_codex import (
    active_codex_thread_by_cwd,
    codex_logs_db_paths,
    codex_rollout_path_is_safe,
    codex_state_db_paths,
    codex_status,
    codex_task_from_rollout,
    codex_task_from_thread,
    codex_thread_title,
    codex_turn_started_at,
    discover_codex,
    first_codex_user_prompt,
    infer_codex_status,
    latest_codex_resume_signals,
    latest_codex_thread_by_cwd,
    recent_codex_threads,
    unique_paths,
)
from .discovery_core import (
    ACTIVE_MINUTES,
    DISCOVERY_WINDOW_HOURS,
    MAX_PER_TOOL,
    NEW_CHAT_TITLE,
    clean_title_text,
    discovered_task,
    extract_text,
    first_jsonl_payload,
    is_active,
    is_meaningful_user_prompt,
    parse_epoch,
    parse_time,
    project_name,
    recent_files,
    relative_age,
    tail_jsonl_objects,
)
from .discovery_opencode import (
    dir_has_live_opencode,
    discover_opencode,
    opencode_inferred_status,
    opencode_status,
)
from .state import pid_exists
from .terminal import (
    ancestor_pids,
    cwd_for_pid,
    enrich_task_location,
    list_processes,
    process_location,
    process_parent_map,
)


__all__ = [
    "ACTIVE_MINUTES",
    "DISCOVERY_WINDOW_HOURS",
    "MAX_PER_TOOL",
    "NEW_CHAT_TITLE",
    "active_codex_thread_by_cwd",
    "claude_log_session_id",
    "claude_live_process",
    "claude_prompt_for_session",
    "claude_project_log_status",
    "claude_running_agents",
    "claude_session_log",
    "claude_status",
    "clean_title_text",
    "codex_logs_db_paths",
    "codex_rollout_path_is_safe",
    "codex_state_db_paths",
    "codex_status",
    "codex_task_from_rollout",
    "codex_task_from_thread",
    "codex_thread_title",
    "codex_turn_started_at",
    "decode_claude_project_path",
    "dir_has_live_opencode",
    "discover_claude",
    "discover_codex",
    "discover_opencode",
    "discover_tasks",
    "discovered_task",
    "encode_claude_project_path",
    "extract_text",
    "first_claude_jsonl_meta",
    "first_claude_user_prompt",
    "first_codex_user_prompt",
    "first_jsonl_payload",
    "infer_codex_status",
    "is_active",
    "is_meaningful_user_prompt",
    "latest_claude_project_log",
    "latest_codex_resume_signals",
    "latest_codex_thread_by_cwd",
    "link_subsessions",
    "opencode_inferred_status",
    "opencode_status",
    "parse_epoch",
    "parse_time",
    "project_name",
    "recent_codex_threads",
    "recent_files",
    "relative_age",
    "tail_jsonl_objects",
    "task_notification_tool_ids",
    "unique_paths",
]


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


def discover_claude() -> list[dict[str, Any]]:
    session_dir = config.claude_sessions_dir()
    tasks = []
    if session_dir.exists():
        for path in claude_status_files(session_dir)[:MAX_PER_TOOL]:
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
        live = claude_live_process(cwd)
        pid = live.get("pid") if isinstance(live.get("pid"), int) else 0
        status = claude_project_log_status(path, alive=bool(pid))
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
                pid=pid,
            )
        )
    return tasks


def claude_status_files(session_dir: Path) -> list[Path]:
    """Recent Claude status files, plus older ones whose recorded pid is still live."""
    paths = recent_files(session_dir, "*.json")
    seen = {str(path) for path in paths}
    for path in session_dir.glob("*.json"):
        text = str(path)
        if text in seen:
            continue
        if claude_status_file_has_live_pid(path):
            paths.append(path)
            seen.add(text)
    return sorted(paths, key=lambda path: path.stat().st_mtime, reverse=True)


def claude_status_file_has_live_pid(path: Path) -> bool:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    pid = obj.get("pid")
    return isinstance(pid, int) and pid > 0 and pid_exists(pid)


def claude_live_process(cwd: str) -> dict[str, Any]:
    if not cwd:
        return {}
    for proc in list_processes():
        if not is_claude_cli_process(str(proc.get("args") or "")):
            continue
        pid = proc["pid"]
        if cwd_for_pid(pid) != cwd:
            continue
        return process_location(pid)
    return {}


def is_claude_cli_process(args: str) -> bool:
    argv0 = args.split(None, 1)[0] if args else ""
    return Path(argv0).name == "claude"


def claude_project_log_status(path: Path, alive: bool) -> str:
    if not alive:
        return "stale"
    return infer_claude_project_log_status(tail_jsonl_objects(path, max_lines=200)) or "needs_input"


def infer_claude_project_log_status(events: list[dict[str, Any]]) -> str:
    for obj in reversed(events):
        record_type = obj.get("type")
        if record_type == "assistant":
            message = obj.get("message")
            if not isinstance(message, dict):
                continue
            if message.get("isApiErrorMessage") or obj.get("isApiErrorMessage"):
                return "failed"
            if message.get("stop_reason") == "end_turn":
                return "needs_input"
            return "running"
        if record_type != "user":
            continue
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if contains_claude_tool_result(content):
            return "running"
        candidate = clean_title_text(content)
        if is_meaningful_user_prompt(candidate):
            return "running"
        if candidate.startswith("<command-name>/clear") or candidate.startswith("<command-name>/new"):
            return "needs_input"
    return ""


def contains_claude_tool_result(value: Any) -> bool:
    if isinstance(value, list):
        return any(isinstance(item, dict) and item.get("type") == "tool_result" for item in value)
    return False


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


def decode_claude_project_path(name: str) -> str:
    if not name.startswith("-"):
        return name
    return "/" + name[1:].replace("-", "/")


def encode_claude_project_path(path: str) -> str:
    if not path.startswith("/"):
        return path.replace("/", "-")
    return "-" + path[1:].replace("/", "-")
