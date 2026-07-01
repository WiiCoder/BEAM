from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import config
from .discovery import discover_claude, discover_codex, discover_opencode, link_subsessions
from .state import mark_stale_tasks, read_state, seed_demo_state, state_path, write_state
from .terminal import (
    available_terminals,
    ensure_user_path,
    enrich_task_location,
    focus_task_terminal,
    open_in_finder,
    open_in_terminal,
    open_in_vscode,
    run_in_terminal,
)
from . import usage as usage_stats

import shlex


# Terminal-location cache, keyed by session id. A session's terminal can't change
# while it's alive — it's never reopened in a different terminal before it ends — so
# once we resolve one we freeze it for good and never re-probe. Sessions still
# unresolved are retried on a short interval until a terminal is found. Caching by
# session id (not pid/cwd) keeps a result stable even if the holder pid shifts.
_LOC_CACHE: dict[str, dict[str, Any]] = {}        # session id -> {terminal_app, tty} (frozen)
_LOC_RETRY: dict[str, float] = {}                 # session id -> next retry time (unresolved)
_LOC_RETRY_TTL = 8.0
_LOC_LOCK = threading.Lock()
_LOC_INFLIGHT: set[str] = set()


def _loc_key(task: dict[str, Any]) -> str:
    return str(task.get("id") or "")


def cached_location(task: dict[str, Any]) -> dict[str, Any]:
    """Return the session's terminal location, never blocking on ps/lsof.

    A cold lookup runs ~10 subprocesses (ps walk + lsof) and can take seconds in
    aggregate — that was the whole first-screen "连接中" delay. So a miss kicks off a
    background probe and returns {} immediately; a later refresh picks up the label.
    Once resolved, the result is frozen for the session's lifetime.
    """
    key = _loc_key(task)
    resolved = _LOC_CACHE.get(key)
    if resolved is not None:
        return resolved
    now = time.time()
    if _LOC_RETRY.get(key, 0.0) > now:
        return {}
    _LOC_RETRY[key] = now + _LOC_RETRY_TTL
    _schedule_location(key, dict(task))
    return {}


def _schedule_location(key: str, task: dict[str, Any]) -> None:
    with _LOC_LOCK:
        if key in _LOC_INFLIGHT:
            return
        _LOC_INFLIGHT.add(key)

    def worker() -> None:
        info: dict[str, Any] = {}
        try:
            enriched = enrich_task_location(task)
            info = {k: enriched[k] for k in ("tty", "terminal_app") if enriched.get(k)}
        except Exception:
            info = {}
        finally:
            # Freeze only a positive result; leave unresolved sessions to retry.
            if info.get("terminal_app") or info.get("tty"):
                _LOC_CACHE[key] = info
            with _LOC_LOCK:
                _LOC_INFLIGHT.discard(key)

    threading.Thread(target=worker, daemon=True).start()


STATUS_LABEL = {
    "running": "运行中",
    "done": "会话结束",
    "failed": "失败",
    "needs_input": "等待输入",
    "stale": "会话结束",
    "unknown": "未知",
}
STATUS_KIND = {
    "running": "busy",
    "done": "done",
    "failed": "fail",
    "needs_input": "idle",
    "stale": "done",
    "unknown": "done",
}
TOOL_META = {
    "claude": {
        "name": "Claude Code",
        "abbr": "C",
        "color": "#d97757",
        "source": "Claude session",
    },
    "codex": {
        "name": "Codex",
        "abbr": "X",
        "color": "#10a37f",
        "source": "Codex session file",
    },
    "opencode": {
        "name": "OpenCode",
        "abbr": "O",
        "color": "#6366f1",
        "source": "OpenCode database",
    },
}


def compact_path(path: str) -> str:
    if not path:
        return "unknown"
    name = Path(path).name
    return name or path


def semantic_status(status: Any) -> str:
    return STATUS_KIND.get(str(status), "done")


def timestamp_value(value: Any) -> float:
    if not value:
        return 0
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def _task_cwd(task: dict[str, Any]) -> str:
    return str(task.get("cwd") or task.get("process_cwd") or "")


def _task_terminal(task: dict[str, Any]) -> str:
    """The session's last-used terminal app, or "" to fall back to the default."""
    return str(task.get("terminal_app") or "")


