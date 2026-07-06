from __future__ import annotations

import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from . import config


TOOL_PROCESS_HINTS = {
    "claude": ("claude",),
    "codex": ("codex",),
    "opencode": ("opencode",),
}


def enrich_task_location(task: dict[str, Any]) -> dict[str, Any]:
    pid = task.get("pid")
    if isinstance(pid, int) and pid > 0:
        info = process_location(pid)
    else:
        info = find_process_for_task(str(task.get("tool", "")), str(task.get("cwd", "")))
    if info:
        task.update(info)
    return task


def focus_task_terminal(task: dict[str, Any]) -> str:
    info = enrich_task_location(dict(task))
    tty = str(info.get("tty") or "")
    app = str(info.get("terminal_app") or "")
    pid = info.get("pid")

    if app == "iTerm2" and tty:
        if focus_iterm(tty):
            return f"已跳转到 iTerm2 {tty}"
    if app == "Terminal" and tty:
        if focus_terminal(tty):
            return f"已跳转到 Terminal {tty}"
    if app == "Ghostty":
        activate_app("Ghostty")
        if tty:
            return f"已切到 Ghostty；当前版本无法自动选择 {tty}"
        return "已切到 Ghostty；未找到对应 tty"
    if app:
        activate_app(app)
        return f"已切到 {app}；未找到可自动选择的 tab"
    if pid:
        return f"找到进程 {pid}，但无法定位终端窗口"
    return "未找到对应的本地终端进程"


# The codex rollout-holder map only changes when a codex window opens/closes, so a
# short TTL keeps the (~100ms) lsof off the 2.5s snapshot poll's hot path.
_HOLDER_CACHE: dict[str, Any] = {"at": 0.0, "map": {}}
_HOLDER_TTL = 5.0
_CODEX_PIDS_BY_CWD_CACHE: dict[str, Any] = {"at": 0.0, "pids": {}}
_CODEX_PIDS_BY_CWD_TTL = 5.0


def session_holder_pids(paths: list[Path]) -> dict[str, int]:
    """Map each live session file to the pid of the process holding it open.

    Codex can keep older rollout files open after a resume so it can read context from
    them. When one pid holds multiple rollouts, only the most recently modified file is
    the live session for that pid; older handles are historical context.
    """
    if not paths:
        return {}
    holders = _codex_holder_map()
    candidates = {str(path): holders[str(path)] for path in paths if str(path) in holders}
    return _latest_rollout_per_pid(candidates)


