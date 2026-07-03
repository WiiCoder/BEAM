# BEAM 后续产品开发路线

## 背景

BEAM 现在是一个面向本地编码 Agent 任务的小型状态面板。当前版本是 `0.1.1`，代码里已经具备这些能力：

- `beam/cli.py` 提供 `start/update/finish/watch/list/discover/clear/prune/path` 等 CLI。
- `beam/gui.py` 与 `beam/resources/beam.html` 提供 pywebview GUI、任务卡片、项目分组、统计视图、设置页和右键操作。
- `beam/discovery.py`、`beam/discovery_codex.py`、`beam/discovery_opencode.py` 能发现 Claude Code、Codex、OpenCode 本地会话。
- `beam/usage.py` 能从本地会话日志聚合 token、cost、provider、model 和 request log。
- `scripts/build-release.sh`、`packaging/setup.py` 能构建 Intel-only 与 universal2 的 macOS `.app` zip。

README 里明确尚未完成的产品能力是：macOS 菜单栏集成、登录时启动、通知、持久化用户设置 UI。代码实际已经有设置页雏形，但字段仍写死在前后端；所以后续路线不应把“设置页”当作从零开发，而应把它升级成 schema 驱动、可扩展、可引导的设置体验。

## 产品定位

BEAM 的短期定位：本机 AI 编程代理的任务雷达。它不替代 Claude Code、Codex 或 OpenCode，而是让用户知道：

1. 哪些代理正在运行。
2. 哪些代理需要自己接管。
3. 哪些代理失败或结束了。
4. 哪个项目里发生了什么。
5. 当前本机 AI 使用量和成本大概是多少。

后续开发优先级应围绕“减少用户轮询终端的次数”排序，而不是优先扩展复杂项目管理功能。

## 路线原则

1. 先稳底座，再加入口。
   现有工具接入点分散在 `state/config/discovery/gui/terminal/usage/html` 中。先完成 adapter registry，后续新 CLI、通知、设置字段、用量统计才不会继续扩散硬编码。

2. 优先做本机体验，不急着做云同步。
   BEAM 当前价值来自本地会话 store 和本机进程状态。同步、多设备、团队视图先不进入近期路线。

3. 每个版本只交付一个明确用户价值。
   技术重构版本也必须有产品验收：例如“新增一个 CLI 不需要改 GUI 主流程”。

4. 不破坏当前只读发现模型。
   发现 Claude/Codex/OpenCode 会话应继续只读读取本地文件或 SQLite，不主动改写第三方会话 store。

## 技术栈适配结论

当前技术栈和产品路线没有根本冲突。Python 3.13、`pywebview`、本地 HTML/JS、`py2app`、PyObjC、JSON/SQLite 只读扫描，适合 BEAM 作为 macOS-first 的本机 Agent 状态面板。

真正需要提前验证的是 macOS 原生常驻能力：菜单栏 status item、close-to-hide、通知权限、登录时启动、正式签名公证后的权限行为。这些能力不是现有 `pywebview` 窗口模型天然覆盖的，所以路线中新增 `0.2.5` 技术验证阶段。验证通过后继续单进程方案；验证失败时改为轻量菜单栏 helper + 按需打开主 GUI 的双进程方案。

路线的边界也需要保持清晰：

- 近期只做 macOS，不承诺 Windows/Linux。
- 近期只做本机，不做云同步。
- 近期只读第三方 session store，不改写 Claude/Codex/OpenCode 数据。
- 近期不做插件市场，只做代码内 adapter registry。

## 阶段 0：当前基线整理

目标版本：`0.1.x`

目标：把当前能发布的最小产品状态固定下来，避免后续阶段边修边猜。

范围：

- 更新 README 的“当前范围”，把已经存在的设置页、统计视图、项目别名、右键操作写清楚。
- 补一份 release checklist，覆盖版本号、Intel-only zip、universal2 zip、首次启动权限提示和安装步骤。
- 确认 `beam/__init__.py`、`packaging/setup.py`、README 示例中的版本号同步。
- 明确 `~/.beam/config.json`、`~/.beam/state.json`、`~/.beam/pricing.json` 的兼容承诺。