def _session_id(task: dict[str, Any]) -> str:
    """Pull the real session id out of a discovered task id (session:<tool>:<id>)."""
    task_id = str(task.get("id") or "")
    if task_id.startswith("session:"):
        parts = task_id.split(":", 2)
        if len(parts) == 3:
            return parts[2]
    return ""


# Flags that skip the tool's permission/approval prompts ("open permission" launch).
# opencode only documents --dangerously-skip-permissions under `opencode run`; the TUI
# accepts it without error, so we pass it best-effort.
SKIP_PERMISSION_FLAG = {
    "claude": "--dangerously-skip-permissions",
    "codex": "--yolo",
    "opencode": "--dangerously-skip-permissions",
}


def _fresh_command(tool: str, skip_perms: bool = False) -> str:
    base = {"claude": "claude", "codex": "codex", "opencode": "opencode"}.get(tool, "")
    if not base or not skip_perms:
        return base
    flag = SKIP_PERMISSION_FLAG.get(tool, "")
    return f"{base} {flag}".strip() if flag else base


def _resume_command(tool: str, session_id: str, skip_perms: bool = False) -> str:
    sid = shlex.quote(session_id) if session_id else ""
    if tool == "claude":
        cmd = f"claude --resume {sid}" if sid else "claude --continue"
    elif tool == "codex":
        cmd = f"codex resume {sid}" if sid else "codex resume --last"
    elif tool == "opencode":
        # opencode has no direct CLI resume-by-id; open it in the project to pick.
        cmd = "opencode"
    else:
        return ""
    flag = SKIP_PERMISSION_FLAG.get(tool, "") if skip_perms else ""
    return f"{cmd} {flag}".strip() if flag else cmd


