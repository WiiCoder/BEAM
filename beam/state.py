from __future__ import annotations

import json
import os
import socket
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config


TOOLS = ("claude", "codex", "opencode")
STATUSES = ("running", "done", "failed", "needs_input", "stale", "unknown")
STATUS_PRIORITY = {
    "failed": 0,
    "needs_input": 1,
    "running": 2,
    "stale": 3,
    "done": 4,
    "unknown": 5,
}


def state_path() -> Path:
    override = os.environ.get("BEAM_STATE")
    return Path(override).expanduser() if override else config.data_dir() / "state.json"


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def read_state(path: Path | None = None) -> dict[str, Any]:
    path = path or state_path()
    if not path.exists():
        return {"version": 1, "tasks": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"version": 1, "tasks": {}}
    if not isinstance(state, dict):
        return {"version": 1, "tasks": {}}
    if not isinstance(state.get("tasks"), dict):
        state["tasks"] = {}
    state.setdefault("version", 1)
    return state


def write_state(state: dict[str, Any], path: Path | None = None) -> None:
    path = path or state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(
        "w", delete=False, dir=str(path.parent), encoding="utf-8"
    ) as tmp:
        tmp.write(payload)
        tmp_path = Path(tmp.name)
    tmp_path.replace(path)


def make_task_id(tool: str, pid: int | None = None) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    return f"{tool}-{stamp}-{pid or os.getpid()}"


def start_task(tool: str, title: str, cwd: str | None = None, pid: int | None = None) -> str:
    if tool not in TOOLS:
        raise ValueError(f"Unsupported tool: {tool}")
    state = read_state()
    task_id = make_task_id(tool, pid)
    ts = now_iso()
    state["tasks"][task_id] = {
        "id": task_id,
        "tool": tool,
        "title": title,
        "cwd": cwd or os.getcwd(),
        "pid": pid or os.getpid(),
        "hostname": socket.gethostname(),
        "status": "running",
        "message": "started",
        "started_at": ts,
        "updated_at": ts,
    }
    write_state(state)
    return task_id


def update_task(task_id: str, status: str, message: str = "") -> None:
    if status not in STATUSES:
        raise ValueError(f"Unsupported status: {status}")
    state = read_state()
    task = state["tasks"].get(task_id)
    if not task:
        raise KeyError(task_id)
    task["status"] = status
    task["message"] = message
    task["updated_at"] = now_iso()
    write_state(state)


def clear_tasks(include_active: bool = False) -> int:
    state = read_state()
    before = len(state["tasks"])
    if include_active:
        state["tasks"] = {}
    else:
        state["tasks"] = {
            task_id: task
            for task_id, task in state["tasks"].items()
            if task.get("status") in ("running", "needs_input")
        }
    write_state(state)
    return before - len(state["tasks"])


def clear_demo_tasks() -> int:
    state = read_state()
    before = len(state["tasks"])
    state["tasks"] = {
        task_id: task
        for task_id, task in state["tasks"].items()
        if not task.get("demo") and not str(task_id).startswith(("claude-demo-", "codex-demo-", "opencode-demo-"))
    }
    write_state(state)
    return before - len(state["tasks"])


def prune_old_done(hours: int = 2) -> int:
    cutoff = datetime.now() - timedelta(hours=hours)
    state = read_state()
    kept = {}
    removed = 0
    for task_id, task in state["tasks"].items():
        if task.get("status") != "done":
            kept[task_id] = task
            continue
        try:
            updated = datetime.fromisoformat(str(task.get("updated_at")))
        except ValueError:
            kept[task_id] = task
            continue
        if updated < cutoff:
            removed += 1
        else:
            kept[task_id] = task
    state["tasks"] = kept
    write_state(state)
    return removed


def mark_stale_tasks() -> int:
    state = read_state()
    changed = 0
    hostname = socket.gethostname()
    for task in state["tasks"].values():
        if task.get("status") != "running":
            continue
        if task.get("hostname") not in (None, hostname):
            continue
        pid = task.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            continue
        if not pid_exists(pid):
            task["status"] = "stale"
            task["message"] = "process no longer exists"
            task["updated_at"] = now_iso()
            changed += 1
    if changed:
        write_state(state)
    return changed


def pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def grouped_tasks(tasks: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {tool: [] for tool in TOOLS}
    for task in tasks.values():
        tool = str(task.get("tool", "unknown"))
        groups.setdefault(tool, []).append(task)
    for group in groups.values():
        group.sort(
            key=lambda task: (
                STATUS_PRIORITY.get(str(task.get("status", "unknown")), 99),
                str(task.get("updated_at", "")),
                str(task.get("title", "")),
            )
        )
    return groups


def seed_demo_state() -> None:
    ts = now_iso()
    host = socket.gethostname()
    write_state(
        {
            "version": 1,
            "tasks": {
                "claude-demo-login": {
                    "id": "claude-demo-login",
                    "tool": "claude",
                    "title": "修复登录 bug",
                    "cwd": "/Users/noah/project-a",
                    "pid": 0,
                    "hostname": host,
                    "status": "running",
                    "message": "正在运行测试",
                    "started_at": ts,
                    "updated_at": ts,
                    "tokens": 47000,
                    "cost": 0.62,
                    "demo": True,
                },
                "claude-demo-payments": {
                    "id": "claude-demo-payments",
                    "tool": "claude",
                    "title": "重构支付模块",
                    "cwd": "/Users/noah/project-b",
                    "pid": 0,
                    "hostname": host,
                    "status": "done",
                    "message": "完成",
                    "started_at": ts,
                    "updated_at": ts,
                    "demo": True,
                },
                "codex-demo-types": {
                    "id": "codex-demo-types",
                    "tool": "codex",
                    "title": "修复 API 类型错误",
                    "cwd": "/Users/noah/backend",
                    "pid": 0,
                    "hostname": host,
                    "status": "failed",
                    "message": "pytest 失败",
                    "started_at": ts,
                    "updated_at": ts,
                    "tokens": 850,
                    "cost": 0.01,
                    "demo": True,
                },
                "opencode-demo-docs": {
                    "id": "opencode-demo-docs",
                    "tool": "opencode",
                    "title": "整理 README",
                    "cwd": "/Users/noah/docs",
                    "pid": 0,
                    "hostname": host,
                    "status": "needs_input",
                    "message": "等待确认标题",
                    "started_at": ts,
                    "updated_at": ts,
                    "demo": True,
                },
                # 父会话 + 两个被它通过 MCP 调起的 codex 子会话：演示嵌套展示效果。
                "claude-demo-search": {
                    "id": "claude-demo-search",
                    "tool": "claude",
                    "title": "实现全文搜索功能",
                    "cwd": "/Users/noah/project-a",
                    "pid": 0,
                    "hostname": host,
                    "status": "running",
                    "message": "已派发 codex 子任务并行处理",
                    "started_at": ts,
                    "updated_at": ts,
                    "tokens": 1532000,
                    "cost": 4.18,
                    "demo": True,
                },
                "codex-demo-search-review": {
                    "id": "codex-demo-search-review",
                    "tool": "codex",
                    "title": "审查搜索接口实现",
                    "cwd": "/Users/noah/project-a",
                    "pid": 0,
                    "hostname": host,
                    "status": "running",
                    "message": "MCP 调用 · 由「实现全文搜索功能」发起",
                    "started_at": ts,
                    "updated_at": ts,
                    "parent_id": "claude-demo-search",
                    "tokens": 1500,
                    "cost": 0.03,
                    "demo": True,
                },
                "codex-demo-search-tests": {
                    "id": "codex-demo-search-tests",
                    "tool": "codex",
                    "title": "生成搜索模块单元测试",
                    "cwd": "/Users/noah/project-a",
                    "pid": 0,
                    "hostname": host,
                    "status": "needs_input",
                    "message": "MCP 调用 · 等待确认测试用例范围",
                    "started_at": ts,
                    "updated_at": ts,
                    "parent_id": "claude-demo-search",
                    "tokens": 12000,
                    "cost": 0.21,
                    "demo": True,
                },
            },
        }
    )