建议文件：

- `README.md`
- `README.zh-CN.md`
- `packaging/setup.py`
- `beam/__init__.py`
- `docs/03-release-checklist/PLAN.md`

验收标准：

- 用户能按 README 从 zip 安装并首次启动。
- README 中不再把已存在的设置页描述为“尚未构建”。
- release checklist 可以被另一位开发者照着执行，不需要读脚本源码。

## 阶段 1：CLI Adapter Registry

目标版本：`0.2.0`

目标：把 Claude、Codex、OpenCode 的通用接入信息收敛到 registry，新增 CLI 时不再改多个主流程。

范围：

- 执行 `docs/01-cli-adapter-registry/PLAN.md`。
- 新增 `beam/tool_specs.py`，集中声明工具 key、展示元信息、配置字段、进程 hint、启动/恢复命令。
- 新增 `beam/tool_adapters.py`，集中注册 `discover` 与 `collect_usage`。
- 从 `beam/discovery.py` 拆出 Claude 专属发现逻辑到 `beam/discovery_claude.py`。
- 让 `beam/config.py`、`beam/gui.py`、`beam/terminal.py`、`beam/usage.py` 使用 registry。
- 让设置页字段由 `BeamApi.get_settings()["fields"]` 返回，替代 `beam/resources/beam.html` 中的 `DIR_FIELDS`。

非目标：

- 不做外部插件加载。
- 不新增真实第四个 CLI。
- 不改变现有三种工具的状态语义、task id、展示文案和恢复命令。

验收标准：

- 只新增 fake adapter、fake spec、fake discovery 文件，`discover_tasks()` 能返回 fake session。
- fake task 能出现在 `BeamApi.snapshot()["tasks"]`。
- fake config field 能自动出现在设置页。
- 不修改 `beam/resources/beam.html` 工具列表也能渲染 fake field。
- `pytest` 全量通过。

## 阶段 2：macOS 原生能力技术验证

目标版本：`0.2.5`

目标：在继续投入菜单栏、通知、登录时启动前，验证当前技术栈能否稳定承载 macOS 常驻体验。

用户价值：

- 避免在 `0.3.0` 之后才发现 `pywebview` event loop、Cocoa status item、通知权限或打包权限存在结构性冲突。
- 为后续阶段选定明确架构：单进程 `.app`，或菜单栏 helper + 主窗口进程。

范围：

- 建一个最小 `NSStatusItem` prototype，和当前 `webview.start(...)` 在同一进程内运行。
- 验证菜单项能调用 Python 方法显示/隐藏现有 pywebview 窗口。
- 验证窗口 close-to-hide，而不是关闭后进程退出。
- 验证 `.app` 打包后菜单栏图标、显示窗口、退出菜单可用。
- 验证通知权限请求和发送最小通知可用。
- 验证登录时启动的可行路径，不要求完整设置 UI。
- 产出一份 ADR：继续单进程，还是切成 helper + GUI 双进程。

建议文件：

- `prototypes/macos_status_item.py`
- `beam/macos_status.py`
- `beam/gui.py`
- 新增 `tests/test_macos_status.py`，把可测试的菜单状态构建逻辑拆成纯函数。
- `docs/04-macos-runtime/ADR.md`

验收标准：

- 开发模式和 py2app 包内都能看到菜单栏图标。
- 菜单能显示/隐藏窗口并退出进程。
- close-to-hide 不破坏 `--smoke` 测试入口。
- 最小通知能发出，权限失败时不会崩。
- ADR 明确后续采用的架构和放弃的方案。

## 阶段 3：菜单栏常驻和窗口生命周期

目标版本：`0.3.0`

目标：让 BEAM 从“打开一个窗口看状态”变成“常驻在 macOS 菜单栏的任务雷达”。