class BeamApi:
    # Discovery (lsof / ps / log scans) costs ~150ms+; running it inside the JS-facing
    # snapshot() coupled that work to the 2.5s UI poll and made the panel feel janky.
    # A daemon thread refreshes the snapshot in the background and snapshot() just
    # hands back the latest cached result, so the poll itself is effectively free.
    _REFRESH_INTERVAL = 2.5

    def __init__(self) -> None:
        self._snap_cache: dict[str, Any] | None = None
        self._refresher_started = False
        self._window: Any = None  # set by run() so the folder picker can attach
        # session id -> epoch ms the current "running" response started. Lets the GUI
        # show a live timer next to a running session. Cleared when it stops running.
        self._running_since: dict[str, float] = {}
        # Bumped on every alias change. The background refresher snapshots this before a
        # build and only publishes if it's unchanged afterward, so a build that began
        # before a rename can't clobber the fresh post-rename cache with stale aliases.
        self._alias_gen = 0

    def snapshot(self) -> dict[str, Any]:
        self._start_refresher()
        cached = self._snap_cache
        if cached is None:
            # First call: compute once inline so the first paint isn't empty.
            cached = self._build_snapshot()
            self._snap_cache = cached
        return cached

    def _start_refresher(self) -> None:
        if self._refresher_started:
            return
        self._refresher_started = True

        def loop() -> None:
            while True:
                try:
                    gen = self._alias_gen
                    snap = self._build_snapshot()
                    # Skip publishing if a rename landed mid-build: its inline patch holds
                    # the fresh aliases and this build would only overwrite them with old.
                    if gen == self._alias_gen:
                        self._snap_cache = snap
                except Exception:
                    pass
                time.sleep(self._REFRESH_INTERVAL)

        threading.Thread(target=loop, daemon=True).start()

    def _build_snapshot(self) -> dict[str, Any]:
        tasks = self.current_tasks()
        rows = [self.ui_task(task_id, task) for task_id, task in tasks.items()]
        rows.sort(key=lambda row: (row["order"], -row["updatedTs"], row["title"]))
        # Forget timers for sessions that vanished entirely (a still-present session that
        # merely stopped running is already cleared inside ui_task).
        live_ids = {row["id"] for row in rows}
        self._running_since = {k: v for k, v in self._running_since.items() if k in live_ids}
        # Per-session token totals (joined by task id). Built from the same cached
        # records as the 统计 view, so this adds little cost to the 2.5s refresh.
        try:
            sess_usage = usage_stats.session_usage()
        except Exception:
            sess_usage = {}
        for row in rows:
            u = sess_usage.get(row["id"])
            # Real sessions get their aggregated usage; rows without a usage match keep
            # whatever ui_task carried over (lets demo/state tasks declare their own).
            if u:
                # Card shows the current context-window size (matches Claude Code's
                # meter); the cumulative throughput stays available for the hover.
                row["tokens"] = u["context"]
                row["tokensTotal"] = u["tokens"]
                row["cost"] = u["cost"]
        counts = {"idle": 0, "busy": 0, "done": 0, "fail": 0}
        projects: dict[str, str] = {}
        for row in rows:
            counts[row["state"]] += 1
            if row["project"] not in projects and row["projectPath"]:
                projects[row["project"]] = row["projectPath"]
        return {
            "statePath": str(state_path()),
            "updatedAt": datetime.now().strftime("%H:%M:%S"),
            "tools": TOOL_META,
            "projects": projects,
            "counts": counts,
            "tasks": rows,
        }

    def usage_snapshot(self) -> dict[str, Any]:
        """Token usage / cost statistics for the 统计 view (real session-log data)."""
        try:
            return usage_stats.usage_snapshot()
        except Exception as exc:  # never let stats crash the panel
            return {"error": str(exc), "ranges": {}, "log": [], "pricing": {}}

    def usage_range(self, start_ms: Any, end_ms: Any) -> dict[str, Any]:
        """Aggregate a custom [start_ms, end_ms) span for the 自定义 date picker."""
        try:
            return usage_stats.usage_range(int(start_ms), int(end_ms))
        except Exception as exc:
            return {
                "error": str(exc),
                "totals": {}, "series": [], "providers": [], "models": [], "log": [],
            }

    def save_pricing(self, rules: Any) -> dict[str, Any]:
        try:
            return usage_stats.save_pricing(rules)
        except Exception as exc:
            return {"saved": 0, "message": f"保存失败：{exc}"}

    # —— 设置 view: read directories + default terminal ——
    def get_settings(self) -> dict[str, Any]:
        """Current config plus defaults and the installed-terminal list for the UI."""
        return {
            "config": config.load_config(),
            "defaults": dict(config.DEFAULTS),
            "terminals": available_terminals(),
        }

    def save_settings(self, settings: Any) -> dict[str, Any]:
        """Persist the 设置 form; changes apply on the next 2.5s refresh, no restart."""
        try:
            saved = config.save_config(settings if isinstance(settings, dict) else {})
            return {"ok": True, "config": saved, "message": "设置已保存"}
        except Exception as exc:
            return {"ok": False, "message": f"保存失败：{exc}"}

    def pick_directory(self, initial: Any = "") -> dict[str, str]:
        """Open a native folder picker and return the chosen path ("" if cancelled)."""
        window = self._window
        if window is None:
            return {"path": ""}
        try:
            import webview

            start = str(initial or "") or str(Path.home())
            result = window.create_file_dialog(webview.FOLDER_DIALOG, directory=start, allow_multiple=False)
        except Exception:
            result = None
        if not result:
            return {"path": ""}
        path = result[0] if isinstance(result, (list, tuple)) else str(result)
        return {"path": str(path)}

    def clear_finished(self) -> dict[str, Any]:
        state = read_state()
        before = len(state["tasks"])
        state["tasks"] = {
            task_id: task
            for task_id, task in state["tasks"].items()
            if task.get("status") not in ("done", "stale", "unknown")
        }
        write_state(state)
        removed = before - len(state["tasks"])
        return {"removed": removed, "message": f"已清除 {removed} 条已结束状态记录"}

    def focus_task(self, task_id: str) -> dict[str, str]:
        task = self.current_tasks().get(task_id)
        if not task:
            return {"message": "会话已不在当前列表中"}
        return {"message": focus_task_terminal(task)}

    # —— right-click: project (first-level group) actions ——
    def open_project_finder(self, path: str) -> dict[str, str]:
        return {"message": open_in_finder(str(path or ""))}

    def open_project_vscode(self, path: str) -> dict[str, str]:
        return {"message": open_in_vscode(str(path or ""))}

    def open_project_terminal(self, path: str) -> dict[str, str]:
        return {"message": open_in_terminal(str(path or ""))}

    def rename_project(self, path: str, name: str) -> dict[str, Any]:
        """Set/clear a project group's display alias (keyed by its full path).

        An empty name (or one equal to the folder's real name) clears the alias.
        Patches the cached snapshot in place so the change shows on the very next
        ``snapshot()`` call without waiting for the 2.5s refresher, and bumps
        ``_alias_gen`` so an in-flight background build can't overwrite it with
        pre-rename data. Patching (not a full rebuild) keeps this off the ~150ms
        discovery path and avoids a second concurrent ``_build_snapshot``.
        """
        try:
            path = str(path or "")
            config.set_project_alias(path, str(name or ""))
            self._alias_gen += 1
            cache = self._snap_cache
            if isinstance(cache, dict) and isinstance(cache.get("tasks"), list):
                new_project = config.project_alias(path) or compact_path(path)
                # Copy rows before mutating so a concurrent snapshot() serialization
                # never sees a half-updated dict; swap the cache reference atomically.
                tasks = [dict(row) for row in cache["tasks"]]
                for row in tasks:
                    if row.get("projectPath") == path:
                        row["project"] = new_project
                projects: dict[str, str] = {}
                for row in tasks:
                    proj = row.get("project")
                    if proj and row.get("projectPath") and proj not in projects:
                        projects[proj] = row["projectPath"]
                self._snap_cache = {**cache, "tasks": tasks, "projects": projects}
            label = str(name or "").strip()
            if label and label != Path(path).name:
                return {"ok": True, "message": f"已重命名为「{label}」"}
            return {"ok": True, "message": "已恢复文件夹名"}
        except Exception as exc:
            return {"ok": False, "message": f"重命名失败：{exc}"}

    # —— right-click: project (first-level group) — new session ——
    def new_session(self, path: str, tool: str, skip_perms: bool = False) -> dict[str, str]:
        """Start a fresh session of `tool` in the project directory `path`.

        skip_perms=True adds the tool's open-permission flag (claude
        --dangerously-skip-permissions / codex --yolo / opencode
        --dangerously-skip-permissions).
        """
        tool = str(tool or "")
        command = _fresh_command(tool, bool(skip_perms))
        if not command:
            return {"message": f"暂不支持新建 {tool or '该'} 会话"}
        tag = "（权限）" if skip_perms else ""
        msg = run_in_terminal("", str(path or ""), command)
        return {"message": f"{msg}：已新建 {tool}{tag} 会话"}

    # —— right-click: session (card) actions ——
    def resume_task(self, task_id: str, skip_perms: bool = False) -> dict[str, str]:
        """Resume the session (by id) in its last-used terminal.

        skip_perms=True appends the tool's open-permission flag.
        """
        task = self.current_tasks().get(task_id)
        if not task:
            return {"message": "会话已不在当前列表中"}
        tool = str(task.get("tool") or "")
        command = _resume_command(tool, _session_id(task), bool(skip_perms))
        if not command:
            return {"message": f"暂不支持恢复 {tool or '该'} 会话"}
        tag = "（权限）" if skip_perms else ""
        msg = run_in_terminal(_task_terminal(task), _task_cwd(task), command)
        return {"message": f"{msg}：已恢复{tag}会话"}

    def open_task_terminal(self, task_id: str) -> dict[str, str]:
        """Focus the session's live terminal if we can find it; else open a fresh one."""
        task = self.current_tasks().get(task_id)
        if not task:
            return {"message": "会话已不在当前列表中"}
        info = enrich_task_location(dict(task))
        if info.get("tty") and info.get("terminal_app"):
            return {"message": focus_task_terminal(task)}
        return {"message": open_in_terminal(_task_cwd(task), _task_terminal(task))}

    def current_tasks(self) -> dict[str, dict[str, Any]]:
        mark_stale_tasks()
        state = read_state()
        discovered = {
            task["id"]: task
            for task in discover_codex() + discover_claude() + discover_opencode()
        }
        tasks = {**discovered, **state["tasks"]}
        # Only active sessions get terminal enrichment (cached) — that's what users act on.
        for task in tasks.values():
            if task.get("status") in ("running", "needs_input") and not (
                task.get("terminal_app") or task.get("tty")
            ):
                task.update(cached_location(task))
        # Nest agent-spawned sessions (e.g. Claude's MCP codex) under their launcher.
        link_subsessions(tasks)
        return tasks

    def _running_since_ms(self, task_id: str, task: dict[str, Any], status: str) -> int:
        """Epoch ms the session's current response began, or 0 when not running.

        Prefers a tool-supplied status-transition time (Claude's statusUpdatedAt),
        which survives a GUI restart. Tools without one fall back to the first moment
        we observed the session running. The entry is dropped once it stops running so
        a later response starts a fresh timer.
        """
        if status != "running":
            self._running_since.pop(task_id, None)
            return 0
        changed = timestamp_value(task.get("status_changed_at"))
        if changed:
            since = changed * 1000
        else:
            since = self._running_since.get(task_id) or time.time() * 1000
        self._running_since[task_id] = since
        return int(since)

    def ui_task(self, task_id: str, task: dict[str, Any]) -> dict[str, Any]:
        status = str(task.get("status", "unknown"))
        tool = str(task.get("tool") or "unknown")
        cwd = str(task.get("cwd") or task.get("process_cwd") or "")
        terminal = self.terminal_label(task)
        message = str(task.get("message") or "").strip()
        row_id = str(task.get("id") or task_id)
        # 用户给该项目目录设过别名时用别名做分组名（如 backend -> coassist-backend），
        # 否则回退文件夹名。别名进入 project 字段后，分组/字母排序/配色/显示全部自动生效。
        project = config.project_alias(cwd) or compact_path(cwd)
        return {
            "id": row_id,
            "src": tool,
            "project": project,
            "projectPath": cwd,
            "state": semantic_status(status),
            "status": status,
            "statusText": STATUS_LABEL.get(status, status),
            "title": str(task.get("title") or task_id),
            "message": message,
            "source": self.source_label(task),
            "terminal": terminal,
            "agents": int(task.get("agents") or 0),
            "parentId": str(task.get("parent_id") or ""),
            "tokens": int(task.get("tokens") or 0),
            "tokensTotal": int(task.get("tokens") or 0),
            "cost": float(task.get("cost") or 0.0),
            "updatedAt": str(task.get("updated_at") or ""),
            "updatedTs": timestamp_value(task.get("updated_at")),
            "runningSince": self._running_since_ms(row_id, task, status),
            "order": {"failed": 0, "needs_input": 1, "running": 2, "stale": 3, "done": 4, "unknown": 5}.get(status, 99),
        }

    def source_label(self, task: dict[str, Any]) -> str:
        if not task.get("discovered"):
            return "state.json"
        tool = str(task.get("tool") or "unknown")
        return str(TOOL_META.get(tool, {}).get("source") or "session store")

    def terminal_label(self, task: dict[str, Any]) -> str:
        # Only the terminal app name (e.g. Ghostty / iTerm2 / Terminal); the tty
        # is omitted from display — clicking re-resolves it for focus.
        return str(task.get("terminal_app") or "")


