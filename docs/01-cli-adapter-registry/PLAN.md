# CLI Adapter Registry 通用接入方案

## 背景

BEAM 现在已经能检测 Claude Code、Codex、OpenCode，但接入方式仍是按工具逐处硬编码。新增一个 CLI 时，不只是新增一个 `discover_xxx()`，还要改配置、设置页、进程定位、启动/恢复命令、用量统计和 GUI 元信息。

这个方案的目标是把接入点收敛成稳定的 adapter interface。后续新增 CLI 时，只需要新增该 CLI 的发现实现，再注册一个 adapter；通用调用方不再关心它是 Claude、Codex、OpenCode，还是别的 CLI。

## 目标

1. 新增 CLI 时，核心调用方不需要再修改 `discover_tasks()`、`BeamApi.current_tasks()`、设置页渲染、工具分组、终端定位和用量聚合的主流程。
2. 保留现有 Claude、Codex、OpenCode 的行为，不改变已展示的任务字段、状态语义、用量统计口径和恢复命令。
3. 允许不同 CLI 保留自己的复杂实现。比如 Codex 继续用 rollout 文件句柄判断存活，OpenCode 继续读 SQLite，Claude 继续读 status JSON 和 project log。
4. 把可复用的接入信息集中到 registry：工具 key、展示名称、配置字段、进程匹配规则、启动命令、恢复命令、权限跳过参数、用量采集函数。
5. 让设置页从后端返回字段定义，避免前端继续写死 `claude_home`、`codex_home`、`opencode_home`。

## 非目标

1. 不做外部插件加载。第一阶段只支持代码内注册，避免引入包发现、签名、兼容性和安全问题。
2. 不要求所有 CLI 都支持 token/cost 统计。adapter 可以不提供 usage collector。
3. 不要求所有 CLI 都支持按 session id 恢复。adapter 可以返回空命令，由 GUI 显示暂不支持恢复。
4. 不重写 Claude、Codex、OpenCode 的发现细节。第一阶段先把调用关系通用化，具体 discover 实现保持原逻辑。

## 当前硬编码点

| 能力 | 当前位置 | 问题 | 目标 |
| --- | --- | --- | --- |
| 工具列表 | `beam/state.py` 的 `TOOLS` | `start/watch` 只能接受三种工具 | 从 registry 生成工具 key |
| 发现聚合 | `beam/discovery.py` 的 `discover_codex() + discover_claude() + discover_opencode()` | 每加一个 CLI 都要改聚合函数 | 遍历 adapter 的 `discover()` |
| GUI 当前任务 | `beam/gui.py` 的 `current_tasks()` | 发现聚合重复写了一份 | 调用统一 `discover_all()` |
| GUI 元信息 | `beam/gui.py` 的 `TOOL_META` | 新工具不改这里就没有正式名称、颜色和来源 | 从 registry 输出 |
| 启动命令 | `beam/gui.py` 的 `_fresh_command()` | 命令名和权限参数写死 | 从 adapter 生成 |
| 恢复命令 | `beam/gui.py` 的 `_resume_command()` | 恢复规则写死 | 从 adapter 生成 |
| 设置字段 | `beam/config.py`、`beam/resources/beam.html` | 后端和前端都写死三个目录 | 后端返回字段 schema，前端按 schema 渲染 |
| 进程定位 | `beam/terminal.py` 的 `TOOL_PROCESS_HINTS` | 新工具无法自动定位终端 | 从 registry 读取 process hints |
| 用量统计 | `beam/usage.py` 的 `collect_claude() + collect_codex() + collect_opencode()` | 新工具要改聚合函数和 label | 遍历 adapter 的 usage collector |
| 父子会话 | `beam/discovery.py` 的 `link_subsessions()` | 只有 Claude 能作为父会话 | adapter 声明是否可作为进程祖先父会话 |

## 目标 Module 形状

### 1. 静态工具规格：`beam/tool_specs.py`

这个 module 不 import `config`、`discovery`、`usage`，只放静态声明，避免循环依赖。`config.py`、`terminal.py`、`gui.py` 都可以安全读取它。

建议类型：

