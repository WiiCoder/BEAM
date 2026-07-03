# BEAM

English | [中文](README.zh-CN.md)

Small local status panel for coding-agent tasks.

This first version uses a JSON state file and a pywebview GUI. It is intentionally simple: agent wrappers create task instances, update their status, and the GUI refreshes periodically.

## Run the GUI

```bash
./bin/beam-gui
```

By default the GUI also scans local session stores:

- `~/.codex/sessions`
- `~/.claude/sessions` and `~/.claude/projects`
- `~/.local/share/opencode/opencode.db`

Discovered sessions are read-only estimates. Status is inferred from recent session events: a completed turn is shown as `needs_input` while active tool calls or a fresh user prompt are shown as `running`. Claude's live session JSON includes `pid/status`, so Claude status is more accurate when that file exists.

Codex sessions carry no pid, so liveness is read from rollout file handles. A live codex process keeps its current `.jsonl` open and may also keep older resumed-from rollouts open for context; when one pid holds multiple rollouts, BEAM treats only that pid's most recently modified rollout as live. The status is resolved in priority order:

1. An error event → `failed`.
2. A non-interactive session (`source == "mcp"`, e.g. Claude Code's background code review — no human attached) that finished its turn → `done`, even while the codex app-server keeps the file open.
3. No process holds the rollout file open, or only an older rollout is open for context → `stale`.
4. Otherwise the inferred event status → `running` / `needs_input`.

Resolving liveness from the open file handle also yields the real pid, so an active codex session's terminal app (Ghostty / iTerm2 / Terminal) is identified precisely instead of guessed by cwd.

When a running Codex turn leaves an `exec_command` in the background, the card shows it as an indented background-terminal child item until Codex records that terminal session exiting.

When a running Claude session fans out into sub-agents (parallel `Agent`/`Task` tool calls), the card shows an `N 个 agent` badge counting only the sub-agents executing right now (a spawned `Agent`/`Task` whose result hasn't returned yet). The suspended main agent and already-finished agents are not counted, so the badge reflects current concurrency and disappears as the fan-out winds down.

When Claude Code launches another CLI through a tool — e.g. running codex via its MCP server for a background review — that codex rollout is held open by a process descended from the Claude process. The panel walks each session's holder pid up the process tree, and when an ancestor matches a live Claude session's pid it nests the codex session beneath that Claude card (indented, with an `N 子会话` badge on the parent) instead of listing it as a free-standing card. Interactive codex sessions launched straight from a terminal have no Claude ancestor, so they stay top-level. Linking needs a live holder pid, so a child only nests while its rollout is still held open; closed sessions fall back to top-level. Like any finished session, a `done` sub-session is hidden until 显示已结束 is toggled on.

Status colors:

- Yellow: running
- Green: waiting for input
- Red: failed
- Gray: done/ended/stale/unknown

Open with demo data:

```bash
./bin/beam-gui --demo
```

Clear demo data:

```bash
./bin/beam clear --demo
```

The state file lives at:

```text
~/.beam/state.json
```

Override it when testing:

```bash
BEAM_STATE=/tmp/beam.json ./bin/beam-gui
```

## CLI

Create demo data:

```bash
./bin/beam demo
```

Start/update/finish a task:

```bash
TASK_ID=$(./bin/beam start claude "修复登录 bug")
./bin/beam update "$TASK_ID" running "正在运行测试"
./bin/beam finish "$TASK_ID" done "完成"
```

Run any command as a tracked task:

```bash
./bin/beam-watch claude "运行测试" -- pytest
```

Agent-specific wrappers:

```bash
./bin/claude-watch "修复登录 bug" --print
./bin/codex-watch "修复类型错误" exec "npm test"
./bin/opencode-watch "整理 README"
```

List current state:

```bash
./bin/beam list
```

List discovered sessions:

```bash
./bin/beam discover
```

Clear completed tasks:

```bash
./bin/beam clear
```

Clear everything:

```bash
./bin/beam clear --all
```

## Python Requirement

Python 3.13 is recommended. Both launchers probe for an interpreter automatically, in order:

```text
$BEAM_PYTHON           # explicit override, if set
.venv/bin/python               # beam-gui only (holds pywebview)
/opt/homebrew/opt/python@3.13/bin/python3.13   # Apple Silicon Homebrew
/usr/local/opt/python@3.13/bin/python3.13      # Intel Homebrew
python3.13 / python3           # whatever is on PATH
```

The first one found wins. You can override either script:

```bash
BEAM_PYTHON=/path/to/python ./bin/beam-gui
```

Install GUI dependencies:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## Packaging (macOS .app)

The GUI is bundled into a standalone, signed `BEAM.app` with [py2app]. The build is
driven by `packaging/setup.py` (py2app config), `packaging/beam_app.py` (the GUI
entry point), and the helper scripts under `scripts/`. The app icon comes from
`assets/BEAM.icns`.

Use `./scripts/build-release.sh` when preparing a release. It builds both
distributable packages and gives them distinct names:

- `dist/BEAM-macos-intel-v0.1.1.zip`: built through `scripts/build.sh`, x86_64
  only, for Intel Macs.
- `dist/BEAM-macos-universal-v0.1.1.zip`: built through
  `scripts/build-universal.sh`, universal2, for both Intel and Apple silicon Macs.

### Release build (both packages)

The release script runs the Intel-only build first, archives it, then runs the
universal2 build and archives it. The app inside each archive remains `BEAM.app`;
the zip filename and parent folder distinguish the target architecture.

```bash
./scripts/build-release.sh                   # -> dist/BEAM-macos-*.zip
```

### Intel-only build

Uses the project's x86_64 `.venv`, so the result only runs on Intel Macs:

```bash
.venv/bin/python -m pip install py2app     # one-time
./scripts/build.sh                          # -> dist/BEAM.app (signed)
./scripts/build.sh -A                       # alias/dev build: fast, this machine only
```

### Universal build (Intel + Apple silicon native)

A `universal2` bundle runs natively on both architectures. It requires a
**universal2 interpreter** (the project `.venv` is single-arch), so this uses a
dedicated `.venv-u2` built from the [python.org] universal2 framework Python.

One-time: install the python.org universal2 Python 3.13 (the "macOS 64-bit
universal2 installer" `.pkg`):

```bash
sudo installer -pkg /path/to/python-3.13.x-macos11.pkg -target /
```

Then build — `scripts/build-universal.sh` creates `.venv-u2`, installs universal2
wheels, and runs py2app with `--arch universal2`:

```bash
./scripts/build-universal.sh                # -> dist/BEAM.app (x86_64 + arm64)
```

### What the build does

`scripts/build.sh` cleans `build/ dist/`, runs py2app, then **ad-hoc code-signs**
the bundle (`codesign --sign -`). The signing is required: an unsigned bundle
launched via Finder/Spotlight fails with 「应用程序"聚焦"没有权限打开"(null)"」. The
signature is stored inside the bundle, so it survives moving the app. Each run
prints the result's architecture (`lipo -archs`).

`scripts/build-release.sh` preserves both builds by creating architecture-specific
zip files before the next build cleans `dist/`.

Build knobs:

```bash
BEAM_RELEASE_VERSION=0.1.1 ./scripts/build-release.sh
BEAM_PYTHON=/path/to/python ./scripts/build.sh
```

### Install

```bash
unzip dist/BEAM-macos-universal-v0.1.1.zip
cp -R BEAM-macos-universal-v0.1.1/BEAM.app /Applications/
```

For the Intel-only package, unzip `dist/BEAM-macos-intel-v0.1.1.zip` instead.

First launch asks once for "control System Events" permission — the panel uses it
to bring its window to the front (see `focus_on_launch` in `beam/gui_focus.py`). Click
allow. Distributing to other Macs beyond your own requires an Apple Developer
signature + notarization (ad-hoc signing only clears Gatekeeper on the build
machine).

[py2app]: https://py2app.readthedocs.io/
[python.org]: https://www.python.org/downloads/macos/

## Current Scope

Built:

- Per-task status model
- CLI for start/update/finish/list/clear/demo
- Generic command watcher
- Claude/Codex/OpenCode wrapper scripts
- pywebview GUI with status summary, filters, folding, and tool/project grouping
- Stale detection for dead local running processes
- Packaging into signed Intel-only and universal2 macOS release zips (py2app)

Not built yet:

- macOS menu bar integration
- launch-on-login
- notifications
- persistent user settings UI
