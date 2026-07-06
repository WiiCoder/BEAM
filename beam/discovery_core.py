from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


DISCOVERY_WINDOW_HOURS = int(os.environ.get("BEAM_DISCOVERY_HOURS", "24"))
ACTIVE_MINUTES = int(os.environ.get("BEAM_ACTIVE_MINUTES", "20"))
MAX_PER_TOOL = int(os.environ.get("BEAM_MAX_DISCOVERED", "8"))
NEW_CHAT_TITLE = "New Chat"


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
        "<local-command-stdout>",
        "<local-command-stderr>",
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