```python
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


ConfigFieldKind = Literal["directory", "file", "text"]


@dataclass(frozen=True)
class ToolConfigField:
    key: str
    default: str
    label: str
    hint: str
    kind: ConfigFieldKind = "directory"
    required: bool = False


@dataclass(frozen=True)
class ToolUiMeta:
    name: str
    abbr: str
    color: str
    source: str
    settings_bg: str


@dataclass(frozen=True)
class ToolCommandSpec:
    executable: str
    skip_permission_flag: str = ""
    resume_template: str = ""
    resume_last_command: str = ""


@dataclass(frozen=True)
class ToolSpec:
    key: str
    ui: ToolUiMeta
    config_fields: tuple[ToolConfigField, ...]
    process_hints: tuple[str, ...]
    commands: ToolCommandSpec
    can_parent_subsessions: bool = False
```

首批规格保持现有 key，不改配置文件兼容性：

```python
TOOL_SPECS: dict[str, ToolSpec] = {
    "claude": ToolSpec(
        key="claude",
        ui=ToolUiMeta(
            name="Claude Code",
            abbr="C",
            color="#d97757",
            source="Claude session",
            settings_bg="#fdf0ea",
        ),
        config_fields=(
            ToolConfigField(
                key="claude_home",
                default=str(Path.home() / ".claude"),
                label="Claude Code",
                hint="其下的 sessions/ 与 projects/",
            ),
        ),
        process_hints=("claude",),
        commands=ToolCommandSpec(
            executable="claude",
            skip_permission_flag="--dangerously-skip-permissions",
            resume_template="claude --resume {session_id}",
            resume_last_command="claude --continue",
        ),
        can_parent_subsessions=True,
    ),
    "codex": ToolSpec(
        key="codex",
        ui=ToolUiMeta(
            name="Codex",
            abbr="X",
            color="#10a37f",
            source="Codex session file",
            settings_bg="#eafaf4",
        ),
        config_fields=(
            ToolConfigField(
                key="codex_home",
                default=str(Path.home() / ".codex"),
                label="Codex",
                hint="其下的 sessions/",
            ),
        ),
        process_hints=("codex",),
        commands=ToolCommandSpec(
            executable="codex",
            skip_permission_flag="--yolo",
            resume_template="codex resume {session_id}",
            resume_last_command="codex resume --last",
        ),
    ),
    "opencode": ToolSpec(
        key="opencode",
        ui=ToolUiMeta(
            name="OpenCode",
            abbr="O",
            color="#6366f1",
            source="OpenCode database",
            settings_bg="#f0f0ff",
        ),
        config_fields=(
            ToolConfigField(
                key="opencode_home",
                default=str(Path.home() / ".local" / "share" / "opencode"),
                label="OpenCode",
                hint="其下的 opencode.db",
            ),
        ),
        process_hints=("opencode", "opencode-"),
        commands=ToolCommandSpec(
            executable="opencode",
            skip_permission_flag="--dangerously-skip-permissions",
            resume_last_command="opencode",
        ),
    ),
}
```

同时提供几个小函数，调用方不直接遍历全局 dict：

```python
def tool_keys() -> tuple[str, ...]: ...
def iter_tool_specs() -> tuple[ToolSpec, ...]: ...
def tool_spec(key: str) -> ToolSpec | None: ...
def config_field_keys() -> tuple[str, ...]: ...
def default_config_values() -> dict[str, str]: ...
def tool_meta_payload() -> dict[str, dict[str, str]]: ...
```

### 2. 行为 adapter：`beam/tool_adapters.py`

这个 module 负责把静态规格和具体实现绑在一起。它可以 import `discovery_claude`、`discovery_codex`、`discovery_opencode`、`usage` 里的 collector，但不应该被 `config.py` import。

建议类型：

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from .tool_specs import ToolSpec


DiscoverFn = Callable[[datetime | None], list[dict[str, Any]]]
UsageFn = Callable[[int], list[dict[str, Any]]]


@dataclass(frozen=True)
class ToolAdapter:
    spec: ToolSpec
    discover: DiscoverFn
    collect_usage: UsageFn | None = None