def html_path() -> Path:
    """Locate beam.html in a dev checkout or inside a py2app bundle.

    In development the HTML sits next to the beam package (repo root). In a
    packaged .app it is copied into Contents/Resources, where py2app exports the
    directory as $RESOURCEPATH; we also derive it from sys.executable
    (Contents/MacOS/python -> ../Resources) as a fallback. The dev path is returned
    last so a missing-file error still names a sensible location.
    """
    candidates = []
    res = os.environ.get("RESOURCEPATH")  # set by py2app to Contents/Resources
    if res:
        candidates.append(Path(res) / "beam.html")
    candidates.append(
        Path(sys.executable).resolve().parent.parent / "Resources" / "beam.html"
    )
    candidates.append(Path(__file__).resolve().parent.parent / "beam.html")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


def run(auto_close_ms: int | None = None, debug: bool = False) -> None:
    try:
        import webview
    except ImportError as exc:
        raise SystemExit(
            "beam-gui now uses pywebview. Install it into this interpreter with:\n"
            f"  {sys.executable} -m pip install pywebview\n"
            "or set up the bundled virtualenv:\n"
            "  python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt"
        ) from exc

    html_file = html_path()
    api = BeamApi()
    window = webview.create_window(
        "BEAM",
        html=html_file.read_text(encoding="utf-8"),
        js_api=api,
        width=520,
        height=1080,
        min_size=(480, 600),
        text_select=False,
    )
    api._window = window
    if auto_close_ms is not None:
        threading.Thread(target=close_later, args=(window, auto_close_ms), daemon=True).start()
    webview.start(focus_on_launch, (window,), debug=debug)