用户价值：

- 用户不需要保持 BEAM 主窗口一直打开。
- 菜单栏能直接看到运行中、等待输入、失败数量。
- 点击菜单栏图标可以快速显示或隐藏主窗口。

范围：

- 按 `docs/04-macos-runtime/ADR.md` 的结论实现菜单栏常驻。
- 菜单项至少包含：显示/隐藏 BEAM、运行中数量、等待输入数量、失败数量、打开设置、退出。
- 主窗口关闭时默认隐藏到菜单栏，而不是直接退出进程。
- 菜单栏状态只读取 `BeamApi.snapshot()` 的缓存结果，不重复做 discovery。
- 保留 `./bin/beam-gui --smoke` 的测试入口。
- 打包时确认菜单栏图标资源能进入 `.app`。

建议文件：

- `beam/gui.py`
- `beam/macos_status.py`
- `beam/resources/beam.html`
- `packaging/setup.py`
- `tests/test_gui_snapshot.py`
- `tests/test_macos_status.py`

验收标准：

- 启动 `.app` 后菜单栏出现 BEAM 图标。
- 关闭窗口后进程仍在，菜单栏可重新打开窗口。
- 退出菜单能干净结束进程。
- 菜单数量和主窗口 summary 数量一致。
- `pytest` 和 GUI smoke test 通过。

## 阶段 4：登录时启动和首次启动引导

目标版本：`0.4.0`

目标：让 BEAM 成为“装好后自动在后台工作”的工具，而不是每次手动启动。

用户价值：

- 用户开机后自动获得会话状态监控。
- 首次打开时能确认 Claude/Codex/OpenCode 路径、默认终端和权限状态。
- 当路径不存在或工具未安装时，界面给出明确状态，不静默空白。

范围：

- 设置页增加 `登录时启动` 开关。
- 用 macOS Login Items 或 LaunchAgent 实现开机启动。
- 首次启动引导检查：
  - `claude_home`
  - `codex_home`
  - `opencode_home`
  - 默认终端选择
  - BEAM 配置目录可写性
- 设置页显示每个工具的“可读取/未找到/权限不足”状态。
- 保存设置后触发一次后台刷新，不要求等 2.5 秒轮询。

建议文件：

- `beam/config.py`
- `beam/gui.py`
- `beam/resources/beam.html`
- `beam/login_item.py`
- `beam/discovery_core.py`
- `tests/test_config_tool_fields.py`
- 新增 `tests/test_login_item.py`

验收标准：

- 设置页可以打开/关闭登录时启动。
- 重启或重新登录后 BEAM 能自动启动到菜单栏。
- 工具路径错误时，设置页能指出具体字段。
- 不安装 OpenCode 时，Claude 和 Codex 仍能正常显示。
- 删除 `~/.beam/config.json` 后首次启动可以恢复默认设置。

## 阶段 5：通知和注意力工作流

目标版本：`0.5.0`

目标：当代理需要用户介入时，BEAM 主动提醒，而不是只在面板里显示。

用户价值：

- 用户可以让长任务在后台跑，只有需要输入、失败或长时间卡住时才被打断。
- 通知点击后能回到对应会话或项目。

通知事件：

- `needs_input`：会话等待用户输入。
- `failed`：会话失败。
- `done`：只对用户显式追踪的 watch/background task 默认开启；普通结束会话默认关闭。
- `long_running`：运行超过用户设置阈值仍未产出状态变化。
- `background_agent_done`：Claude 子 agent 通过 `<task-notification>` 完成时可选提醒。

范围：

- 新增 `beam/notifications.py`。
- 保存通知偏好到 `~/.beam/config.json`。
- 设置页提供通知开关和 long-running 阈值。
- 通知去重：同一个 task 的同一个状态转换只通知一次。
- 通知点击行为：优先恢复/聚焦会话终端，失败时打开主窗口并高亮卡片。

建议文件：

