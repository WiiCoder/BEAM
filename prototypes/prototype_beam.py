#!/usr/bin/env python3
"""
PROTOTYPE - BEAM feasibility check.

This file is intentionally throwaway. It answers one question:
Can a small Python/Tkinter GUI watch a task-instance state file and show
multiple Claude/Codex/OpenCode tasks at the same time?
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any


STATE_PATH = Path(__file__).with_name(".prototype-beam-state.json")
TOOLS = ("claude", "codex", "opencode")
STATUS_PRIORITY = {
    "failed": 0,
    "needs_input": 1,
    "running": 2,
    "stale": 3,
    "done": 4,
    "unknown": 5,
}
STATUS_LABEL = {
    "running": "运行中",
    "done": "完成",
    "failed": "失败",
    "needs_input": "需要输入",
    "stale": "已失联",
    "unknown": "未知",
}
STATUS_COLOR = {
    "running": "#f0b429",
    "done": "#2f9e44",
    "failed": "#e03131",
    "needs_input": "#e03131",
    "stale": "#f76707",
    "unknown": "#868e96",
}


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def read_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"tasks": {}}
    try:
        state = json.loads(STATE_PATH.read_text())
    except json.JSONDecodeError:
        return {"tasks": {}}
    if not isinstance(state, dict):
        return {"tasks": {}}
    tasks = state.get("tasks")
    if not isinstance(tasks, dict):
        state["tasks"] = {}
    return state


def write_state(state: dict[str, Any]) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def make_task_id(tool: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{tool}-{stamp}-{os.getpid()}"


def start_task(tool: str, title: str, cwd: str | None = None) -> str:
    state = read_state()
    task_id = make_task_id(tool)
    ts = now_iso()
    state["tasks"][task_id] = {
        "id": task_id,
        "tool": tool,
        "title": title,
        "cwd": cwd or os.getcwd(),
        "pid": os.getpid(),
        "status": "running",
        "message": "开始执行",
        "started_at": ts,
        "updated_at": ts,
    }
    write_state(state)
    return task_id


def update_task(task_id: str, status: str, message: str) -> None:
    state = read_state()
    task = state["tasks"].get(task_id)
    if not task:
        raise SystemExit(f"Unknown task id: {task_id}")
    task["status"] = status
    task["message"] = message
    task["updated_at"] = now_iso()
    write_state(state)


def seed_demo_state() -> None:
    ts = now_iso()
    tasks = {
        "claude-demo-login": {
            "id": "claude-demo-login",
            "tool": "claude",
            "title": "修复登录 bug",
            "cwd": "/Users/noah/project-a",
            "pid": 12345,
            "status": "running",
            "message": "正在运行测试",
            "started_at": ts,
            "updated_at": ts,
        },
        "claude-demo-payments": {
            "id": "claude-demo-payments",
            "tool": "claude",
            "title": "重构支付模块",
            "cwd": "/Users/noah/project-b",
            "pid": 12388,
            "status": "done",
            "message": "完成",
            "started_at": ts,
            "updated_at": ts,
        },
        "codex-demo-types": {
            "id": "codex-demo-types",
            "tool": "codex",
            "title": "修复 API 类型错误",
            "cwd": "/Users/noah/backend",
            "pid": 12400,
            "status": "failed",
            "message": "pytest 失败",
            "started_at": ts,
            "updated_at": ts,
        },
        "opencode-demo-docs": {
            "id": "opencode-demo-docs",
            "tool": "opencode",
            "title": "整理 README",
            "cwd": "/Users/noah/docs",
            "pid": 12410,
            "status": "needs_input",
            "message": "等待确认标题",
            "started_at": ts,
            "updated_at": ts,
        },
    }
    write_state({"tasks": tasks})


def group_tasks(tasks: dict[str, dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {tool: [] for tool in TOOLS}
    for task in tasks.values():
        tool = str(task.get("tool", "unknown"))
        groups.setdefault(tool, []).append(task)
    for grouped in groups.values():
        grouped.sort(
            key=lambda task: (
                STATUS_PRIORITY.get(str(task.get("status", "unknown")), 99),
                str(task.get("updated_at", "")),
            )
        )
    return groups


def compact_path(path: str) -> str:
    name = Path(path).name
    return name or path


def run_gui(auto_close_ms: int | None = None) -> None:
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("BEAM Prototype")
    root.geometry("560x420")
    root.minsize(420, 300)
    root.configure(bg="#f6f3ee")

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TFrame", background="#f6f3ee")
    style.configure("Header.TLabel", background="#f6f3ee", foreground="#1f2933", font=("Helvetica", 17, "bold"))
    style.configure("Subtle.TLabel", background="#f6f3ee", foreground="#6b7280", font=("Helvetica", 11))
    style.configure("Tool.TLabel", background="#ebe6dc", foreground="#1f2933", font=("Helvetica", 12, "bold"))
    style.configure("Task.TFrame", background="#fffdfa", relief="flat")
    style.configure("TaskTitle.TLabel", background="#fffdfa", foreground="#111827", font=("Helvetica", 12, "bold"))
    style.configure("TaskMeta.TLabel", background="#fffdfa", foreground="#6b7280", font=("Helvetica", 10))
    style.configure("TButton", padding=(10, 6))

    header = ttk.Frame(root, padding=(16, 14, 16, 8))
    header.pack(fill="x")
    ttk.Label(header, text="BEAM", style="Header.TLabel").pack(anchor="w")
    ttk.Label(header, text=f"Prototype state: {STATE_PATH.name}", style="Subtle.TLabel").pack(anchor="w", pady=(2, 0))

    controls = ttk.Frame(root, padding=(16, 0, 16, 8))
    controls.pack(fill="x")
    ttk.Button(controls, text="Demo 数据", command=lambda: (seed_demo_state(), render())).pack(side="left")
    ttk.Button(controls, text="清空", command=lambda: (write_state({"tasks": {}}), render())).pack(side="left", padx=(8, 0))

    canvas = tk.Canvas(root, bg="#f6f3ee", highlightthickness=0)
    scrollbar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
    scroll_frame = ttk.Frame(canvas)
    scroll_frame.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
    window_id = canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
    canvas.configure(yscrollcommand=scrollbar.set)
    canvas.pack(side="left", fill="both", expand=True, padx=(16, 0), pady=(0, 16))
    scrollbar.pack(side="right", fill="y", padx=(0, 16), pady=(0, 16))
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window_id, width=event.width))

    def render() -> None:
        for child in scroll_frame.winfo_children():
            child.destroy()

        state = read_state()
        groups = group_tasks(state["tasks"])
        for tool, tasks in groups.items():
            section = ttk.Frame(scroll_frame)
            section.pack(fill="x", pady=(0, 10))
            heading = ttk.Label(section, text=tool_display_name(tool), style="Tool.TLabel", padding=(10, 6))
            heading.pack(fill="x")
            if not tasks:
                empty = ttk.Label(section, text="暂无任务", style="Subtle.TLabel", padding=(12, 8))
                empty.pack(fill="x")
                continue
            for task in tasks:
                task_row(section, task)

        root.after(1000, render)

    def task_row(parent: ttk.Frame, task: dict[str, Any]) -> None:
        status = str(task.get("status", "unknown"))
        row = ttk.Frame(parent, style="Task.TFrame", padding=(10, 8))
        row.pack(fill="x", pady=(3, 0))

        dot = tk.Label(row, text="●", fg=STATUS_COLOR.get(status, STATUS_COLOR["unknown"]), bg="#fffdfa", font=("Helvetica", 15))
        dot.grid(row=0, column=0, rowspan=2, sticky="n", padx=(0, 8))

        title = str(task.get("title") or task.get("id") or "Untitled task")
        ttk.Label(row, text=title, style="TaskTitle.TLabel").grid(row=0, column=1, sticky="w")

        cwd = compact_path(str(task.get("cwd", "")))
        label = STATUS_LABEL.get(status, status)
        message = str(task.get("message", ""))
        ttk.Label(row, text=f"{cwd} · {label} · {message}", style="TaskMeta.TLabel").grid(row=1, column=1, sticky="w", pady=(2, 0))
        row.columnconfigure(1, weight=1)

    def tool_display_name(tool: str) -> str:
        return {
            "claude": "Claude Code",
            "codex": "Codex",
            "opencode": "OpenCode",
        }.get(tool, tool)

    render()
    if auto_close_ms is not None:
        root.after(auto_close_ms, root.destroy)
    root.mainloop()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PROTOTYPE BEAM GUI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("gui", help="Open the Tkinter GUI")
    sub.add_parser("demo", help="Write demo tasks, then open the GUI")
    sub.add_parser("smoke", help="Write demo tasks, open the GUI briefly, then close")
    sub.add_parser("clear", help="Clear prototype state")

    start = sub.add_parser("start", help="Start a task and print its task id")
    start.add_argument("tool", choices=TOOLS)
    start.add_argument("title")
    start.add_argument("--cwd")

    update = sub.add_parser("update", help="Update a task status")
    update.add_argument("task_id")
    update.add_argument("status", choices=tuple(STATUS_PRIORITY))
    update.add_argument("message", nargs="?", default="")

    finish = sub.add_parser("finish", help="Finish a task")
    finish.add_argument("task_id")
    finish.add_argument("status", choices=("done", "failed"))
    finish.add_argument("message", nargs="?", default="")

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "gui":
        run_gui()
    elif args.command == "demo":
        seed_demo_state()
        run_gui()
    elif args.command == "smoke":
        seed_demo_state()
        run_gui(auto_close_ms=1200)
    elif args.command == "clear":
        write_state({"tasks": {}})
    elif args.command == "start":
        print(start_task(args.tool, args.title, args.cwd))
    elif args.command == "update":
        update_task(args.task_id, args.status, args.message)
    elif args.command == "finish":
        update_task(args.task_id, args.status, args.message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
