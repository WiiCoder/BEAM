from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Sequence

from . import __version__
from .discovery import discover_tasks
from .state import (
    STATUSES,
    TOOLS,
    clear_demo_tasks,
    clear_tasks,
    mark_stale_tasks,
    prune_old_done,
    read_state,
    seed_demo_state,
    start_task,
    state_path,
    update_task,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beam", description="Track local agent task status.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="Start a task and print its task id")
    start.add_argument("tool", choices=TOOLS)
    start.add_argument("title")
    start.add_argument("--cwd")
    start.add_argument("--pid", type=int)

    update = sub.add_parser("update", help="Update a task status")
    update.add_argument("task_id")
    update.add_argument("status", choices=STATUSES)
    update.add_argument("message", nargs="?", default="")

    finish = sub.add_parser("finish", help="Finish a task")
    finish.add_argument("task_id")
    finish.add_argument("status", choices=("done", "failed"))
    finish.add_argument("message", nargs="?", default="")

    watch = sub.add_parser("watch", help="Run a command and track it as a task")
    watch.add_argument("tool", choices=TOOLS)
    watch.add_argument("title")
    watch.add_argument("cmd", nargs=argparse.REMAINDER)

    sub.add_parser("list", help="Print current state as JSON")
    sub.add_parser("discover", help="Print sessions discovered from agent session stores")
    sub.add_parser("demo", help="Write demo tasks")

    clear = sub.add_parser("clear", help="Clear completed tasks, or all tasks with --all")
    clear.add_argument("--all", action="store_true")
    clear.add_argument("--demo", action="store_true")

    prune = sub.add_parser("prune", help="Remove old done tasks")
    prune.add_argument("--hours", type=int, default=2)

    sub.add_parser("stale", help="Mark dead running processes as stale")
    sub.add_parser("path", help="Print state file path")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "start":
            print(start_task(args.tool, args.title, args.cwd, args.pid))
            return 0
        if args.command == "update":
            update_task(args.task_id, args.status, args.message)
            return 0
        if args.command == "finish":
            update_task(args.task_id, args.status, args.message)
            return 0
        if args.command == "watch":
            return watch_command(args.tool, args.title, args.cmd)
        if args.command == "list":
            mark_stale_tasks()
            print(json.dumps(read_state(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "discover":
            print(json.dumps({"version": 1, "tasks": discover_tasks()}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "demo":
            seed_demo_state()
            print(state_path())
            return 0
        if args.command == "clear":
            if args.demo:
                print(clear_demo_tasks())
            else:
                print(clear_tasks(include_active=args.all))
            return 0
        if args.command == "prune":
            print(prune_old_done(args.hours))
            return 0
        if args.command == "stale":
            print(mark_stale_tasks())
            return 0
        if args.command == "path":
            print(state_path())
            return 0
    except (KeyError, ValueError) as exc:
        print(f"beam: {exc}", file=sys.stderr)
        return 2
    return 2


def watch_command(tool: str, title: str, cmd: list[str]) -> int:
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("beam watch requires a command after --", file=sys.stderr)
        return 2

    task_id = start_task(tool, title, os.getcwd(), os.getpid())
    update_task(task_id, "running", "running command")
    try:
        result = subprocess.run(cmd)
    except KeyboardInterrupt:
        update_task(task_id, "needs_input", "interrupted")
        raise
    except FileNotFoundError:
        update_task(task_id, "failed", f"command not found: {cmd[0]}")
        return 127

    if result.returncode == 0:
        update_task(task_id, "done", "completed")
    else:
        update_task(task_id, "failed", f"exit code {result.returncode}")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