- `beam/gui.py`
- `beam/config.py`
- `beam/notifications.py`
- `beam/resources/beam.html`
- `beam/discovery.py`
- `tests/test_discovery_agents.py`
- 新增 `tests/test_notifications.py`

验收标准：

- 从 `running` 变为 `needs_input` 时发送一次通知。
- 刷新轮询不会重复发送同一条通知。
- 用户关闭某类通知后立即生效。
- 点击通知能打开 BEAM 或聚焦终端。
- GUI smoke test 通过。

## 阶段 6：可用性、可靠性和本地数据安全

目标版本：`0.6.0`

目标：降低日常使用中的误报、卡顿、数据损坏和难诊断问题。

范围：

- 增加 diagnostics 页面或命令，输出：
  - BEAM 版本
  - 配置路径
  - 三个工具路径是否存在
  - 最近 discovery 耗时
  - 最近 usage 聚合耗时
  - 最近异常摘要
- 将 `BeamApi._build_snapshot()` 的异常从静默吞掉改为记录到诊断状态。
- 对 `usage.py` 的 SQLite 和 JSONL 解析错误做可观测记录，但继续保持 UI 不崩。
- 增加 snapshot 性能预算测试，避免首屏或 2.5 秒刷新被慢查询拖垮。
- 对 `terminal.py` 的进程定位误判提供可解释字段，例如 `terminal_resolution_source`。
- 把 `config.py` 和 `usage.py` 的配置/价格写入改成与 `state.py` 一致的临时文件 + replace 原子写。
- 增加 `privacy_mode` 配置：隐藏 prompt/title、项目绝对路径和 request log 明细，只保留状态计数。
- 增加“清除本地缓存/价格/别名”的设置入口，但不删除第三方 CLI 的 session store。

建议文件：

- `beam/gui.py`
- `beam/usage.py`
- `beam/terminal.py`
- `beam/diagnostics.py`
- `beam/resources/beam.html`
- 新增 `tests/test_diagnostics.py`
- 新增 `tests/test_config_atomic_write.py`
- 新增 `tests/test_privacy_mode.py`

验收标准：

- 设置或诊断页能看到最近一次 discovery/usage 错误。
- session store 损坏时 GUI 仍能启动。
- 大量历史日志存在时，主窗口轮询不明显阻塞。
- `beam discover` 对单个工具失败时仍返回其他工具结果，并在 JSON 中带 warning。
- 配置和价格保存中断时，不会留下半截 JSON 导致启动失败。
- 开启 `privacy_mode` 后，主列表和统计页不展示 prompt、绝对路径和 request log 明细。

## 阶段 7：前端可维护性和 UI 测试基线

目标版本：`0.6.5`

目标：在继续增加 onboarding、通知设置、诊断页和统计筛选前，控制单文件 HTML/JS 的复杂度。

背景：

当前 `beam/resources/beam.html` 同时承载样式、列表渲染、统计、设置、右键菜单和 pywebview bridge。短期迭代可以接受，但继续叠加功能会增加回归风险。

范围：

- 不引入完整前端构建链，优先保持打包简单。
- 在单文件内按模块边界整理 JS：snapshot/list、stats、settings、context menu、bridge、formatters。
- 把稳定的纯函数抽到可单测的 Python 或独立 JS 片段，例如字段 schema、过滤排序、统计格式化。
- 增加一组 GUI HTML 合约测试：检查关键按钮、pywebview API 名称、设置字段容器、统计容器、context menu 分支。
- 评估是否需要在 `0.8.0` 前引入轻量构建步骤；默认不引入。

建议文件：

- `beam/resources/beam.html`
- `tests/test_gui_snapshot.py`
- 新增 `tests/test_gui_html_contract.py`

验收标准：

- 不改变 UI 行为的前提下，HTML 合约测试覆盖主要 pywebview API 调用点。
- 后续新增设置项不需要复制多处 DOM 拼接逻辑。
- `py2app` 资源打包仍只需要包含 `beam.html`，或 ADR 明确新增资源打包方式。

