# CLAUDE.md

面向 AI 编码工具（Claude Code、Codex 等）在本仓库工作的指引。

## 项目概述

BEAM 是一个**本地编码 agent 任务状态面板**，用来追踪 Claude / Codex / OpenCode
的会话状态。

- **架构**：JSON 状态文件（`~/.beam/state.json`）+ pywebview GUI，GUI 定时刷新。
- **会话发现是只读估算**：从各 agent 的本地 session store 推断状态，不写回、不干预
  agent 本身。
- agent 包装脚本负责创建任务实例、更新状态，GUI 周期性刷新展示。

## 技术栈

- **语言**：Python 3.13（推荐）。
- **GUI**：pywebview（`>=5.0`）。前端是**单个 HTML 文件** `beam/resources/beam.html`，
  纯 HTML/CSS/JS，**没有前端框架、没有打包步骤**。
- **测试**：pytest。
- **打包**：py2app → 签名的 macOS `.app`。
- **平台**：以 macOS 为主（窗口聚焦、终端识别、打包都是 macOS 专有能力）。

## 目录 / 模块结构

- `beam/`：主包
  - `cli.py`：CLI 入口（`beam` 命令）
  - `gui.py`：pywebview GUI
  - `gui_focus.py`：macOS 窗口聚焦
  - `state.py`：状态模型（读写 `~/.beam/state.json`）
  - `config.py`：配置
  - `usage.py`：token / 用量计量
  - `terminal.py`：终端应用识别
  - `discovery.py` / `discovery_core.py` / `discovery_codex.py` /
    `discovery_opencode.py`：各 agent 的会话发现
  - `resources/beam.html`：单文件前端
- `bin/`：启动脚本（`beam`、`beam-gui`、`*-watch`）
- `scripts/`：构建脚本（`build.sh` / `build-universal.sh` / `build-release.sh`）
- `packaging/`：py2app 配置（`setup.py`、`beam_app.py`）
- `tests/`：pytest 测试
- `docs/`：带数字前缀顺序命名的方案文档

## 常用命令

```bash
# 运行 GUI（加 --demo 用演示数据）
./bin/beam-gui
./bin/beam-gui --demo

# 跑测试
pytest                                  # 或 .venv/bin/python -m pytest

# 安装依赖
.venv/bin/python -m pip install -r requirements.txt

# 打包（默认用 universal2，见下方约定）
./scripts/build-universal.sh
```

## 关键约定 / 易踩的坑

- **两个 venv 别混**：`.venv` 是 x86_64，装了 pywebview 供 GUI 运行；`.venv-u2` 是
  universal2，仅用于打包。
- **打包默认用 `build-universal.sh`**（universal2，Intel + Apple silicon），
  **不要**用 `build.sh`（仅 x86_64）。
- **测试要隔离状态**：`--smoke` / `--demo` 会把演示数据写进**真实的**
  `~/.beam/state.json`。测试或试跑前用 `BEAM_STATE=/tmp/beam.json` 指向临时文件隔离，
  避免污染真实状态。
- **产品 UI 是中文**（如「N 个 agent」「N 子会话」等徽章文案）。改动时不要把中文界面
  文案误"修"成英文。
- Python 解释器探测顺序可用环境变量 `$BEAM_PYTHON` 覆盖。
- `docs/` 下的方案文件夹用数字前缀顺序命名（如 `01-...`、`02-...`），新增时沿用。

## 提交信息规范（Commit Message Convention）

所有提交信息**必须用英文**书写，并遵循
[Conventional Commits](https://www.conventionalcommits.org/) 格式。这样无论由哪个
工具或贡献者生成，历史都能保持一致。

### 格式

```
<type>(<scope>): <subject>

<body>

<footer>
```

只有第一行（`<type>(<scope>): <subject>`）是必需的。

### 规则

- **语言**：subject、body、footer 一律**英文**。
- **type**：小写，取自下方白名单。
- **scope**：可选，小写，标明改动区域（如 `gui`、`codex`、`opencode`、`usage`、
  `build`）。能增加清晰度时就带上。
- **subject**：
  - 祈使句（"add"、"fix"、"remove"，不用 "added" / "fixes"）。
  - 首字母小写，结尾不加句号。
  - 控制在 72 字符以内。
- **body**（可选）：说明**做了什么、为什么**，而不是**怎么做**。约 72 字符换行。
- **footer**（可选）：关联 issue（`Closes #12`），或标注 `BREAKING CHANGE:`。

### type 白名单

| type       | 用于                                         |
| ---------- | -------------------------------------------- |
| `feat`     | 新功能                                       |
| `fix`      | 修复 bug                                     |
| `docs`     | 仅文档改动                                   |
| `refactor` | 既不修 bug 也不加功能的代码调整              |
| `perf`     | 性能优化                                     |
| `test`     | 新增或修正测试                               |
| `build`    | 构建系统、打包、依赖                         |
| `chore`    | 维护、工具、版本号提升                       |
| `style`    | 仅格式调整，不改变代码行为                   |
| `revert`   | 回滚某次提交                                 |

### 示例

```
feat(gui): add project group rename via alias
fix(codex): treat empty opening turn as in-progress, not waiting
fix(usage): align token metering with Claude Code context window
docs: add CLI adapter registry plan
chore: bump version to 0.1.1
```

### 禁止

- 不要用中文或中英混杂书写提交信息。
- 不要使用没有 `type:` 前缀的自由句式
  （如 `Fix tab bar text rendering` → 应写作 `fix(gui): fix tab bar text rendering`）。
- 不要让 subject 首字母大写，也不要以句号结尾。