```

注册示例：

```python
ADAPTERS: dict[str, ToolAdapter] = {
    "claude": ToolAdapter(
        spec=TOOL_SPECS["claude"],
        discover=discover_claude,
        collect_usage=collect_claude,
    ),
    "codex": ToolAdapter(
        spec=TOOL_SPECS["codex"],
        discover=discover_codex,
        collect_usage=collect_codex,
    ),
    "opencode": ToolAdapter(
        spec=TOOL_SPECS["opencode"],
        discover=discover_opencode,
        collect_usage=collect_opencode,
    ),
}
```

对外函数：

```python
def iter_adapters() -> tuple[ToolAdapter, ...]: ...
def adapter_for(tool: str) -> ToolAdapter | None: ...
def discover_all(now: datetime | None = None) -> list[dict[str, Any]]: ...
def collect_all_usage(since_ms: int) -> list[dict[str, Any]]: ...
```

`discover_all()` 的排序不在 adapter 内做，继续由原调用方按 `updated_at` 或 UI 规则处理。每个 adapter 只负责把自己的原始 session store 转成 `discovered_task()` 的标准 dict。

### 3. Claude 发现逻辑拆出：`beam/discovery_claude.py`

当前 Claude 发现实现直接放在 `beam/discovery.py`，这会让 `tool_adapters.py` import Claude 时形成不清晰的依赖。第一步应把 Claude 专属函数搬到新文件：

从 `beam/discovery.py` 移出：

```text
discover_claude
claude_status_files
claude_status_file_has_live_pid
claude_live_process
is_claude_cli_process
claude_project_log_status
infer_claude_project_log_status
contains_claude_tool_result
first_claude_jsonl_meta
claude_prompt_for_session
latest_claude_project_log
claude_log_session_id
claude_session_log
task_notification_tool_ids
claude_running_agents
first_claude_user_prompt
claude_status
decode_claude_project_path
encode_claude_project_path
```

`beam/discovery.py` 继续 re-export 这些名字，测试里已有 `from beam.discovery import discover_claude` 的导入可以不改：

```python
from .discovery_claude import (
    claude_log_session_id,
    claude_live_process,
    ...
    discover_claude,
)
```

## 文件级改造方案

### `beam/state.py`

当前：

```python
TOOLS = ("claude", "codex", "opencode")
```

改为：

```python
from .tool_specs import tool_keys

TOOLS = tool_keys()
```

`start_task()` 继续校验 `tool in TOOLS`。这样 `bin/beam start <tool>` 和 `bin/beam watch <tool>` 自动接受新注册工具。

`seed_demo_state()` 可以暂时保留三种 demo。demo 数据不是 adapter 接入路径的一部分。

### `beam/config.py`

当前 `DEFAULTS` 和 `_DIR_KEYS` 手写三种工具。改为从 `tool_specs.py` 生成，同时保留 `default_terminal`：

```python
from .tool_specs import config_field_keys, default_config_values

DEFAULTS: dict[str, str] = {
    **default_config_values(),
    "default_terminal": "",
}

_CONFIG_FIELD_KEYS = config_field_keys()
```

`load_config()` 和 `save_config()` 中遍历 `_DIR_KEYS` 的地方改为 `_CONFIG_FIELD_KEYS`。字段的默认值仍然来自同名 key，所以用户已有的 `~/.beam/config.json` 不需要迁移。

新增通用读取函数：

```python
def config_value(key: str) -> str:
    value = load_config().get(key)
    return value if isinstance(value, str) else DEFAULTS.get(key, "")


def expanded_config_path(key: str) -> Path:
    return Path(config_value(key)).expanduser()
```

保留现有函数作为兼容层：

```python
def claude_projects_dir() -> Path:
    return expanded_config_path("claude_home") / "projects"


def claude_sessions_dir() -> Path:
    return expanded_config_path("claude_home") / "sessions"


def codex_sessions_dir() -> Path:
    return expanded_config_path("codex_home") / "sessions"


def opencode_db_path() -> Path:
    return expanded_config_path("opencode_home") / "opencode.db"
```

新 CLI 的 discovery 实现应优先使用 `expanded_config_path("<tool>_home")` 或自己的字段 key，不再要求为每个工具新增 `xxx_sessions_dir()`。

### `beam/discovery.py`

`discover_tasks()` 改为：

```python
from .tool_adapters import discover_all