## 阶段 8：新增 CLI 接入和扩展验证

目标版本：`0.7.0`

目标：用一个真实第四方 CLI 验证 adapter registry 的扩展性。

候选 CLI：

- Gemini CLI
- Aider
- Goose
- 自研内部 Agent CLI

选择标准：

- 本地 session store 可读。
- 能推断 cwd、title、status、updated_at。
- 能启动新会话，最好能恢复已有会话。
- 不需要联网 API 才能展示基础状态。

范围：

- 新增 `beam/discovery_<tool>.py`。
- 在 `beam/tool_specs.py` 注册静态规格。
- 在 `beam/tool_adapters.py` 注册 discover 和可选 usage collector。
- 增加该工具的发现测试、配置测试、GUI snapshot 测试。
- README 增加支持矩阵。

验收标准：

- 新 CLI 的接入不修改 `beam/gui.py` 主流程。
- 新 CLI 的配置字段自动出现在设置页。
- 新 CLI 的任务卡片使用 registry 中的名称、颜色、来源。
- 不支持恢复时，GUI 给出明确“不支持恢复”信息。

## 阶段 9：发布质量和分发

目标版本：`0.8.0`

目标：从“可以自己构建安装”推进到“可以交给其他 Mac 用户安装试用”。

范围：

- 明确 Apple Developer 签名和 notarization 流程。
- 构建产物加入 checksum。
- release script 校验：
  - `beam.__version__`
  - `CFBundleShortVersionString`
  - README 示例版本
  - zip 文件名版本
- 增加 `--version` 到 GUI 或 About 页面。
- 建立 changelog。

建议文件：

- `scripts/build-release.sh`
- `scripts/build.sh`
- `scripts/build-universal.sh`
- `packaging/setup.py`
- `beam/__init__.py`
- `README.md`
- `README.zh-CN.md`
- `CHANGELOG.md`

验收标准：

- 一条命令能构建、签名、公证、归档 release 包。
- release 包在另一台 Mac 首次打开不会被 Gatekeeper 阻止。
- About/设置页能显示版本号。
- release 说明包含新增能力、已知问题和安装步骤。

## 阶段 10：使用数据闭环

目标版本：`0.9.0`

目标：让 BEAM 不只显示“现在什么在跑”，还能回答“最近 AI 编码代理怎么被使用”。

范围：

- 统计页增加按项目、工具、模型、日期的筛选组合。
- 增加 project-level token/cost rollup。
- 增加“最近失败/等待输入最多的项目”视图。
- 增加导出 CSV 或 JSON。
- 可选：为每个项目设置成本预算提醒。

建议文件：

- `beam/usage.py`
- `beam/gui.py`
- `beam/resources/beam.html`
- 新增 `tests/test_usage_rollups.py`

验收标准：

- 用户能查看某个项目在今天、本周、本月的 token 和 cost。
- 导出结果与 UI 聚合数字一致。
- 统计页在没有 usage 数据时显示空状态，而不是错误。

## 阶段 11：1.0 稳定版

目标版本：`1.0.0`

目标：锁定本地单机产品的稳定契约。

1.0 范围：

- 菜单栏常驻。
- 登录时启动。
- 通知。
- Claude/Codex/OpenCode 加至少一个真实第四方 CLI。
- 设置 schema 化。
- 可诊断、可打包、可签名公证。
- README、CHANGELOG、release checklist 完整。

1.0 非目标：

- 云同步。
- 团队协作后台。
- 修改第三方 Agent session store。
- 内置 AI 任务编排器。
- 插件市场。

验收标准：

- 干净 Mac 上安装后，用户可以在 5 分钟内看到至少一个本地 Agent 会话。
- 关闭主窗口后 BEAM 仍在菜单栏工作。
- 会话等待输入时能通知用户。
- 发现、统计、设置任一子系统失败时，GUI 不崩溃，诊断页能给出原因。
- 全量测试通过，release checklist 通过。