def _focus_log(message: str) -> None:
    path = os.environ.get("BEAM_FOCUS_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now().isoformat(timespec='milliseconds')} {message}\n")
    except Exception:
        pass


def focus_on_launch(window: Any) -> None:
    """Work around the macOS bug where a terminal-launched window opens behind
    the terminal: its title bar is gray and its WKWebView swallows every click
    until you switch apps and back.

    Root cause is app *activation*, not just the window. Since macOS 14 Sonoma
    the activation model is cooperative: the no-arg ``NSApplication.activate()``
    is "polite" and a process launched from the terminal will NOT win it — the
    terminal stays frontmost, so our app never comes forward and the only window
    never becomes key (hence the gray traffic lights). The previous fix called
    that polite ``activate()`` and additionally did ``orderOut_`` -> bring back,
    which could momentarily leave the app window-less and drop it to the
    background again.

    The fix has two layers. First, in-process: force activation with the
    deprecated-but-sometimes-functional ``activateIgnoringOtherApps_`` and then
    make the window key (bringing an inactive app to the front naturally fires
    the ``becomeKeyWindow`` transition the WKWebView needs, so the ``orderOut_``
    bounce is unnecessary and harmful). On macOS 26 Tahoe even that forceful
    call is denied to a terminal-launched child, so the second layer is a
    fallback: if we still aren't frontmost, drive ``System Events`` via
    ``osascript`` to set our process frontmost by pid. System Events holds an
    automation privilege that is not subject to the focus-stealing policy, so it
    reliably pulls us forward (costing a one-time "control System Events"
    permission prompt the first time). The fallback runs only when needed and in
    a background thread so the TCC prompt never blocks the UI run loop.

    Runs in the worker thread ``webview.start()`` spawns after the loop starts;
    AppKit calls are marshaled to the main thread.
    """
    try:
        import AppKit
        import Foundation
        from Foundation import YES
        from PyObjCTools import AppHelper
        from webview.platforms import cocoa
    except Exception:
        return
    _focus_log(f"start pid={os.getpid()}")

    # Wait until the window is actually on screen (run loop processing), then a
    # touch longer so the first paint settles before we re-key it.
    shown = getattr(getattr(window, "events", None), "shown", None)
    try:
        shown.wait(15)
    except Exception:
        time.sleep(0.6)
    time.sleep(0.25)
    _focus_log("window shown event passed")

    def browser_windows() -> list[tuple[Any, Any]]:
        pairs: list[tuple[Any, Any]] = []
        for inst in list(getattr(cocoa.BrowserView, "instances", {}).values()):
            pairs.append((getattr(inst, "window", None), getattr(inst, "webview", None)))
        native = getattr(window, "native", None)
        if native is not None:
            pairs.append((native, None))
        return pairs

    def key_the_window() -> None:
        keyed: set[int] = set()
        for ns_window, ns_webview in browser_windows():
            if ns_window is None:
                continue
            try:
                win_id = int(ns_window.windowNumber())
            except Exception:
                win_id = id(ns_window)
            if win_id in keyed:
                continue
            keyed.add(win_id)
            try:
                # App is now active + the run loop is live, so this non-key ->
                # key transition genuinely fires becomeKeyWindow.
                ns_window.orderFrontRegardless()
                ns_window.makeKeyAndOrderFront_(None)
                if ns_webview is not None:
                    ns_window.makeFirstResponder_(ns_webview)
            except Exception:
                pass

    def is_frontmost() -> bool:
        try:
            front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            return bool(front) and front.processIdentifier() == os.getpid()
        except Exception:
            return False

    def has_key_window() -> bool:
        for ns_window, _ in browser_windows():
            try:
                if ns_window is not None and ns_window.isKeyWindow():
                    return True
            except Exception:
                pass
        return False

    def is_ready() -> bool:
        return is_frontmost() and has_key_window()

    def reengage() -> None:
        app = AppKit.NSApplication.sharedApplication()
        try:
            app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
        except Exception:
            pass
        try:
            app.unhide_(None)
        except Exception:
            pass
        # NSRunningApplication is the path pywebview's Cocoa backend uses when it
        # must force native dialogs forward. It is more reliable on recent macOS
        # releases than NSApplication.activateIgnoringOtherApps_ alone.
        try:
            activated = AppKit.NSRunningApplication.currentApplication().activateWithOptions_(
                AppKit.NSApplicationActivateIgnoringOtherApps
                | AppKit.NSApplicationActivateAllWindows
            )
            _focus_log(f"activateWithOptions={activated}")
        except Exception:
            try:
                app.activateIgnoringOtherApps_(YES)
                _focus_log("activateIgnoringOtherApps fallback ok")
            except Exception:
                try:
                    app.activate()
                    _focus_log("activate fallback ok")
                except Exception:
                    pass
        key_the_window()
        try:
            app.activateIgnoringOtherApps_(YES)
        except Exception:
            pass

    fallback_attempts = {"count": 0}
    max_fallback_attempts = 3

    def run_system_events_script(script: str) -> None:
        try:
            apple_script = Foundation.NSAppleScript.alloc().initWithSource_(script)
            _, error = apple_script.executeAndReturnError_(None)
            if error:
                _focus_log(f"NSAppleScript error={error}")
            else:
                _focus_log("NSAppleScript ok")
                return
        except Exception as exc:
            _focus_log(f"NSAppleScript exception={exc!r}")
        try:
            kwargs: dict[str, Any] = {"timeout": 20}
            if os.environ.get("BEAM_FOCUS_LOG"):
                kwargs.update({"text": True, "capture_output": True})
            else:
                kwargs.update({"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL})
            result = subprocess.run(["osascript", "-e", script], **kwargs)
            _focus_log(
                "osascript rc="
                f"{getattr(result, 'returncode', 'unknown')} "
                f"stdout={getattr(result, 'stdout', '')!r} "
                f"stderr={getattr(result, 'stderr', '')!r}"
            )
        except Exception as exc:
            _focus_log(f"osascript exception={exc!r}")

    def ensure_frontmost() -> None:
        # If the in-process activation already won and the native window is key,
        # leave System Events alone so we never trigger the automation-permission
        # prompt unnecessarily.
        ready = is_ready()
        _focus_log(
            f"ensure_frontmost ready={ready} "
            f"frontmost={is_frontmost()} key={has_key_window()} "
            f"attempts={fallback_attempts['count']}"
        )
        if ready or fallback_attempts["count"] >= max_fallback_attempts:
            return
        fallback_attempts["count"] += 1

        def worker() -> None:
            # System Events can set any process frontmost by pid, bypassing the
            # cooperative-activation block that denies terminal-launched apps.
            script = (
                'tell application "System Events" to set frontmost of '
                f"(first process whose unix id is {os.getpid()}) to true"
            )
            run_system_events_script(script)
            # Re-key once we're frontmost so the WKWebView installs mouse handling.
            AppHelper.callAfter(reengage)

        threading.Thread(target=worker, daemon=True).start()

    # Repeated passes cover the launch-time focus race: WebKit may finish loading,
    # LaunchServices may activate the bundle, and TCC may show an Automation prompt
    # in different orders across macOS releases.
    for delay in (0.0, 0.15, 0.4, 0.9, 1.6, 2.8):
        if delay == 0.0:
            AppHelper.callAfter(reengage)
        else:
            AppHelper.callLater(delay, reengage)
    # After the in-process attempts settle, escalate to System Events if we're
    # still stuck behind the launching app or the window never became key.
    for delay in (0.8, 1.8, 3.0):
        AppHelper.callLater(delay, ensure_frontmost)


def close_later(window: Any, auto_close_ms: int) -> None:
    time.sleep(auto_close_ms / 1000)
    try:
        window.destroy()
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(prog="beam-gui")
    parser.add_argument("--smoke", action="store_true", help="Open briefly, then close")
    parser.add_argument("--demo", action="store_true", help="Seed demo data before opening")
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable the WebView inspector (right-click → Inspect Element); "
        "also on via BEAM_DEBUG=1",
    )
    # Finder/Dock launches of the packaged .app can inject a "-psn_0_xxx" process
    # serial number arg on older macOS; drop it so argparse doesn't choke.
    argv = [a for a in sys.argv[1:] if not a.startswith("-psn_")]
    args = parser.parse_args(argv)
    # Backfill PATH from the login shell before launching any terminal/subprocess —
    # a Finder/Dock launch starts with only the bare launchd PATH, so without this the
    # session terminals can't find claude/codex/opencode and flash shut.
    ensure_user_path()
    if args.demo or args.smoke:
        seed_demo_state()
    debug = args.debug or os.environ.get("BEAM_DEBUG", "") not in ("", "0", "false")
    run(auto_close_ms=1200 if args.smoke else None, debug=debug)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