def discover_tasks() -> dict[str, dict[str, Any]]:
    tasks: dict[str, dict[str, Any]] = {}
    for task in discover_all():
        if task.get("status") in ("running", "needs_input"):
            enrich_task_location(task)
        tasks[task["id"]] = task
    link_subsessions(tasks)
    return tasks
```

`link_subsessions()` 里把 Claude 专属判断改成由 spec 决定：

```python
from .tool_specs import tool_spec


def _can_parent_subsessions(tool: str) -> bool:
    spec = tool_spec(tool)
    return bool(spec and spec.can_parent_subsessions)
```

父 pid 收集逻辑从：

```python
if task.get("tool") != "claude":
    continue
```

改成：

```python
if not _can_parent_subsessions(str(task.get("tool") or "")):
    continue
```

跳过自身时从：

```python
if task.get("tool") == "claude":
    continue
```

改成跳过所有可作为父会话的任务，或者更稳妥地跳过已经被收集到 `parent_pids` 的 task id。这样未来某个 CLI 也能通过进程祖先关系挂载子会话。

### `beam/gui.py`

`TOOL_META` 改为由 specs 生成：

```python
from .tool_specs import tool_meta_payload, tool_spec

TOOL_META = tool_meta_payload()
```

`_fresh_command()` 改为：

```python
def _fresh_command(tool: str, skip_perms: bool = False) -> str:
    spec = tool_spec(tool)
    if not spec:
        return ""
    cmd = spec.commands.executable
    flag = spec.commands.skip_permission_flag if skip_perms else ""
    return f"{cmd} {flag}".strip() if flag else cmd
```

`_resume_command()` 改为：

```python
def _resume_command(tool: str, session_id: str, skip_perms: bool = False) -> str:
    spec = tool_spec(tool)
    if not spec:
        return ""
    sid = shlex.quote(session_id) if session_id else ""
    if sid and spec.commands.resume_template:
        cmd = spec.commands.resume_template.format(session_id=sid)
    else:
        cmd = spec.commands.resume_last_command
    if not cmd:
        return ""
    flag = spec.commands.skip_permission_flag if skip_perms else ""
    return f"{cmd} {flag}".strip() if flag else cmd
```

`current_tasks()` 中的发现聚合改为复用 `discover_all()`：

```python
from .tool_adapters import discover_all

discovered = {task["id"]: task for task in discover_all()}
```

`_build_snapshot()` 里返回的 `tools` 继续是 `TOOL_META`，前端不用知道 registry 的实现。

`get_settings()` 要返回字段定义：

```python
from .tool_specs import settings_fields_payload


def get_settings(self) -> dict[str, Any]:
    return {
        "config": config.load_config(),
        "defaults": dict(config.DEFAULTS),
        "fields": settings_fields_payload(),
        "terminals": available_terminals(),
    }
```

### `beam/resources/beam.html`

保留 `FALLBACK_TOOLS`，避免首次连接前空白。但设置页的 `DIR_FIELDS` 不再写死：

当前：

```javascript
const DIR_FIELDS = [
  { key: "claude_home", tool: "claude", name: "Claude Code", hint: "其下的 sessions/ 与 projects/", bg: "#fdf0ea" },
  { key: "codex_home", tool: "codex", name: "Codex", hint: "其下的 sessions/", bg: "#eafaf4" },
  { key: "opencode_home", tool: "opencode", name: "OpenCode", hint: "其下的 opencode.db", bg: "#f0f0ff" },
];
```

改为：

```javascript
function dirFields() {
  return SETTINGS.fields || [];
}
```

`renderSettings()` 使用 `dirFields().map(...)`。字段 payload 需要包含：

```json
{
  "key": "codex_home",
  "tool": "codex",
  "name": "Codex",
  "hint": "其下的 sessions/",
  "bg": "#eafaf4",
  "kind": "directory"
}
```

保存时不要假设字段 key，只收集当前 schema 里的 key：

```javascript
const updates = {};
dirFields().forEach(f => {
  updates[f.key] = $(`#set-${f.key}`).value;
});
updates.default_terminal = selectedTerminal;
```

### `beam/terminal.py`

`TOOL_PROCESS_HINTS` 从 specs 生成：

```python
from .tool_specs import process_hints_by_tool

