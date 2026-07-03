# BEAM

[English](README.md) | 中文

面向本地编码 Agent 任务的小型状态面板。

第一版使用 JSON 状态文件 + pywebview GUI，刻意保持简单：agent 包装脚本创建任务实例、更新状态，GUI 定时刷新。

## 运行 GUI

```bash
./bin/beam-gui
```

默认 GUI 还会扫描本地会话存储：

- `~/.codex/sessions`
- `~/.claude/sessions` 和 `~/.claude/projects`
- `~/.local/share/opencode/opencode.db`

发现的会话是只读估计。状态从最近的会话事件推断：完成的回合显示为 `needs_input`，活跃的工具调用或新的用户提示显示为 `running`。Claude 的实时会话 JSON 含 `pid/status`，所以该文件存在时 Claude 状态更准确。

Codex 会话不带 pid，所以存活状态从 rollout 文件句柄读取。活跃的 codex 进程会保持当前 `.jsonl` 打开，也可能为了读取上下文继续持有较旧的 resumed-from rollout；当同一个 pid 持有多个 rollout 时，BEAM 只把该 pid 最近修改的 rollout 视为 live。状态按优先级解析：

1. 出现错误事件 → `failed`。
2. 非交互会话（`source == "mcp"`，例如 Claude Code 的后台代码审查 —— 无人参与）完成回合 → `done`，即使 codex app-server 仍持有文件。
3. 没有进程持有 rollout 文件，或只作为旧上下文文件被持有 → `stale`。
4. 否则按推断的事件状态 → `running` / `needs_input`。

从打开的文件句柄解析存活状态还能得到真实 pid，所以活跃 codex 会话的终端 app（Ghostty / iTerm2 / Terminal）能被精确识别，而非靠 cwd 猜测。

当运行中的 Codex 回合把 `exec_command` 留在后台继续执行时，卡片会把它显示成缩进的后台终端子 item；等 Codex 记录该终端 session 退出后，子 item 会消失。

当运行中的 Claude 会话扇出子 agent（并行 `Agent`/`Task` 工具调用）时，卡片显示 `N 个 agent` 徽标，只统计当前正在执行的子 agent（已派生但结果尚未返回的 `Agent`/`Task`）。挂起的主 agent 和已完成的 agent 不计入，所以徽标反映当前并发数，随扇出收尾而消失。

当 Claude Code 通过工具启动另一个 CLI —— 例如通过 MCP server 运行 codex 做后台审查 —— 该 codex rollout 由 Claude 进程的后代进程持有打开。面板沿每个会话的持有者 pid 向上走进程树，当某个祖先匹配到活跃 Claude 会话的 pid 时，就把该 codex 会话嵌套在那张 Claude 卡片下（缩进，父卡片带 `N 子会话` 徽标），而不是作为独立卡片列出。直接从终端启动的交互式 codex 会话没有 Claude 祖先，所以保持顶层。链接需要活跃的持有者 pid，所以子项只在其 rollout 仍被持有时嵌套；已关闭的会话回退到顶层。和任何已结束会话一样，`done` 的子会话在切换「显示已结束」前隐藏。

状态颜色：

- 黄色：运行中
- 绿色：等待输入
- 红色：失败
- 灰色：完成/结束/过期/未知

以演示数据打开：

```bash
./bin/beam-gui --demo
```

清除演示数据：

```bash
./bin/beam clear --demo
```

状态文件位于：

```text
~/.beam/state.json
```

测试时覆盖它：

```bash
BEAM_STATE=/tmp/beam.json ./bin/beam-gui
```

## CLI

创建演示数据：

```bash
./bin/beam demo
```

开始/更新/完成一个任务：

```bash
TASK_ID=$(./bin/beam start claude "修复登录 bug")
./bin/beam update "$TASK_ID" running "正在运行测试"
./bin/beam finish "$TASK_ID" done "完成"
```

把任意命令作为被追踪的任务运行：

```bash
./bin/beam-watch claude "运行测试" -- pytest
```

特定 Agent 的包装脚本：

```bash
./bin/claude-watch "修复登录 bug" --print
./bin/codex-watch "修复类型错误" exec "npm test"
./bin/opencode-watch "整理 README"
```

列出当前状态：

```bash
./bin/beam list
```

列出发现的会话：

```bash
./bin/beam discover
```

清除已完成任务：

```bash
./bin/beam clear
```

清除全部：

```bash
./bin/beam clear --all
```

## Python 要求

推荐 Python 3.13。两个启动脚本会按顺序自动探测解释器：