## 推荐执行顺序

1. 先做阶段 0，修正文档基线和 release checklist。
2. 接着做阶段 1，完成 adapter registry。这个阶段会降低后续每个功能的改动成本。
3. 做阶段 2 的 macOS 原生能力技术验证，先决定单进程还是 helper + GUI。
4. 再做阶段 3 和阶段 4，把 BEAM 变成常驻、可开机启动的工具。
5. 然后做阶段 5，让产品真正减少用户盯终端的时间。
6. 阶段 6 必须在对外扩大试用前完成，避免错误不可见和本地配置损坏。
7. 阶段 7 控制 UI 复杂度，给后续设置、诊断和统计扩展留出维护空间。
8. 阶段 8 用真实新 CLI 验证扩展性。
9. 阶段 9 和阶段 10 面向外部分发和长期使用。
10. 最后收敛到 `1.0.0`。

## 近期三周建议

如果按一周一个小版本推进：

第 1 周：

- 完成阶段 0。
- 开始阶段 1 的第 1-3 步：拆 Claude discovery、增加 `tool_specs.py`、让 config/settings schema 走 specs。

第 2 周：

- 完成阶段 1 的 adapter 聚合、GUI 元信息、terminal、usage registry 化。
- 补齐 registry 测试。

第 3 周：

- 做阶段 2 的 macOS 原生能力技术验证。
- 产出 `docs/04-macos-runtime/ADR.md`。
- 如果验证通过，开始阶段 3 的菜单栏最小版本：counts、打开窗口、退出。

三周结束时，BEAM 应该达到 `0.2.5` 或 `0.3.0`：底座可扩展，并且菜单栏技术路线已经被验证；如果验证顺利，可以同时完成菜单栏 MVP。

## 风险

1. macOS 菜单栏和 pywebview event loop 冲突。
   处理：阶段 2 单独 spike。验证失败时改为菜单栏 helper + 主 GUI 双进程，而不是强行把所有能力塞进 `webview.start(...)`。

2. 通知权限和点击回调差异。
   处理：先交付“通知能发出并去重”，点击直达终端作为第二步增强。

3. 外部分发签名和公证耗时。
   处理：不要等到 `1.0.0` 才做；在 `0.8.0` 单独作为发布质量阶段处理。

4. 新 CLI session store 不稳定。
   处理：阶段 6 只承诺一个真实 CLI；如果候选 CLI 数据结构变化频繁，优先接入内部可控 CLI 或保留为 experimental。

5. usage 聚合拖慢 UI。
   处理：继续保持 `BeamApi.snapshot()` 快速返回缓存；usage 聚合要有签名缓存和耗时诊断。

6. 单文件 HTML 复杂度继续上升。
   处理：阶段 7 先做模块化整理和 HTML 合约测试；只有在复杂度继续上升时才引入构建链。

7. 本地日志包含敏感信息。
   处理：默认不联网、不上传；增加 `privacy_mode`；导出统计时明确包含哪些字段。

8. 状态误判降低用户信任。
   处理：对推断状态增加诊断来源和 confidence 字段；无法确认时宁可显示 `unknown/stale`，不要假装精确。

9. 配置和价格文件写入中断导致 JSON 损坏。
   处理：复用 `state.py` 的临时文件 + replace 写入策略，读失败时保留默认值并写 diagnostics。

## 产品成功指标

近期指标：

- 从启动 BEAM 到首屏有任务或空状态的时间低于 2 秒。
- `needs_input` 状态通知不重复、不漏发。
- 新增一个 CLI 的主流程改动文件数不超过 3 个：spec、adapter、discovery。
- release 包能在非开发机安装并首次启动。

长期指标：

- 用户每天打开终端检查 Agent 状态的次数下降。
- 失败或等待输入的任务平均发现时间下降。
- 用户能稳定使用菜单栏而不是常开主窗口。
- 支持的 CLI 数量增加时，核心 GUI 复杂度不线性增长。