TOOL_PROCESS_HINTS = process_hints_by_tool()
```

`find_process_for_task()` 仍然可以先保留当前行为：

```python
if not any(hint in args for hint in hints):
    continue
```

第二阶段可以把 `process_hints` 拆成 `process_names` 和 `arg_fragments`，用 `argv[0]` 精确匹配，减少误判。这个改动不阻塞 registry 落地。

Codex 和 OpenCode 的特殊 liveness helper 不需要改名。它们是 adapter implementation 的内部细节，不是通用调用方需要知道的 interface。

### `beam/usage.py`

`collect_records()` 从手写拼接改为 adapter 遍历：

```python
from .tool_adapters import collect_all_usage


if _CACHE["signature"] != signature or _CACHE.get("since_ms") != since_ms:
    records = collect_all_usage(since_ms)
    records.sort(key=lambda r: r["ts"], reverse=True)
    ...
```

`PROVIDER_LABEL` 和 `SOURCE_LABEL` 从 specs 生成，保留 fallback：

```python
from .tool_specs import provider_labels, source_labels

PROVIDER_LABEL = provider_labels()
SOURCE_LABEL = source_labels()
```

现有 `collect_claude()`、`collect_codex()`、`collect_opencode()` 不需要搬走。后续新 CLI 如果有用量统计，实现 `collect_xxx(since_ms)` 后注册到 adapter 即可；没有统计能力就传 `collect_usage=None`。

### `beam/cli.py`

不需要单独改 parser。只要 `state.TOOLS` 来自 `tool_keys()`，这里的 `choices=TOOLS` 自动更新。

### `tests/`

新增以下测试：

1. `tests/test_tool_specs.py`
   - `tool_keys()` 返回 `("claude", "codex", "opencode")`，顺序稳定。
   - `default_config_values()` 包含 `claude_home`、`codex_home`、`opencode_home`。
   - `tool_meta_payload()` 包含每个工具的 `name`、`abbr`、`color`、`source`。
   - 每个 `ToolSpec.key` 和 dict key 一致。
   - 每个 config field key 唯一。

2. `tests/test_tool_adapters.py`
   - `iter_adapters()` 覆盖所有 `tool_keys()`。
   - 每个 adapter 的 `discover(None)` 可被 monkeypatch 调用。
   - `discover_all()` 会聚合所有 adapter 返回值，不需要知道具体工具名。

3. `tests/test_config_tool_fields.py`
   - 无配置文件时 `load_config()` 返回 registry defaults。
   - 保存未知字段不污染 config。
   - 保存 registry 字段后，下次读取能返回更新值。
   - 旧字段名保持兼容，`claude_sessions_dir()` 等 wrapper 仍然返回原路径结构。

4. `tests/test_gui_settings_schema.py`
   - `BeamApi().get_settings()` 返回 `fields`。
   - `fields` 的 key 与 `config.DEFAULTS` 对齐。
   - 不要求前端硬编码三种工具。

5. `tests/test_discovery_registry.py`
   - monkeypatch `tool_adapters.ADAPTERS` 加入一个 fake adapter。
   - `discover_tasks()` 能看到 fake adapter 产生的任务。
   - fake task 的 `tool` 不在旧三种工具里时，UI 仍能生成 row。

6. 回归测试继续跑：
   - `tests/test_claude_discovery.py`
   - `tests/test_codex_discovery.py`
   - `tests/test_opencode_discovery.py`
   - `tests/test_gui_snapshot.py`

## 新 CLI 接入流程

以新增 `gemini` 为例，接入者只需要做这些事：

1. 新增 `beam/discovery_gemini.py`。

   至少实现：

   ```python
   def discover_gemini(now: datetime | None = None) -> list[dict[str, Any]]:
       ...
   ```

   返回值必须使用 `discovered_task()`，任务 id 格式统一：

   ```python
   discovered_task(
       tool="gemini",
       task_id=f"session:gemini:{session_id}",
       title=title,
       cwd=cwd,
       status=status,
       message="discovered from Gemini session store",
       updated_at=updated,
       source=str(source_path),
       pid=pid,
       status_changed_at=status_changed,
   )
   ```

   状态只使用 BEAM 已有状态集：

   ```text
   running
   needs_input
   stale
   done
   failed
   unknown
   ```

2. 在 `beam/tool_specs.py` 注册静态规格：

   ```python
   "gemini": ToolSpec(
       key="gemini",
       ui=ToolUiMeta(
           name="Gemini CLI",
           abbr="G",
           color="#4285f4",
           source="Gemini session store",
           settings_bg="#eef4ff",
       ),
       config_fields=(
           ToolConfigField(
               key="gemini_home",
               default=str(Path.home() / ".gemini"),
               label="Gemini CLI",
               hint="其下的 sessions/",
           ),
       ),
       process_hints=("gemini",),
       commands=ToolCommandSpec(
           executable="gemini",
           resume_template="gemini resume {session_id}",
           resume_last_command="gemini resume --last",
       ),
   )
   ```

3. 在 `beam/tool_adapters.py` 注册行为：

   ```python
   from .discovery_gemini import discover_gemini

   ADAPTERS["gemini"] = ToolAdapter(
       spec=TOOL_SPECS["gemini"],
       discover=discover_gemini,
       collect_usage=None,
   )
   ```

4. 如果 Gemini 有 token 统计，再实现：

   ```python
   def collect_gemini(since_ms: int) -> list[dict[str, Any]]:
       ...
   ```

   然后把 `collect_usage=None` 改成 `collect_usage=collect_gemini`。

5. 添加该 CLI 自己的发现测试，例如 `tests/test_gemini_discovery.py`。

不需要改：

```text
beam/discovery.py
beam/gui.py
beam/resources/beam.html
beam/terminal.py
beam/config.py
beam/usage.py 的聚合函数
beam/cli.py
beam/state.py 的工具列表
```

## 实施顺序

### 第 1 步：拆出 Claude discovery

目的：先去掉 `discovery.py` 里最大的工具专属实现，降低后续 registry import 风险。

改动：

1. 新建 `beam/discovery_claude.py`。
2. 从 `beam/discovery.py` 移入 Claude 专属函数。
3. `beam/discovery.py` re-export 原名字。
4. 跑 Claude discovery 测试。

验证：

```bash
pytest tests/test_claude_discovery.py tests/test_discovery_agents.py
```

### 第 2 步：新增 `tool_specs.py`

目的：把工具静态信息集中起来，但暂时不改业务行为。

改动：

1. 新增 dataclass。
2. 注册 Claude、Codex、OpenCode 的 `ToolSpec`。
3. 新增 specs 测试。
4. 暂时让旧 `TOOLS`、`TOOL_META` 继续存在，避免一次改动过大。

验证：

```bash
pytest tests/test_tool_specs.py
```

### 第 3 步：让 config 和 settings schema 走 specs

目的：新增 CLI 时设置页自动出现对应字段。

改动：

1. `beam/config.py` 的 `DEFAULTS` 和字段遍历改为来自 `tool_specs.py`。
2. `BeamApi.get_settings()` 返回 `fields`。
3. `beam/resources/beam.html` 设置页按 `SETTINGS.fields` 渲染。
4. 保留现有 `claude_sessions_dir()` 等 wrapper。

验证：

```bash
pytest tests/test_config_tool_fields.py tests/test_gui_settings_schema.py
```

手工检查：

1. 打开 GUI 设置页。
2. 三个现有路径仍然显示。
3. 修改保存后，2.5 秒刷新内生效。

### 第 4 步：新增 `tool_adapters.py`，发现聚合走 adapter

目的：消除 `discover_codex() + discover_claude() + discover_opencode()`。

改动：

1. 新增 `ToolAdapter`。
2. 注册三个现有 adapter。
3. `beam/discovery.py::discover_tasks()` 使用 `discover_all()`。
4. `BeamApi.current_tasks()` 使用同一个 `discover_all()`。

验证：

```bash
pytest tests/test_discovery_registry.py tests/test_claude_discovery.py tests/test_codex_discovery.py tests/test_opencode_discovery.py
```

### 第 5 步：GUI 命令和元信息走 specs

目的：新增 CLI 后 GUI 能显示名称、颜色、来源，并能按 adapter 声明启动/恢复。

改动：

1. `TOOL_META = tool_meta_payload()`。
2. `_fresh_command()` 使用 `ToolCommandSpec`。
3. `_resume_command()` 使用 `ToolCommandSpec`。
4. `source_label()` 保留 fallback。

验证：

```bash
pytest tests/test_gui_snapshot.py
```

手工检查：

1. 新建 Claude/Codex/OpenCode 会话。
2. 卡片名称、颜色、状态不变。
3. 右键恢复会话命令不变。
4. 权限模式启动命令不变。

### 第 6 步：terminal 和 usage 聚合走 registry

目的：清掉剩余按工具列表拼接的调用方。

改动：

1. `beam/terminal.py` 的 `TOOL_PROCESS_HINTS` 从 specs 生成。
2. `beam/usage.py::collect_records()` 使用 `collect_all_usage()`。
3. `PROVIDER_LABEL`、`SOURCE_LABEL` 从 specs 生成。

验证：

```bash
pytest tests/test_codex_discovery.py tests/test_opencode_discovery.py
pytest tests/test_gui_snapshot.py
```

如果仓库里有完整测试入口，最后跑：

```bash
pytest
```

## 兼容性要求

1. `~/.beam/config.json` 里的旧字段保持可读，不做迁移重命名。
2. 已有任务 id 不变：

   ```text
   session:claude:<id>
   session:codex:<id>
   session:opencode:<id>
   ```

3. `BeamApi.snapshot()` 返回给前端的 `tasks[]` 字段不变。
4. `BeamApi.snapshot()` 返回的 `tools` 可以增加新 key，但现有 key 的值不变。
5. `bin/beam start claude ...`、`bin/beam start codex ...`、`bin/beam start opencode ...` 继续可用。
6. Codex 的 background terminal 子项行为不变。
7. Claude 作为父会话挂载 Codex 子会话的行为不变。

## 验收标准

1. 新增一个 fake adapter，只改 `tool_specs.py`、`tool_adapters.py` 和 fake discovery 文件，`discover_tasks()` 能返回 fake session。
2. fake adapter 的任务能出现在 `BeamApi.snapshot()["tasks"]` 里，`src` 为 fake tool key。
3. fake adapter 增加一个 config field 后，`BeamApi.get_settings()["fields"]` 自动包含它。
4. 不改 `beam/resources/beam.html` 的工具列表，也能在设置页渲染 fake config field。
5. 不改 `beam/terminal.py`，fake adapter 的 `process_hints` 能被 `find_process_for_task()` 读取。
6. 不改 `beam/usage.py::collect_records()`，fake adapter 如果提供 `collect_usage`，记录能进入 usage 聚合。
7. 全量测试通过。

## 风险和处理

1. 循环 import 风险

   `config.py` 不能 import `tool_adapters.py`，因为 adapter 会 import discovery，而 discovery 会 import config。处理方式是拆分 `tool_specs.py` 和 `tool_adapters.py`：低层模块只读 specs，高层聚合才读 adapters。

2. 前端 fallback 与后端 registry 不一致

   `FALLBACK_TOOLS` 只用于首次连接前。连接成功后必须使用 snapshot 的 `tools`。设置页必须使用 `get_settings().fields`，不能再读 `FALLBACK_TOOLS` 推导字段。

3. 新工具不支持恢复

   `resume_last_command` 和 `resume_template` 都为空时，`_resume_command()` 返回空字符串。GUI 继续显示“暂不支持恢复该会话”。

4. 新工具没有 token 统计

   `collect_usage=None` 是合法状态。卡片没有 usage match 时继续显示 0 或任务自身携带的 token 值。

5. process hint 误判

   第一阶段保持现有 substring 匹配以降低改动风险。后续可以把 `process_hints` 升级成 `process_names`，按 `argv[0]` 精确匹配。

## 完成后的目录结构

预期新增和调整后的关键文件：

```text
beam/
  discovery.py
  discovery_claude.py
  discovery_codex.py
  discovery_opencode.py
  tool_specs.py
  tool_adapters.py
  config.py
  gui.py
  terminal.py
  usage.py
tests/
  test_tool_specs.py
  test_tool_adapters.py
  test_config_tool_fields.py
  test_gui_settings_schema.py
  test_discovery_registry.py
docs/
  01-cli-adapter-registry/
    PLAN.md
```