```text
$BEAM_PYTHON                   # 显式覆盖（若设置）
.venv/bin/python               # 仅 beam-gui（持有 pywebview）
/opt/homebrew/opt/python@3.13/bin/python3.13   # Apple Silicon Homebrew
/usr/local/opt/python@3.13/bin/python3.13      # Intel Homebrew
python3.13 / python3           # PATH 上的任意一个
```

第一个找到的胜出。你可以覆盖任一脚本：

```bash
BEAM_PYTHON=/path/to/python ./bin/beam-gui
```

安装 GUI 依赖：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## 打包（macOS .app）

GUI 通过 [py2app] 打包成独立、已签名的 `BEAM.app`。构建由 `packaging/setup.py`（py2app 配置）、`packaging/beam_app.py`（GUI 入口）和 `scripts/` 下的辅助脚本驱动。应用图标来自 `assets/BEAM.icns`。

发布打包使用 `./scripts/build-release.sh`。它会一次生成两个可分发包，并用文件名区分架构：

- `dist/BEAM-macos-intel-v0.1.1.zip`：通过 `scripts/build.sh` 构建，仅 x86_64，仅适用于 Intel Mac。
- `dist/BEAM-macos-universal-v0.1.1.zip`：通过 `scripts/build-universal.sh` 构建，universal2，同时适用于 Intel 和 Apple 芯片 Mac。

### 发布构建（同时生成两个包）

发布脚本会先构建 Intel-only 包并归档，再构建 universal2 包并归档。每个压缩包内部的应用仍叫 `BEAM.app`；压缩包文件名和父目录负责区分目标架构。

```bash
./scripts/build-release.sh                   # -> dist/BEAM-macos-*.zip
```

### Intel-only 构建

使用项目的 x86_64 `.venv`，结果只适用于 Intel Mac：

```bash
.venv/bin/python -m pip install py2app     # 一次性
./scripts/build.sh                          # -> dist/BEAM.app（已签名）
./scripts/build.sh -A                       # alias/dev 构建：快，仅本机可用
```

### 通用包构建（Intel + Apple 芯片原生）

`universal2` 包在两种架构上都原生运行。它需要一个 **universal2 解释器**（项目 `.venv` 是单架构的），所以这里用从 [python.org] universal2 框架 Python 建的独立 `.venv-u2`。

一次性：安装 python.org 的 universal2 Python 3.13（即「macOS 64-bit universal2 installer」的 `.pkg`）：

```bash
sudo installer -pkg /path/to/python-3.13.x-macos11.pkg -target /
```

然后构建 —— `scripts/build-universal.sh` 会创建 `.venv-u2`、安装 universal2 wheels，并以 `--arch universal2` 运行 py2app：

```bash
./scripts/build-universal.sh                # -> dist/BEAM.app（x86_64 + arm64）
```

### 构建做了什么

`scripts/build.sh` 清理 `build/ dist/`，运行 py2app，然后对 bundle 做 **ad-hoc 代码签名**（`codesign --sign -`）。签名是必需的：未签名的 bundle 通过 Finder/Spotlight 启动会报「应用程序"聚焦"没有权限打开"(null)"」。签名存储在 bundle 内部，所以移动 app 后依然有效。每次运行都会打印结果架构（`lipo -archs`）。

`scripts/build-release.sh` 会在下一次构建清理 `dist/` 前，把当前构建归档成带架构名的 zip，因此两个包不会互相覆盖。

构建开关：

```bash
BEAM_RELEASE_VERSION=0.1.1 ./scripts/build-release.sh
BEAM_PYTHON=/path/to/python ./scripts/build.sh
```

### 安装

```bash
unzip dist/BEAM-macos-universal-v0.1.1.zip
cp -R BEAM-macos-universal-v0.1.1/BEAM.app /Applications/
```

如果安装 Intel-only 包，则改为解压 `dist/BEAM-macos-intel-v0.1.1.zip`。

首次启动会请求一次「控制 System Events」权限 —— 面板用它把窗口置前（见 `beam/gui_focus.py` 的 `focus_on_launch`）。点允许。要分发到你自己以外的 Mac，需要 Apple Developer 签名 + 公证（ad-hoc 签名只在构建机上通过 Gatekeeper）。

[py2app]: https://py2app.readthedocs.io/
[python.org]: https://www.python.org/downloads/macos/

## 当前范围

已构建：

- 单任务状态模型
- start/update/finish/list/clear/demo 的 CLI
- 通用命令监视器
- Claude/Codex/OpenCode 包装脚本
- 带状态汇总、筛选、折叠、工具/项目分组的 pywebview GUI
- 对死掉的本地运行进程做过期检测
- 打包成已签名的 Intel-only 与 universal2 macOS 发布 zip（py2app）

尚未构建：

- macOS 菜单栏集成
- 登录时启动
- 通知
- 持久化用户设置 UI