def _codex_holder_map() -> dict[str, int]:
    """{jsonl path: pid} for every codex-held session-ish log.

    Scoping lsof to codex processes (`-c codex`) instead of probing the files by path
    avoids a full-system open-file scan — ~100ms vs ~300ms — and the TTL means most
    snapshots reuse the result instead of spawning lsof at all.
    """
    now = time.monotonic()
    if now - _HOLDER_CACHE["at"] < _HOLDER_TTL:
        return _HOLDER_CACHE["map"]
    result = subprocess.run(
        ["lsof", "-c", "codex", "-Fpn"],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    holders: dict[str, int] = {}
    pid = 0
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            try:
                pid = int(line[1:])
            except ValueError:
                pid = 0
        elif line.startswith("n") and pid and line.endswith(".jsonl"):
            holders[line[1:]] = pid
    _HOLDER_CACHE["at"] = now
    _HOLDER_CACHE["map"] = holders
    return holders


def _latest_rollout_per_pid(open_files: dict[str, int]) -> dict[str, int]:
    """Keep only the freshest open rollout per codex pid."""
    newest: dict[int, tuple[float, str]] = {}
    for path, pid in open_files.items():
        try:
            mtime = Path(path).stat().st_mtime
        except OSError:
            mtime = 0.0
        current = newest.get(pid)
        if current is None or (mtime, path) > current:
            newest[pid] = (mtime, path)
    return {path: pid for pid, (_, path) in newest.items()}


def codex_live_pids_by_cwd() -> dict[str, int]:
    """Working directory -> codex pid for currently-running codex sessions."""
    now = time.monotonic()
    if now - _CODEX_PIDS_BY_CWD_CACHE["at"] < _CODEX_PIDS_BY_CWD_TTL:
        return _CODEX_PIDS_BY_CWD_CACHE["pids"]
    pids: dict[str, int] = {}
    for proc in list_processes():
        if not _is_codex_process(proc.get("args", "")):
            continue
        cwd = cwd_for_pid(proc["pid"])
        if cwd:
            pids.setdefault(cwd.rstrip("/"), proc["pid"])
    _CODEX_PIDS_BY_CWD_CACHE["at"] = now
    _CODEX_PIDS_BY_CWD_CACHE["pids"] = pids
    return pids


def _is_codex_process(args: str) -> bool:
    argv0 = args.split(None, 1)[0] if args else ""
    return Path(argv0).name == "codex"


# opencode keeps every session in one shared SQLite db, so there is no per-session
# file handle to probe (the way codex has). The next-best liveness signal is the
# working directory of any live opencode process: if no opencode is running inside a
# session's project root, that session's window is closed. Cached like the codex map
# so the per-pid lsof calls stay off the 2.5s snapshot poll's hot path.
_OPENCODE_DIRS_CACHE: dict[str, Any] = {"at": 0.0, "dirs": set()}
_OPENCODE_DIRS_TTL = 5.0


def opencode_live_dirs() -> set[str]:
    """Working directories of every currently-running opencode process."""
    now = time.monotonic()
    if now - _OPENCODE_DIRS_CACHE["at"] < _OPENCODE_DIRS_TTL:
        return _OPENCODE_DIRS_CACHE["dirs"]
    dirs: set[str] = set()
    for proc in list_processes():
        if not _is_opencode_process(proc.get("args", "")):
            continue
        cwd = cwd_for_pid(proc["pid"])
        if cwd:
            dirs.add(cwd)
    _OPENCODE_DIRS_CACHE["at"] = now
    _OPENCODE_DIRS_CACHE["dirs"] = dirs
    return dirs


def _is_opencode_process(args: str) -> bool:
    """True when the command's executable is opencode itself.

    Matching the argv[0] basename (rather than "opencode" anywhere in the line) keeps
    bystanders like `grep opencode`, `tail opencode.log`, or an editor open on this
    file from being mistaken for a live session.
    """
    argv0 = args.split(None, 1)[0] if args else ""
    name = argv0.rsplit("/", 1)[-1]
    return name == "opencode" or name.startswith("opencode-")


def find_process_for_task(tool: str, cwd: str) -> dict[str, Any]:
    hints = TOOL_PROCESS_HINTS.get(tool, ())
    if not hints or not cwd:
        return {}
    for proc in list_processes():
        args = proc.get("args", "")
        if not any(hint in args for hint in hints):
            continue
        proc_cwd = cwd_for_pid(proc["pid"])
        if proc_cwd != cwd:
            continue
        info = process_location(proc["pid"])
        if info:
            return info
    return {}


def process_location(pid: int) -> dict[str, Any]:
    tty = tty_for_pid(pid)
    terminal = terminal_app_for_pid(pid)
    cwd = cwd_for_pid(pid)
    info: dict[str, Any] = {"pid": pid}
    if tty:
        info["tty"] = tty
    if terminal:
        info["terminal_app"] = terminal
    if cwd:
        info["process_cwd"] = cwd
    return info


def list_processes() -> list[dict[str, Any]]:
    result = subprocess.run(
        ["ps", "-axo", "pid=,tty=,args="],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    procs = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        procs.append({"pid": pid, "tty": parts[1], "args": parts[2]})
    return procs


def tty_for_pid(pid: int) -> str:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "tty="],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    tty = result.stdout.strip()
    return "" if tty == "??" else tty


def cwd_for_pid(pid: int) -> str:
    result = subprocess.run(
        ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    for line in result.stdout.splitlines():
        if line.startswith("n"):
            return line[1:]
    return ""


def terminal_app_for_pid(pid: int) -> str:
    current = pid
    for _ in range(8):
        row = ps_parent_row(current)
        if not row:
            return ""
        current, parent, args = row
        app = app_name_from_args(args)
        if app:
            return app
        if parent <= 1:
            return ""
        current = parent
    return ""


def process_parent_map() -> dict[int, int]:
    """{pid: ppid} for every process, from a single ps call.

    Walking a process's ancestry one `ps -p` per level would fire a subprocess for
    each hop on the 2.5s snapshot poll; one bulk read lets callers traverse the tree
    in memory instead.
    """
    result = subprocess.run(
        ["ps", "-axo", "pid=,ppid="],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    parents: dict[int, int] = {}
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            parents[int(parts[0])] = int(parts[1])
        except ValueError:
            continue
    return parents


def ancestor_pids(pid: int, parents: dict[int, int], max_depth: int = 40) -> list[int]:
    """Ancestor pids of `pid`, nearest first, using a prebuilt {pid: ppid} map."""
    chain: list[int] = []
    current = pid
    seen = {pid}
    for _ in range(max_depth):
        parent = parents.get(current, 0)
        if parent <= 1 or parent in seen:
            break
        chain.append(parent)
        seen.add(parent)
        current = parent
    return chain


def ps_parent_row(pid: int) -> tuple[int, int, str] | None:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "pid=,ppid=,args="],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    line = result.stdout.strip()
    if not line:
        return None
    parts = line.split(None, 2)
    if len(parts) < 3:
        return None
    try:
        return int(parts[0]), int(parts[1]), parts[2]
    except ValueError:
        return None


def app_name_from_args(args: str) -> str:
    if "/Ghostty.app/" in args:
        return "Ghostty"
    if "/iTerm.app/" in args or "/iTerm2.app/" in args:
        return "iTerm2"
    if "/Terminal.app/" in args:
        return "Terminal"
    return ""


def focus_iterm(tty: str) -> bool:
    script = f"""
tell application "iTerm2"
  activate
  repeat with w in windows
    repeat with t in tabs of w
      repeat with s in sessions of t
        if tty of s ends with "{tty}" then
          select t
          select s
          set index of w to 1
          return true
        end if
      end repeat
    end repeat
  end repeat
end tell
return false
"""
    return run_osascript_bool(script)


def focus_terminal(tty: str) -> bool:
    script = f"""
tell application "Terminal"
  activate
  repeat with w in windows
    repeat with t in tabs of w
      if tty of t ends with "{tty}" then
        set selected tab of w to t
        set index of w to 1
        return true
      end if
    end repeat
  end repeat
end tell
return false
"""
    return run_osascript_bool(script)


def activate_app(app_name: str) -> None:
    subprocess.run(
        ["osascript", "-e", f'tell application "{app_name}" to activate'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def run_osascript_bool(script: str) -> bool:
    result = subprocess.run(
        ["osascript", "-e", script],
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.stdout.strip().lower() == "true"


# ---------------------------------------------------------------------------
# Launching: open a folder / project / terminal, and run a command in a terminal.
# Used by the GUI's right-click actions (project menu + session menu).
# ---------------------------------------------------------------------------

GHOSTTY_BIN = "/Applications/Ghostty.app/Contents/MacOS/ghostty"
VSCODE_APP = "Visual Studio Code"

# Terminals the panel can drive, with the app bundle used to detect installation.
# Terminal.app is always present, so it's the universal fallback.
TERMINAL_APPS = (
    {"id": "Ghostty", "app": "/Applications/Ghostty.app"},
    {"id": "iTerm2", "app": "/Applications/iTerm.app"},
    {"id": "Terminal", "app": "/System/Applications/Utilities/Terminal.app"},
)


def _short(path: str) -> str:
    return Path(path).name or path or "目录"


def terminal_installed(term_id: str) -> bool:
    if term_id == "Terminal":
        return True  # always present on macOS
    for entry in TERMINAL_APPS:
        if entry["id"] == term_id:
            return Path(entry["app"]).exists()
    return False


def available_terminals() -> list[dict[str, Any]]:
    """The selectable terminals for the 设置 view, each flagged as installed or not."""
    return [{"id": entry["id"], "installed": terminal_installed(entry["id"])} for entry in TERMINAL_APPS]


def default_terminal() -> str:
    """The terminal app to use when a session/project has no known one.

    Resolved in priority order: the BEAM_TERMINAL env override, then the
    user's 设置 choice, then auto — prefer Ghostty when installed (this machine's
    primary), falling back to the always-present Terminal.app.
    """
    override = os.environ.get("BEAM_TERMINAL", "").strip()
    if override:
        return override
    configured = config.configured_terminal()
    if configured:
        return configured
    if Path(GHOSTTY_BIN).exists() or Path("/Applications/Ghostty.app").exists():
        return "Ghostty"
    return "Terminal"


# Delimiters around the resolved PATH so banner/prompt noise a shell rc prints on
# startup can't be mistaken for the value. Same trick the npm `shell-path` library
# (used by VS Code et al.) relies on.
_PATH_MARK = "__BEAM_PATH__"


def ensure_user_path() -> None:
    """Backfill the process PATH from the user's login shell when it looks minimal.

    Launched from a terminal, the app already inherits the user's full PATH and this
    is a no-op. Launched from Finder/Dock/launchd, the packaged .app starts with only
    the bare launchd default (``/usr/bin:/bin:/usr/sbin:/sbin``) — none of the user's
    homebrew / nvm / ~/.local/bin entries — so any terminal or subprocess we spawn
    can't find claude/codex/opencode and the window flashes shut. Resolving the login
    shell's PATH once here and merging it in fixes every launch path and every shell
    type at the source, rather than leaning on each terminal to re-source its rc.

    Heuristic for "minimal": no PATH entry lives under $HOME. A terminal-launched run
    almost always has at least one ($HOME/.local/bin, nvm, cargo, …); a Finder launch
    has only system dirs. Skipping the resolve in the common dev case keeps the
    ~100-200ms shell spawn off the fast path.
    """
    current = os.environ.get("PATH", "")
    home = str(Path.home())
    if any(entry.startswith(home) for entry in current.split(os.pathsep) if entry):
        return
    resolved = _login_shell_path()
    if resolved:
        os.environ["PATH"] = _merge_paths(resolved, current)


def _login_shell_path() -> str:
    """The PATH an interactive login shell sees, or "" if it can't be resolved.

    Uses ``-ilc`` (interactive + login) so both ``.zprofile``-style and
    ``.zshrc``-style PATH setup are honored, matching what the terminals we launch
    end up with.
    """
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        result = subprocess.run(
            [shell, "-ilc", f'printf "{_PATH_MARK}%s{_PATH_MARK}" "$PATH"'],
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    out = result.stdout
    start = out.find(_PATH_MARK)
    if start == -1:
        return ""
    start += len(_PATH_MARK)
    end = out.find(_PATH_MARK, start)
    if end == -1:
        return ""
    return out[start:end]


def _merge_paths(primary: str, secondary: str) -> str:
    """Join two PATH strings, primary first, dropping empties and duplicates."""
    seen: set[str] = set()
    merged: list[str] = []
    for chunk in (primary, secondary):
        for entry in chunk.split(os.pathsep):
            if entry and entry not in seen:
                seen.add(entry)
                merged.append(entry)
    return os.pathsep.join(merged)


def copy_to_clipboard(text: str) -> str:
    """Put `text` on the macOS clipboard via pbcopy.

    We copy from Python rather than the webview because WKWebView gates the JS
    clipboard API behind a secure context that the local file:// page can't
    satisfy. Returns "" on success, or an error message.
    """
    try:
        subprocess.run(["pbcopy"], input=text or "", text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        return f"复制失败：{exc}"
    return ""


def open_in_finder(path: str) -> str:
    if not path:
        return "没有可打开的路径"
    if not Path(path).exists():
        return f"路径不存在：{path}"
    subprocess.run(["open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    return f"已在访达中打开 {_short(path)}"


def open_in_vscode(path: str) -> str:
    if not path:
        return "没有可打开的路径"
    if not Path(path).exists():
        return f"路径不存在：{path}"
    # `code` may be missing from the GUI app's PATH; opening by app bundle is reliable.
    result = subprocess.run(
        ["open", "-a", VSCODE_APP, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
    )
    if result.returncode != 0:
        # Fall back to the CLI launcher if the app bundle name didn't resolve.
        if subprocess.run(["code", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False).returncode != 0:
            return "未找到 VSCode，请确认已安装"
    return f"已用 VSCode 打开 {_short(path)}"


def open_in_terminal(path: str, app: str = "") -> str:
    """Open a fresh terminal window sitting in `path` (no command)."""
    if path and not Path(path).exists():
        return f"路径不存在：{path}"
    return run_in_terminal(app or default_terminal(), path, "")


def run_in_terminal(app: str, cwd: str, command: str = "") -> str:
    """Open a new terminal window at `cwd` and (optionally) run `command` in it.

    `app` is the terminal to use (e.g. a session's last-used terminal). Terminal.app
    and iTerm2 are driven via AppleScript; Ghostty via its `-e` CLI. Anything else
    falls back to Terminal.app, which is always present and scriptable.
    """
    app = app or default_terminal()
    cwd = cwd or str(Path.home())
    if app == "Ghostty":
        return _run_ghostty(cwd, command)
    if app == "iTerm2":
        return _run_iterm(cwd, command)
    return _run_terminal_app(cwd, command)


def _cd_command(cwd: str, command: str) -> str:
    cd = f"cd {shlex.quote(cwd)}" if cwd else ""
    if command and cd:
        return f"{cd} && {command}"
    return command or cd


def _osa_str(text: str) -> str:
    """Quote a Python string as an AppleScript string literal."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _run_osascript(script: str) -> None:
    subprocess.run(
        ["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False
    )


def _run_ghostty(cwd: str, command: str) -> str:
    binary = GHOSTTY_BIN if Path(GHOSTTY_BIN).exists() else "ghostty"
    # Do NOT pass --working-directory: on an already-running Ghostty it breaks the
    # invocation entirely (the -e command never runs; a plain window just inherits the
    # focused window's cwd). Set the directory with an explicit `cd` inside -e instead,
    # which works whether or not Ghostty is already running.
    cd = f"cd {shlex.quote(cwd)} && " if cwd else ""
    # Honor the user's login shell; /bin/zsh is macOS's default when $SHELL is unset.
    shell = os.environ.get("SHELL") or "/bin/zsh"
    # With a command: run it in that dir (the CLI is the long-running window process).
    # Without one: drop into an interactive login shell sitting in that dir.
    shell_cmd = f"{cd}{command}" if command else f"{cd}exec {shlex.quote(shell)} -il"
    # Use an INTERACTIVE login shell (-i), not just login (-l): tools like claude/codex
    # live on a PATH set in ~/.zshrc (nvm node bin, ~/.local/bin), and zsh only sources
    # .zshrc for interactive shells. Launched from the terminal this is moot (the rich
    # PATH is already inherited), but the packaged .app starts from Finder/launchd with a
    # minimal PATH — a plain `-lc` shell can't find the CLI, so it exits instantly and the
    # Ghostty window flashes open and closes. `-ilc` sources .zshrc and fixes that.
    argv = [binary, "-e", shell, "-ilc", shell_cmd]
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return f"无法启动 Ghostty：{exc}"
    return "已在 Ghostty 中打开"


def _run_iterm(cwd: str, command: str) -> str:
    full = _cd_command(cwd, command)
    body = f"tell current session of newWindow to write text {_osa_str(full)}" if full else ""
    script = (
        'tell application "iTerm2"\n'
        "  activate\n"
        "  set newWindow to (create window with default profile)\n"
        f"  {body}\n"
        "end tell"
    )
    _run_osascript(script)
    return "已在 iTerm2 中打开"


def _run_terminal_app(cwd: str, command: str) -> str:
    full = _cd_command(cwd, command)
    script = (
        'tell application "Terminal"\n'
        "  activate\n"
        f"  do script {_osa_str(full)}\n"
        "end tell"
    )
    _run_osascript(script)
    return "已在 Terminal 中打开"
