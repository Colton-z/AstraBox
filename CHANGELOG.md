# Changelog

All notable changes to AstraBox are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.23] - 2026-12-31

## English

### Added

- **Personal asset libraries & visual Agent pickers**: Reusable personal API keys (migration `0039`, `/api/v1/api-keys`), personal remote MCP servers (migration `0042`, `/api/v1/me/mcp-servers`), personal Skills library (migration `0043`, `/api/v1/me/skills`), and personal Plugins library (migration `0044`, `/api/v1/me/plugins`). Agent create and edit pages now provide visual pickers for MCP servers, Skills, Connectors, and engine-aware Plugins (adapting `claude-plugin`/`agent-plugin` specs to `codex-plugin` on Codex).
- **Dynamic session MCP credential gateway**: Zero-whitelist remote MCP credential routing per session with SSRF and tool-call guards (migration `0040`, `session_mcp_credentials`).
- **Universal BYOK model accounts & cross-provider switching**: Provider-agnostic BYOK model accounts (migration `0041`), LiteLLM model discovery, configured-only model picker with preflight guards, and cross-provider in-session model switching.
- **Official Codex device-code auth**: Replace local CLI login steps with OpenAI's official Codex browser device-code authorization flow and deduplicate linked ChatGPT accounts by email.
- **User-created Assistants**: Allow users to create and manage their own Assistants directly from the console rather than relying solely on pre-seeded defaults.
- **Extension & metering seams**: Add generic `ConsoleExtensionHost` UI extension mounting seam (`@astrabox/console-extension`) and optional `UsageMeteringSink` seam with exact per-session user attribution.
- **Commercial-leak guardrail**: Add `scripts/checks/no_commercial_leak.py` to keep hosted/commercial content isolated from the open-source repository.

### Changed

- **Frontend architecture modernization**: Migrate console routing and data fetching to TanStack Router, TanStack Query, and `openapi-react-query` (retiring SWR), add route-level code splitting with strict bundle budgets, adopt `@ui-sdk/react` primitives across overlays and controls, and polish mobile-responsive layouts across workspace, session, and management views.
- **Connections hub**: Consolidate Model accounts, MCP servers, Skills, Plugins, MCP clients, and API keys under a unified self-serve Connections experience.

### Fixed and improved

- Validate authored upstream MCP hosts during egress checks instead of rejecting the internal AgentGateway service address.
- Enforce deterministic conversation writing-system guardrails on folded process summaries, falling back to assistant reply text for bare slash commands (such as `/skill-creator`) or empty user turns so summaries never drift into the wrong language.
- Fix route nesting across 12 parent management routes, eliminate modal/redirect flickers, and resolve `mypy`, error/env registry, i18n, and failure-voice CI checks.

### Upgrading

- Schema revisions `0039`–`0044` (`user_api_keys`, `session_mcp_credentials`, `universal_byok_model_accounts`, `user_mcp_servers`, `user_skills`, `user_plugins`) apply automatically on startup.
- `SEAMS_API_VERSION` remains `12`. `UsageMeteringSink` defaults to a no-op sink when no plugin registers one.

## 中文

### 新增

- **个人资产库与可视化 Agent 编排**：新增个人 API Key（迁移 `0039`、`/api/v1/api-keys`）、个人远程 MCP 服务（迁移 `0042`、`/api/v1/me/mcp-servers`）、个人 Skills 库（迁移 `0043`、`/api/v1/me/skills`）及个人 Plugins 库（迁移 `0044`、`/api/v1/me/plugins`）；创建/编辑 Agent 时支持可视化勾选 MCP、Skills、连接器及按引擎自动适配的 Plugins（在 Codex 上自动适配插件格式）。
- **会话级远程 MCP 动态凭证网关**：支持按会话动态路由远程 MCP 凭证，内置 SSRF 与工具调用防护（迁移 `0040`，`session_mcp_credentials`）。
- **通用 BYOK 模型账号与会话内跨模型切换**：统一多厂商 BYOK 模型账号模型（迁移 `0041`），接入 LiteLLM 模型发现，仅展示已配置模型并在启动前做预检保护，支持会话内跨提供方切换模型。
- **Codex 官方设备码授权**：用 OpenAI 官方 Codex 浏览器设备码授权替代本机 CLI 登录步骤，并按邮箱对已关联的 ChatGPT 账号去重。
- **用户自主创建 Assistant**：支持用户在控制台自行创建与管理 Assistant，不再依赖平台预置。
- **扩展与计量 Seam**：新增通用前端扩展宿主 seam（`@astrabox/console-extension`）和可选 `UsageMeteringSink` 计量 seam，支持按会话精确归因。
- **防泄露守卫**：新增 `scripts/checks/no_commercial_leak.py`，确保开源仓库不混入商业化/托管内容。

### 变更

- **前端架构升级**：全面迁移至 TanStack Router、TanStack Query 与 `openapi-react-query`（移除 SWR），启用按路由代码分割与严格包体积预算，交互原语全面迁移至 `@ui-sdk/react`，并完成工作区、会话与管理后台的移动端响应式重构。
- **连接中心整合**：将模型账号、MCP 服务、Skills、Plugins、MCP 客户端与 API 密钥收敛为统一的自服务连接中心。

### 修复与改进

- 修复出站校验误拦截内部 AgentGateway 地址的问题，改为校验用户配置的真实上游 MCP 主机。
- 为折叠后的执行过程总结补齐确定性文字体系护栏；当用户输入为空或仅包含裸斜杠命令（如 `/skill-creator`）时自动按助手回复语言判定，避免总结语言漂移。
- 修复 12 个管理后台父路由嵌套问题，消除弹窗与重定向闪烁，并修复全部 `mypy`、错误/环境变量注册表、i18n 与错误提示样式 CI 检查。

### 升级说明

- 数据库修订 `0039`–`0044`（`user_api_keys`、`session_mcp_credentials`、`universal_byok_model_accounts`、`user_mcp_servers`、`user_skills`、`user_plugins`）将在启动时自动执行。
- `SEAMS_API_VERSION` 仍为 `12`。未注册插件时 `UsageMeteringSink` 默认为空操作（no-op）。

## [0.1.22] - 2026-12-25

## English

### Added

- Workspace cold/warm storage tiering seam on `StorageProvider` (`supports_tiering`, `cool_workspace`, `remove_hot_workspace`, `hydrate_workspace`, `read_cold_manifest`, `delete_cold_archive`) with durable `workspace_tiers` state tracking (migration `0038`), idle/archive cooling, retention-based cold archive GC, and cold-state File Panel browsing with on-demand hydration on download or message.

### Changed

- Shared Agent boxes (`sandbox_tenancy="agent"`) now mount an ephemeral dynamic root at `/home/conversations` and bind-mount each conversation's independent `sessions.workspace_id` workspace underneath it via `workspace-mounter`, keeping engine state/cache/tmp off shared storage while preserving compatibility with existing static shared boxes and legacy sessions.
- Upgraded pinned Agent runtime images to latest releases: Claude Code `2.1.358` (`claude-agent-sdk` `0.2.205`, `websockets` `17.4`, `mcp` `2.4.1`), Codex `0.180.0`, Hermes `1.1.1` (`4f19896848cf7d09d934ec99c12f1c2e6c7de6ec`), DeepSeek Harness `@deepseek-ai/dsh` `0.3.0-rc.4` (`pnpm` `11.29.1`, Node `24.24.0`), and Pi `@earendil-works/pi-coding-agent` `1.11.0` (`pi-subagents` `0.91.0`). Fixed 3 DSH `0.3.0-rc.4` breaking changes: switched `astrabox-dsh-output.mjs` to `ctx.connection.admit` (with `auth: 'required'` and `'connection.authentication'` inject), renamed `session/modelCatalog` to `models/catalog` in `deepseek_harness_runtime_client.py`, and mounted each platform MCP server in its own Cordis child fiber in `platform-mcp.mjs`. `dsh-superagent-prototype` remains at its latest upstream commit (`8c32a9dc5d72c033816c6a8110b37f40cf94fba4`), with `engines.dsh` widened to accept `0.3.x` and its build-time boot check updated to authenticate with the login token before polling `/orchestrator/api/state` on DSH `0.3.0-rc.4`.

### Fixed and improved

- A Claude Code Session that ran a forked Skill (such as `code-review`) keeps working after its sandbox is replaced or its runtime reconnects. It no longer stops with `runtime_protocol_incompatible` that **Recover** could not clear.
- Sub-agent data that Claude Code or Hermes reports in a shape AstraBox does not know is written to the server log, and the conversation continues. That sub-agent may be missing from the sub-agent panel.
- Codex and DeepSeek Harness sub-agent data that AstraBox does not recognize is written to the server log and the conversation continues. Before, the Session's reader restarted over and over without recording why, and replies stopped appearing. That sub-agent may be missing from the sub-agent panel.

### Upgrading

- Schema revision `0038` (`workspace_tiers`) applies automatically on startup.
- All 6 bundled Agent runtime images and `workspace-mounter` were updated; custom sandbox images built from `0.1.21` must be rebuilt.
- `SEAMS_API_VERSION` remains `12`. `StorageProvider` adds optional cold/warm tiering methods (`supports_tiering` defaults to `False`) and `WorkspaceRoute` adds optional dynamic submount methods (`supports_dynamic_submounts` defaults to `False`), preserving compatibility with existing plugins.
- Open-source deployments wanting transparent cold/warm workspace tiering without writing a custom provider can mount a JuiceFS (`fuse.juicefs`) volume with `mounted_volume` (verified with `workspace-mounter` `passthrough.io=rw` on Linux `>= 6.9`).

## 中文

### 新增

- 在 `StorageProvider` seam 上新增冷暖存储分层接口（`supports_tiering`、`cool_workspace`、`remove_hot_workspace`、`hydrate_workspace`、`read_cold_manifest`、`delete_cold_archive`），配套 `workspace_tiers` 状态表（迁移 `0038`）、空闲/归档冷却、过期冷归档 GC，以及冷态文件面板浏览与下载/发消息按需回热。

### 变更

- 共享 Agent 沙箱（`sandbox_tenancy="agent"`）改为在 `/home/conversations` 挂载临时动态根目录，并通过 `workspace-mounter` 按会话动态绑定各自独立的 `sessions.workspace_id` 工作区，使引擎状态/缓存/临时目录远离共享存储，同时兼容既有静态共享盒与历史会话。
- 全量升级 6 个预置 Agent 运行时镜像至最新上游版本：Claude Code `2.1.358`（`claude-agent-sdk` `0.2.205`、`websockets` `17.4`、`mcp` `2.4.1`）、Codex `0.180.0`、Hermes `1.1.1`（`4f19896848cf7d09d934ec99c12f1c2e6c7de6ec`）、DeepSeek Harness `@deepseek-ai/dsh` `0.3.0-rc.4`（`pnpm` `11.29.1`、Node `24.24.0`）、Pi `@earendil-works/pi-coding-agent` `1.11.0`（`pi-subagents` `0.91.0`），并修复 3 个 DSH `0.3.0-rc.4` 破坏性变更（`astrabox-dsh-output.mjs` 认证与 `admit()`、`models/catalog` RPC 改名、`platform-mcp.mjs` 按独立子 Fiber 挂载多平台 MCP）。`dsh-superagent-prototype` 保持上游最新提交（`8c32a9dc5d72c033816c6a8110b37f40cf94fba4`），放宽 `engines.dsh` 支持 `0.3.x` 并适配登录探针。

### 修复与改进

- 运行过 forked Skill（例如 `code-review`）的 Claude Code 会话，在沙箱更换或运行时重连后可以继续使用，不再停在“恢复”也无法清除的 `runtime_protocol_incompatible` 状态。
- Claude Code 或 Hermes 上报的子代理数据如果是 AstraBox 不认识的格式，会写入服务端日志，对话继续进行。该子代理可能不会显示在子代理面板中。
- Codex 和 DeepSeek Harness 上报的子代理数据，如果是 AstraBox 无法识别的格式，现在会写入服务端日志，对话照常继续。此前会话的读取进程会不断重启，却不留任何原因记录，回复也不再出现。这个子代理可能不会显示在子代理面板中。

### 升级说明

- 数据库修订 `0038`（`workspace_tiers`）在启动时自动执行。
- 全部 6 个预置 Agent 运行时镜像及 `workspace-mounter` 已更新；基于 `0.1.21` 构建的自定义沙箱镜像需要重建。
- `SEAMS_API_VERSION` 仍为 `12`。`StorageProvider` 新增可选冷暖分层方法（`supports_tiering` 默认 `False`），`WorkspaceRoute` 新增可选动态子挂载方法（`supports_dynamic_submounts` 默认 `False`），现有插件保持兼容。
- 纯开源部署如希望免自研实现透明冷暖分层，可直接挂载 JuiceFS（`fuse.juicefs`）卷配合 `mounted_volume` 使用（已在 Linux `>= 6.9` 上通过 `workspace-mounter` `passthrough.io=rw` 实测验证）。

## [0.1.21] - 2026-12-18

## English

### Added

- **A2A 1.0.1** with Python SDK 1.4.1. JSON-RPC and HTTP+JSON support all 11 operations and SSE. Deployments can enable TLS gRPC and HTTPS task notifications to approved URLs. [A2A](https://www.astrabox.ai/docs/a2a)
- **Every conversation is an A2A context.** Each message sent to an Agent is a task, whether it came from the console, the CLI, the MCP endpoint or A2A. A conversation's context ID is its Session ID unless an A2A client named it, so `astrabox agent task list --context-id <session-id>` and `follow-up` continue a console conversation.
- **Agent delegation.** Managed Agents can call `start_agent_task` to open a conversation and `send_agent_message` to continue it. Agents running on your computer can use `astrabox agent task` with JSON output. Retry an identical instruction with the same message ID.
- **Prewarm webhooks.** Create one in the Agent's **Prepared capacity** card or with `astrabox agent prewarm webhook create`. Git, CI or any authenticated POST can request fresh waiting sandboxes while existing Sessions keep running.
- **Message files of any type, on MySQL too.** Upload with `POST /api/v1/sessions/{id}/attachments`, then name the files in `attachments` on `/inputs`. Every file lands in the workspace at `uploads/<input id>/`, and files the engine reads natively also go inside the message. The database keeps a file in 1 MiB chunks only until the Agent receives it, so MySQL's `max_allowed_packet` no longer caps file size. [Attach files](https://www.astrabox.ai/docs/sessions#attach-files)
- `astrabox deployment preview-prompt` checks group templates; `--attach` on `session send` and `agent task start` sends files.
- `ASTRABOX_CHANNEL_FILE_MAX_BYTES` (or `astrabox serve --channel-file-max-bytes`) raises the channel file limit. The default stays at 25 MiB per file, with 250 MiB shared by the current and quoted messages.

### Changed

- **Breaking: `/api/v1/mcp` serves the A2A task tools.** `list_agent_peers`, `list_agent_conversations`, `start_agent_task`, `send_agent_message`, `get_agent_task`, `answer_agent_task`, `cancel_agent_task`, `list_agent_tasks` and `get_agent_card` replace `list_agents`, `create_conversation`, `send_message`, `get_status`, `answer_interaction` and `cancel_task`. [MCP clients](https://www.astrabox.ai/docs/agent-mcp)
- **Breaking: `astrabox run`, `answer` and `follow` are removed**, with their `astrabox mcp serve` tools. Use `astrabox agent task start`, `answer` and `subscribe`.
- **Breaking: `content` takes text only.** The `image`, `document` and `file` blocks of 0.1.20 are replaced by uploaded `attachments`.
- **Breaking: `agent_decided` channels reply only through `reply_to_channel`**, for ordinary group messages and @mentions alike. Move the task and speaking rules into one `channel_prompt_template` containing `{{message}}`, and clear `prompt_prefix` and `response_instruction`. [Group message template](https://www.astrabox.ai/docs/channels#group-message-template)

### Fixed and improved

- Workspaces left by unclaimed prewarmed sandboxes are tracked and reclaimed, including after an interrupted preparation.
- In `agent_decided` groups, console prompts and background completions keep their working text in the Session; only the text chosen with `reply_to_channel` is posted. Scheduled notifications addressed to the channel still go out directly.
- A channel keeps a message's attachments when the message and its authorization arrive separately, and follow-ups include files from the selected history in order.
- A reported withdrawal alerts the active Agent, prevents new reply cards and suppresses pending delivery.
- A Codex response running when the platform restarts with its bundled model gateway now completes; Codex retries the gateway for about 100 seconds instead of 3.
- A DeepSeek Harness reply to a message delivered as a conversation reconnects, such as after a lost box, is recorded as that message's answer instead of leaving the message waiting.
- New sandboxes start about 15 seconds sooner. Since 0.1.15 each one waited 15 seconds before trusting the egress certificate it was created with.
- Routine dependency updates (`anyio`, `multidict`, Python tooling, frontend `vite`/`d3-contour`, E2E test dependencies).

### Upgrading

- Schema revisions `0033` to `0037` apply automatically on startup.
- Sandbox images have no in-box changes since 0.1.20; custom images built from 0.1.20 keep working.
- `SEAMS_API_VERSION` remains `12`. Sandbox providers' client-pool methods take an optional `discarder`, and storage providers may implement `reclaim_unclaimed_workspace`.
- Switch MCP clients to the new tool names, and scripts from `astrabox run` to `astrabox agent task start --wait`.

## 中文

### 新增

- **A2A 1.0.1**。Python SDK 升到 1.4.1。JSON-RPC 与 HTTP+JSON 支持全部 11 项操作和 SSE。可按需开启 TLS gRPC 和指定地址的 HTTPS 任务通知。[A2A](https://www.astrabox.ai/zh-Hans/docs/a2a)
- **每段对话都是 A2A 上下文**。发给 Agent 的每条消息都是一个任务，不论来自控制台、CLI、MCP 接口还是 A2A。对话的上下文 ID 就是会话 ID（除非由 A2A 客户端命名），因此可以用 `astrabox agent task list --context-id <会话 ID>` 和 `follow-up` 继续控制台里的对话。
- **Agent 协作**。平台内的 Agent 可用 `start_agent_task` 新建会话，用 `send_agent_message` 继续。用户电脑上的本地 Agent 可通过 `astrabox agent task` 读取 JSON 结果。断线重试时复用相同的消息 ID 和原参数。
- **预热 Webhook**。在 Agent 的「预备容量」中创建，或使用 `astrabox agent prewarm webhook create`。Git、CI 等系统发送经过验证的 POST 请求，即可重新预热。正在使用的会话不受影响。
- **消息文件不限类型，MySQL 也可用**。先用 `POST /api/v1/sessions/{id}/attachments` 上传，再在 `/inputs` 的 `attachments` 中引用。每个文件都写进工作区 `uploads/<输入 id>/`，引擎能直接阅读的文件还会放进消息。数据库按 1 MiB 分块保存，Agent 收到后即删除，MySQL 的 `max_allowed_packet` 不再限制文件大小。[附加文件](https://www.astrabox.ai/zh-Hans/docs/sessions#attach-files)
- `astrabox deployment preview-prompt` 校验群聊模板；`session send` 和 `agent task start` 支持 `--attach` 发送文件。
- 可通过 `ASTRABOX_CHANNEL_FILE_MAX_BYTES`（或 `astrabox serve --channel-file-max-bytes`）调高渠道文件上限。默认仍为单文件 25 MiB，当前消息与引用历史合计最多 250 MiB。

### 变更

- **不兼容：`/api/v1/mcp` 改为 A2A 任务工具**。`list_agent_peers`、`list_agent_conversations`、`start_agent_task`、`send_agent_message`、`get_agent_task`、`answer_agent_task`、`cancel_agent_task`、`list_agent_tasks` 和 `get_agent_card` 取代 `list_agents`、`create_conversation`、`send_message`、`get_status`、`answer_interaction` 和 `cancel_task`。[MCP 客户端](https://www.astrabox.ai/zh-Hans/docs/agent-mcp)
- **不兼容：删除 `astrabox run`、`answer` 和 `follow`**，以及 `astrabox mcp serve` 中对应的工具。请改用 `astrabox agent task start`、`answer` 和 `subscribe`。
- **不兼容：`content` 只接受文本**。0.1.20 的 `image`、`document`、`file` 块改为先上传再用 `attachments` 引用。
- **不兼容：`agent_decided` 渠道只通过 `reply_to_channel` 回复**，普通群消息和群内 @ 都一样。把任务和发言规则写入包含 `{{message}}` 的 `channel_prompt_template`，同时清空 `prompt_prefix` 和 `response_instruction`。[群聊消息模板](https://www.astrabox.ai/zh-Hans/docs/channels#群聊消息模板)

### 修复与改进

- 平台跟踪并回收未领取的预热沙箱遗留的工作区，包括预热中断后遗留的工作区。
- `agent_decided` 群会话中的控制台提问和后台续跑把工作过程留在会话中，群里只收到 `reply_to_channel` 指定的正文。明确发往渠道的定时通知仍直接投递。
- 原文和处理授权分开到达时保留消息附件，后续提问按顺序携带选中历史消息的附件。
- 渠道上报撤回后，平台通知正在处理消息的 Agent，阻止创建新回复卡并拦截待发送的回复。
- 平台连同内置模型网关一起重启时，正在进行的 Codex 回复能正常完成：Codex 对网关的重试从约 3 秒延长到约 100 秒。
- 会话重新接上运行时（例如换箱后）时投递的消息，DeepSeek Harness 的回复会记作这条消息的回答，消息不会一直处于等待状态。
- 新沙箱启动快约 15 秒。自 0.1.15 起，每个新沙箱都要先等 15 秒才信任创建时生成的出口证书。
- 常规依赖更新（`anyio`、`multidict`、Python 工具链、前端 `vite`/`d3-contour`、E2E 测试依赖）。

### 升级说明

- 数据库修订 `0033` 至 `0037` 在启动时自动执行。
- 沙箱镜像内的文件自 0.1.20 起没有变化，基于 0.1.20 构建的自定义镜像可继续使用。
- `SEAMS_API_VERSION` 仍为 `12`。沙箱 provider 的客户端池方法新增可选参数 `discarder`，存储 provider 可实现 `reclaim_unclaimed_workspace`。
- MCP 客户端需改用新工具名，脚本中的 `astrabox run` 改为 `astrabox agent task start --wait`。

## [0.1.20] - 2026-12-10

## English

### Added

- **Attach documents and files to a message.** Besides text and images, `content` takes `document` blocks (PDF, plain text) and `file` blocks, as far as the Session's Agent program accepts them. Each program declares the types and limits in `engine_capabilities`, and the console composer takes dropped and pasted files within them. [Guide](https://www.astrabox.ai/docs/sessions#attach-images-documents-and-files)
- **`agent_decided` response policy for channels.** Ordinary group messages run the Agent itself, which can check things with its tools and update its workspace in silence. It posts to the group only through the `reply_to_channel` tool. [Guide](https://www.astrabox.ai/docs/channels#when-the-agent-answers)
- **The CLI covers the console and HTTP API.** It adds deployments and webhooks (create, fire, deliveries, runs), Sessions (send, files, exec, share), Assistants, runtime profiles, environments, MCP servers and tokens, connectors, artifacts, sandboxes, system health and logs, and `astrabox api` for any other endpoint. [CLI reference](https://www.astrabox.ai/docs/cli/commands)

### Fixed and improved

- A sandbox whose runner predates the server's wire contract is refused when it connects and is replaced. It no longer reconnects in a loop after its first error while queued messages wait.
- A Session no longer reads idle between the end of an engine turn and the start of the background work it launched. Status-only changes now emit Session notices.
- A failed message stays where it was sent in the history instead of moving to the end.
- A channel reply no longer includes the narration the Agent wrote before its tool calls.
- A plugin package path that does not exist now fails with `PACKAGE_INVALID` instead of preparing an incomplete plugin cache.
- Claude Code accepts a gateway base URL that ends in `/v1`.
- Long titles in task lists, cards and selects wrap or truncate within their column, and a dialog taller than the window scrolls.
- Routine dependency updates (`fastapi`, `sqlalchemy`, `dacite`, frontend `ai-sdk`/`vite` packages, E2E test dependencies).

### Upgrading

- Custom sandbox images that copy `sandbox_runner.py` must be rebuilt from 0.1.20. Sandboxes still running an older runner are replaced on their next connection, and the conversation resumes from its stored history.
- `SEAMS_API_VERSION` remains `12`. Engine adapters may declare `input_content_limits` in their capability manifest; adapters that omit it keep working.

## 中文

### 新增

- **消息可附加文档和文件。** 除文本和图片外，`content` 现在也接受 `document` 块（PDF、纯文本）和 `file` 块，前提是 Session 的 Agent 程序支持。各程序在 `engine_capabilities` 中声明接受的类型和上限，控制台输入框按同样的规则接受拖入和粘贴的文件。[指南](https://www.astrabox.ai/docs/sessions#attach-images-documents-and-files)
- **消息平台新增 `agent_decided` 回应策略。** 群里的普通消息直接交给 Agent 处理，Agent 可以用工具查证、静默更新工作区，只有调用 `reply_to_channel` 工具时才会在群里发言。[指南](https://www.astrabox.ai/docs/channels#when-the-agent-answers)
- **CLI 覆盖控制台和 HTTP API 的全部能力。** 新增 Deployment 与 webhook（创建、触发、投递记录、运行记录）、Session（发送、文件、执行命令、分享）、Assistant、运行配置、Environment、MCP 服务器与令牌、连接器、作品、沙箱、系统健康与日志等命令，其他接口可用 `astrabox api` 直接调用。[CLI 参考](https://www.astrabox.ai/docs/cli/commands)

### 修复与改进

- runner 版本早于服务端 wire 契约的沙箱会在连接时被拒绝并替换，不会再在第一次出错后反复重连，也不会让排队消息一直等待。
- 引擎轮次结束到它启动的后台任务开始之间，Session 不会再短暂显示为空闲；仅状态变化时也会发出 Session 通知。
- 发送失败的消息保留在原来的位置，不再移到历史末尾。
- 消息平台的回复不再包含 Agent 在调用工具前写下的过程描述。
- 插件包中不存在的路径现在报 `PACKAGE_INVALID`，不再生成不完整的插件缓存。
- Claude Code 支持以 `/v1` 结尾的网关 base URL。
- 任务列表、卡片和下拉框中的长标题在所在列内换行或截断；高于窗口的对话框可以滚动。
- 常规依赖更新（`fastapi`、`sqlalchemy`、`dacite`、前端 `ai-sdk`/`vite` 系列、E2E 测试依赖）。

### 升级说明

- 自行构建、复制了 `sandbox_runner.py` 的沙箱镜像需要基于 0.1.20 重新构建。仍在运行旧 runner 的沙箱会在下次连接时被替换，对话从已保存的历史继续。
- `SEAMS_API_VERSION` 保持为 `12`。引擎适配器可以在能力清单中声明 `input_content_limits`，不声明的适配器照常工作。

## [0.1.19] - 2026-12-05

## English

### Added

- **The Agents list orders by any column.** Select Name, Model, Runtime profile or Updated at to order the whole list by it, and again to reverse it; `GET /api/v1/agents?page=1` takes the same orders as `sort`. [Guide](https://www.astrabox.ai/docs/authoring-agents#read)
- **Manual and automatic session sandbox activation.** Dormant conversations show an **Activate session** button in the header, Files panel, and Terminal panel so sandboxes can be resumed without sending an extra message; conversations whose Agent enables prewarmed capacity automatically trigger activation on enter. `SessionRecord.prewarm_enabled` surfaces this readiness signal.
- **Native `astrabox vault` administration CLI and expanded Agent/Assistant authoring.** Added `astrabox vault` (`list`, `get`, `create`, `archive`, `delete --yes`, `bindings`) and `astrabox vault credential` (`list`, `create`, `update`, `archive`, `delete --yes`) with file/stdin secret input (`-f <path>` / `-f -`) and no secret echoing, plus category maintenance, Agent catalog/policy commands, and Assistant Vault binding support.
- **Answering pending interactions from CLI and MCP.** `astrabox answer` and MCP tools can respond to pending interactions and follow the original response stream with deadline enforcement.

### Fixed and improved

- **Partial Agent updates across CLI and server.** `astrabox apply` and `PUT /api/v1/agents/{agent_id}` (`AgentConfigService.upsert_agent_config`) preserve omitted stored required fields (`model`, `runtime_profile_name`, `name`) when patching a subset of fields while still rejecting explicit blank or null values.
- Paged console lists load more items on scroll and surface commonly edited Agent fields directly in the form.
- The session's **Agents** tab is now **Tasks** (placed right after **Files**): running subagents and background shells come first, each stoppable, and finished subagents follow. While anything runs, one line above the composer says how many tasks run and opens the tab. A Session's `background_tasks` carry `child_run_id` when the task is a child run. [Multiagent orchestration](https://www.astrabox.ai/docs/multi-agents#observe-child-runs-and-events)
- A conversation read to its end stays at its end when something above the composer takes room from it, such as the tasks line or a long draft.
- Prewarmed pool members are now prepared from each Agent's stored definition, verify branch-following Claude plugins at their installed commit, and prepare Claude plugins with tool-only hooks under native identities.
- Generic JSON webhook configuration accepts and validates the advertised signing setting at binding write time, and CLI transports preserve input-refusal details and session failure types.
- The ingress gateway image is also published as `v<version>`, the tag the OpenSandbox chart pulls for the documented `gateway.image.tag=<version>`; 0.1.17 and 0.1.18 carry it too. [Kubernetes Gateway](https://www.astrabox.ai/docs/providers/opensandbox#configure-a-browser-facing-kubernetes-gateway)
- Routine Python and Node dependency updates (`httpx`, `markdown-it-py`, `sqlalchemy`, frontend `react`/`vite`/`ai-sdk` packages, and E2E test dependencies).
- **Subsecond warm-claim startup and full-stack latency refactor.** Eliminated redundant DB, HTTP, and RPC round-trips across conversation startup, turn streaming, reads, recovery, channels/Satori, control-plane services, engines, and the console frontend; added shared HTTP/execd connection pooling, cached JWKS/secret unsealing, batched repository queries, and AST architecture guards.
- **Prewarmed pool reliability fixes.** Include `version` and `created_by` in `AgentRepository.get_agent_runtime_state()`, clean up `prepared_slot` MCP bindings on failed prewarm preparation, execute PostgreSQL atomic `claim_prepared_binding` with MySQL fallback, tolerate omitted optional child keys when assembling Agents, and inject provider `model_credential_id` before parallel session material preparation.

### Upgrading

- Schema revision `0032` (`ix_session_responses_session_seq_desc`, plus PostgreSQL `ix_session_interactions_session_response` and partial `ix_session_output_file_changes`) applies automatically on startup to accelerate hot-path session queries.
- `SEAMS_API_VERSION` remains `12`; new hot-path persistence, sandbox, model, and runtime-preparation seam methods provide default fallbacks so existing v12 providers continue working unchanged.

## 中文

### 新增

- **Agent 列表可按任意列排序。** 点击「名称」「模型」「运行配置」或「更新时间」即按该列对整个列表排序，再点一次反向；`GET /api/v1/agents?page=1` 用 `sort` 参数指定同样的顺序。[指南](https://www.astrabox.ai/docs/authoring-agents#read)
- **支持手动激活休眠会话与预热 Agent 自动恢复。** 沙箱休眠或失效时，会话顶部 Header、「文件」面板与「终端」面板均提供「激活会话」按钮，无需发消息即可恢复环境；开启预热容量且就绪的 Agent 会话在点进页面时自动触发激活，服务端通过 `SessionRecord.prewarm_enabled` 透出该状态。
- **原生 CLI 新增 Credential Vault 与凭据管理并补全配置管理命令。** 新增 `astrabox vault`（`list`、`get`、`create`、`archive`、`delete --yes`、`bindings`）与 `astrabox vault credential`（`list`、`create`、`update`、`archive`、`delete --yes`），仅通过 `-f <path>` 或 `-f -` 从文件/stdin 读取敏感字段且不回显；同时补全分类维护、Agent 目录/策略管理及 Assistant Vault 绑定命令。
- **支持通过 CLI 与 MCP 回答待处理交互。** `astrabox answer` 与对应 MCP 工具可提交待处理交互响应，并在等待超时控制下继续跟随原响应流。

### 修复与改进

- **修复 Agent 部分字段更新前后端校验。** `astrabox apply` 与服务端 `PUT /api/v1/agents/{agent_id}`（`AgentConfigService.upsert_agent_config`）在部分更新时保留未传入的已有必填字段（`model`、`runtime_profile_name`、`name`），同时仍拒绝显式传入空值或 `null`。
- 控制台分页列表支持滚动自动加载，并在表单中直接展示常用 Agent 配置字段。
- 对话右侧的 **Agents** 标签改为 **任务**（置于 **文件** 之后）：运行中的子 Agent 和后台 shell 排在最前，均可停止，已结束的子 Agent 排在后面。有工作在运行时，输入框上方只显示一行任务数量，点击打开该标签。Session 的 `background_tasks` 在任务本身是 child run 时带 `child_run_id`。[Multiagent 编排](https://www.astrabox.ai/docs/multi-agents#observe-child-runs-and-events)
- 停在对话末尾时，输入框上方出现的内容（如任务行或较长的草稿）不再遮住最后的消息。
- 预热池成员改按 Agent 当前已保存定义准备，在原生身份下处理仅含工具 hooks 的 Claude 插件，并按安装 commit 校验分支跟随型 Claude 插件。
- Generic JSON webhook 支持在绑定写入时校验并持久化签名开关；跨 CLI 传输保留输入拒绝详情与会话失败上下文。
- ingress gateway 镜像同时发布 `v<version>` tag，即 OpenSandbox chart 在文档中的 `gateway.image.tag=<version>` 下实际拉取的 tag；0.1.17 和 0.1.18 也已补上。[Kubernetes Gateway](https://www.astrabox.ai/docs/providers/opensandbox#configure-a-browser-facing-kubernetes-gateway)
- 更新 Python 与前端/E2E 常规依赖版本（`httpx`、`markdown-it-py`、`sqlalchemy`、`react`/`vite`/`ai-sdk` 等）。
- **亚秒级预热启动与全栈热路径延迟重构。** 消除了会话启动、响应流式输出、读取路径、恢复流程、渠道/Satori、控制面服务、各类引擎与控制台前端中的冗余数据库、HTTP 和 RPC 往返；新增共享 HTTP/execd 连接池、JWKS 与密钥解封缓存、批量仓储查询及 AST 架构守卫。
- **预热池稳定性修复。** 在 `AgentRepository.get_agent_runtime_state()` 中补齐 `version` 与 `created_by` 字段，在预热准备失败时清理 `prepared_slot` MCP 绑定，按方言执行 PostgreSQL 原子 `claim_prepared_binding` 与 MySQL 回退逻辑，组装 Agent 时兼容省略的可选子键，并在并行准备会话材料前注入 provider 的 `model_credential_id`。

### 升级说明

- 启动时自动应用数据库迁移 `0032`（`ix_session_responses_session_seq_desc`，以及 PostgreSQL 上的 `ix_session_interactions_session_response` 与部分索引 `ix_session_output_file_changes`），用于加速会话热路径查询。
- `SEAMS_API_VERSION` 保持为 `12`；新增的热路径持久化、沙箱、模型与运行时准备 seam 方法均带有默认回退实现，现有 v12 provider 可保持兼容无需改动。

## [0.1.18] - 2026-11-27

## English

### Fixed and improved

- A Claude Code Workflow Agent resumed with `SendMessage` keeps its whole history and settles in the Agents view, and reconnecting to its conversation no longer fails with `lacks agent_metadata`.
- Sub-agent history that the runtime stored outside its engine's contract now stops the conversation with `runtime_protocol_incompatible` and `RECOVERY_REQUIRED`, instead of showing it ready while its messages wait; recovering it delivers them. [Sessions](https://www.astrabox.ai/docs/sessions#send-a-message)

## 中文

### 修复与改进

- 用 `SendMessage` 恢复的 Claude Code Workflow Agent 会保留完整历史并在 Agents 视图中正常结束，重连它所在的对话不再报 `lacks agent_metadata`。
- 运行时存下的子 Agent 历史不符合引擎约定时，对话会以 `runtime_protocol_incompatible` 停在 `RECOVERY_REQUIRED`，不再显示就绪而消息一直等待；恢复后这些消息会被处理。[Sessions](https://www.astrabox.ai/docs/sessions#send-a-message)

## [0.1.17] - 2026-11-25

## English

### Changed

- **Hermes Assistants show the Hermes Webapp inside the console by default.** The HTTPS sandbox gateway must let the console frame it; `ASTRABOX_HERMES_WEBAPP_EMBEDDED=false` opens it in a new tab instead. [Guide](https://www.astrabox.ai/docs/assistants#hermes)

### Fixed and improved

- In Kubernetes gateway mode, `astrabox-ingress` no longer fails a client's next request on a kept-alive connection after answering one whose body it did not read whole, such as a routing or sign-in error. It now says `Connection: close` before closing a connection, and is built with Go 1.26.11. [Ingress](https://github.com/colton-z/astrabox/blob/main/containers/ingress/README.md)
- A conversation whose first start fails with a retryable error, such as `SANDBOX_UNREACHABLE`, no longer ends: its waiting message goes to one replacement start, and fails only if that start fails too. [Sessions](https://www.astrabox.ai/docs/sessions#send-a-message)
- A channel deployment's page can add, change or clear its prompt prefix.
- On the administrator's Session page, a child conversation opens in view.
- Dependency updates.

### Upgrading

- A deployment that shows Hermes through an HTTPS gateway without the `frame-ancestors` rewrite adds it or sets `ASTRABOX_HERMES_WEBAPP_EMBEDDED=false`; without either, the browser refuses the Webapp in the console. [Guide](https://www.astrabox.ai/docs/assistants#hermes)
- Kubernetes deployments in gateway mode switch the ingress Gateway chart's image to `ghcr.io/colton-z/astrabox-ingress` at this release's version.

## 中文

### 变更

- **Hermes Assistant 默认在控制台内显示 Hermes Webapp。** HTTPS 沙箱网关需允许控制台嵌入它；设置 `ASTRABOX_HERMES_WEBAPP_EMBEDDED=false` 则改为在新标签页打开。[指南](https://www.astrabox.ai/docs/assistants#hermes)

### 修复与改进

- Kubernetes 网关模式下，`astrabox-ingress` 在没读完请求体就回复（如路由或登录错误）后，同一长连接上的下一个请求不再失败。它在关闭连接前会发送 `Connection: close`，并改用 Go 1.26.11 构建。[Ingress](https://github.com/colton-z/astrabox/blob/main/containers/ingress/README.md)
- 对话首次启动因可重试错误（如 `SANDBOX_UNREACHABLE`）失败时不再结束：等待的消息交给一次替换启动，只有这次也失败时才失败。[Sessions](https://www.astrabox.ai/docs/sessions#send-a-message)
- 渠道部署页面可以添加、修改或清除提示词前缀。
- 管理员的 Session 页面中，打开的子对话会出现在视野内。
- 依赖更新。

### 升级说明

- 通过 HTTPS 网关显示 Hermes、但没有改写 `frame-ancestors` 的部署，需加上该改写或设置 `ASTRABOX_HERMES_WEBAPP_EMBEDDED=false`；两者都没有时，浏览器会拒绝在控制台内显示 Webapp。[指南](https://www.astrabox.ai/docs/assistants#hermes)
- Kubernetes 网关模式的部署把 ingress Gateway chart 的镜像换成本版本的 `ghcr.io/colton-z/astrabox-ingress`。

## [0.1.16] - 2026-11-24

## English

### Added

- **Cloud image.** Build an AstraBox machine image for AWS, DigitalOcean, Alibaba Cloud, Tencent Cloud, Huawei Cloud or any Ubuntu 24.04 cloud (`cloud/`); a machine started from it installs AstraBox on first boot without reaching GitHub or a registry. [Guide](https://www.astrabox.ai/docs/cloud-images)
- **Agent version history and restore.** Every version of an Agent's configuration is kept with who changed it and when; a manager can compare two versions and restore one. [Guide](https://www.astrabox.ai/docs/authoring-agents#version-history)
- **Hermes Assistants open in the native Hermes Webapp**, signed in with a one-use link; `ASTRABOX_HERMES_WEBAPP_EMBEDDED` shows it inside the console behind an HTTPS gateway. [Guide](https://www.astrabox.ai/docs/assistants#panel-runtimes)
- **Engines learn the model's limits from the model connection**: context window, output cap, image input and reasoning efforts, read from the gateway. [Guide](https://www.astrabox.ai/docs/models#model-description)
- **Reasoning effort for DeepSeek Harness and Pi Agents.** [Guide](https://www.astrabox.ai/docs/authoring-agents#reasoning-effort)
- **The administrator's Session page shows the conversation** as its owner sees it, with tool work and child conversations, beside the event log.
- **`astrabox assistant`** changes one of your Assistants' model and Agent-program configuration, such as dsh-superagent's reasoning effort, sets the credentials its runtime asks for without showing them, and pauses or resumes its workspace. [Guide](https://www.astrabox.ai/docs/cli/commands#astrabox-assistant)
- `ASTRABOX_INSTALL_PULL=missing` makes the installer pull only the images the host does not have.

### Fixed and improved

- The session list is ordered by the owner's last action on each conversation (`last_user_activity_at`), not by the row's update time.
- A conversation reconnects with the Agent version its sandbox was prepared from; after a Plugins change, reconnecting failed with `PACKAGE_INVALID`.
- A message fails with the reason when its sandbox cannot be reconnected, instead of waiting while the server retries.
- Channel conversations get the Agent's tools and its prepared capacity, and a message to an archived conversation starts a new one.
- A member can create a personal Assistant; the form asked for an administrator's role.
- A panel Assistant whose start needs its owner's action shows the action's link and asks before starting again.
- A conversation becomes ready and takes its first message without waiting for the engine's optional slash commands, Skills and versions, which reach the composer when the engine reports them; the console no longer re-checks the owner's prerequisites at that point.
- Starting a conversation reads and resolves its Agent once, and starting from prepared capacity no longer waits on the Agent's runtime record lock or records the same allocation at every hand-off. Startup logs time each phase. [Phases](https://www.astrabox.ai/docs/deploy#time-a-conversations-startup)
- When a Claude Code process exits, the failed response keeps its exit code, Claude Code's terminal reason and a redacted stderr tail for administrators on the Session page; the conversation shows only the exit code.
- Retiring an Agent's OpenSandbox prepared pool no longer leaves an idle sandbox running for its whole lease when destroying it fails or the retiring process exits; the ownerless sweep destroys it ten minutes after its last renewal.
- A database error while recording a successful Agent preparation is reported as that error, not as a failed preparation written a second time.
- Prepared Claude Code conversations resolve Plugin MCP policy before the engine starts, so each conversation sees only its owner's materials.
- Pi conversations that share a sandbox reach their own Pi runtime.
- On Kubernetes in gateway mode, commands and isolated-session runs are no longer cut off intermittently, which ended the session and failed conversation starts. AstraBox publishes `astrabox-ingress`, the OpenSandbox 1.2.1 gateway that keeps a request's body readable while it streams the answer. [Gateway](https://www.astrabox.ai/docs/providers/opensandbox#configure-a-browser-facing-kubernetes-gateway)
- In a shared sandbox, interrupting a running command, or losing the connection while it runs, no longer ends the conversation's isolated session: AstraBox's execd now interrupts only the session's shell and the command it runs. [Execd](https://github.com/colton-z/astrabox/blob/main/containers/execd/README.md)
- The DeepSeek Harness web profile applies the Assistant's model to both entry points and keeps its router out of ordinary new chats.
- The console is sent Brotli- or gzip-compressed, and an Assistant page stays loaded while you use another page.
- A console page whose scripts fail to load reloads itself, at most five times; a missing `/assets/` file is a 404. [Upgrading replicas](https://www.astrabox.ai/docs/deploy-distributed#upgrade-the-replicas)
- The conversation view holds one status line from send to the first reply text and keeps the reader's place when older messages load.
- Claude Code 2.1.330 with claude-agent-sdk 0.2.187, Codex 0.171.0, Pi 1.6.0 with pi-subagents 0.90.0, Hermes Agent 0.23.3, DeepSeek Harness 0.2.2-rc.5, LiteLLM 1.110.2; dependency updates.

### Upgrading

- Every sandbox runtime image changes.
- Kubernetes deployments in gateway mode switch the ingress Gateway chart to `ghcr.io/colton-z/astrabox-ingress` at this release's version.
- Schema revisions `0028` (Agent versions), `0029` (the version each conversation's sandbox was prepared from), `0030` (session list order) and `0031` (a failed response's process diagnostic) apply on startup.
- External persistence providers keep the Session's `last_user_activity_at` and order the owner's session list by it.
- External model endpoint providers can answer the new `describe_model`; an unknown field stays empty.
- `SEAMS_API_VERSION` is 12. A provider that pins `seams_api_version = 11` is refused at startup; a sandbox provider that overrides `unclaimed_sandbox_refusal` accepts its new `client_pools` and `grace_seconds` arguments before updating the pin.

## 中文

### 新增

- **云镜像。** 可为 AWS、DigitalOcean、阿里云、腾讯云、华为云或任何 Ubuntu 24.04 云构建 AstraBox 机器镜像（`cloud/`）；由它启动的机器首次开机即安装 AstraBox，不访问 GitHub 或镜像仓库。[指南](https://www.astrabox.ai/docs/cloud-images)
- **Agent 版本历史与恢复。** 保存 Agent 配置的每个版本及修改人和时间；管理者可以比较两个版本并恢复其中一个。[指南](https://www.astrabox.ai/docs/authoring-agents#version-history)
- **Hermes Assistant 在原生 Hermes Webapp 中打开**，用一次性链接登录；`ASTRABOX_HERMES_WEBAPP_EMBEDDED` 可在 HTTPS 网关后把它嵌入控制台。[指南](https://www.astrabox.ai/docs/assistants#panel-runtimes)
- **引擎从模型连接获知模型参数**：上下文窗口、输出上限、图片输入与推理强度，由网关提供。[指南](https://www.astrabox.ai/docs/models#model-description)
- **DeepSeek Harness 与 Pi Agent 可设置推理强度。** [指南](https://www.astrabox.ai/docs/authoring-agents#reasoning-effort)
- **管理员的 Session 页面显示对话本身**，与所有者看到的一致，包括工具调用和子对话，事件日志仍在旁边。
- **`astrabox assistant`** 可修改你的某个 Assistant 的模型和 Agent 程序配置（如 dsh-superagent 的推理强度），设置其运行时要求的凭据且不显示其值，并暂停或恢复其工作区。[指南](https://www.astrabox.ai/docs/cli/commands#astrabox-assistant)
- 安装脚本新增 `ASTRABOX_INSTALL_PULL=missing`，只拉取主机上还没有的镜像。

### 修复与改进

- 会话列表按所有者最后一次操作对话的时间（`last_user_activity_at`）排序，不再按行的更新时间。
- 对话重连时沿用其沙箱准备时的 Agent 版本；此前插件改动后重连会报 `PACKAGE_INVALID`。
- 沙箱无法重连时消息带着原因失败，不再在服务端重试时一直等待。
- 渠道对话获得 Agent 的工具和预备容量；发给已归档对话的消息会开启新对话。
- 普通成员可以创建个人 Assistant；此前表单要求管理员角色。
- 面板 Assistant 启动需要所有者操作时，会显示操作链接，并在再次启动前先询问。
- 对话不必等待引擎可选的斜杠命令、Skills 和版本信息即可就绪并接收第一条消息，这些信息在引擎报告后出现在输入框中；控制台此时也不再重新检查所有者的前置条件。
- 开始对话只读取并解析一次 Agent；从预备容量启动不再等待 Agent 运行时记录的行锁，也不在每次交接时重复记录同一分配。启动日志记录各阶段耗时。[阶段说明](https://www.astrabox.ai/docs/deploy#time-a-conversations-startup)
- Claude Code 进程退出时，失败的回复会保留退出码、Claude Code 自己的结束原因和脱敏后的 stderr 末尾，管理员可在 Session 页面查看；对话里只显示退出码。
- 退役 Agent 的 OpenSandbox 预备池时，销毁失败或退役进程中途退出而留下的空闲沙箱不再一直运行到租约结束；无主回收会在它最后一次续期十分钟后将其销毁。
- 记录 Agent 预备成功时发生的数据库错误按该错误本身报告，不再被当作预备失败再写一次。
- 预备的 Claude Code 对话在引擎启动前确定插件 MCP 策略，每个对话只看到其所有者的资料。
- 共享沙箱的 Pi 对话能连到各自的 Pi 运行时。
- Kubernetes 网关模式下，命令和隔离会话的执行不再被间歇截断（截断会结束会话、导致对话启动失败）。AstraBox 发布 `astrabox-ingress`：在 OpenSandbox 1.2.1 Gateway 基础上，流式返回期间请求体保持可读。[Gateway](https://www.astrabox.ai/docs/providers/opensandbox#configure-a-browser-facing-kubernetes-gateway)
- 共享沙箱中，中断正在运行的命令或在运行期间断开连接，不再结束该对话的隔离会话：AstraBox 的 execd 只中断会话的 shell 及其正在运行的命令。[Execd](https://github.com/colton-z/astrabox/blob/main/containers/execd/README.md)
- DeepSeek Harness Web 配置让两个入口都使用 Assistant 的模型，并让其路由器不进入普通新对话。
- 控制台资源以 Brotli 或 gzip 压缩发送；切到其他页面时 Assistant 页面保持加载。
- 控制台页面脚本加载失败时自动重新加载，最多五次；缺失的 `/assets/` 文件返回 404。[升级副本](https://www.astrabox.ai/docs/deploy-distributed#upgrade-the-replicas)
- 对话视图从发送到第一段回复文字只显示一行状态，加载更早消息时保持阅读位置。
- Claude Code 2.1.330 与 claude-agent-sdk 0.2.187、Codex 0.171.0、Pi 1.6.0 与 pi-subagents 0.90.0、Hermes Agent 0.23.3、DeepSeek Harness 0.2.2-rc.5、LiteLLM 1.110.2；依赖更新。

### 升级说明

- 所有沙箱运行时镜像都有变化。
- Kubernetes 网关模式的部署把 ingress Gateway chart 的镜像换成本版本的 `ghcr.io/colton-z/astrabox-ingress`。
- 启动时应用 Schema 修订 `0028`（Agent 版本）、`0029`（每个对话沙箱准备时的版本）、`0030`（会话列表排序）和 `0031`（失败回复的进程诊断）。
- 外部持久化提供方需保存 Session 的 `last_user_activity_at`，并按它排序所有者的会话列表。
- 外部模型端点提供方可实现新的 `describe_model`；未知字段保持为空。
- `SEAMS_API_VERSION` 升为 12。声明 `seams_api_version = 11` 的提供方在启动时会被拒绝；覆写 `unclaimed_sandbox_refusal` 的沙箱提供方先接受新增的 `client_pools` 与 `grace_seconds` 参数，再更新声明。

## [0.1.15] - 2026-11-15

## English

### Added

- **dsh-superagent Assistants.** An Assistant can run on [dsh-superagent](https://github.com/deepseek-ai/dsh-superagent-prototype): it takes requests from GitHub, or from your own ticket service, and has its owner's Agents do the work over A2A. [Guide](https://www.astrabox.ai/docs/assistants#panel-runtimes)
- **A2A task outcome.** An Agent reports a task's outcome with `report_outcome`: a declined request ends `TASK_STATE_REJECTED`, and the branch, commit and pull request travel in an extension. [Guide](https://www.astrabox.ai/docs/a2a#task-outcome-v1)
- **Codex on a ChatGPT plan.** Users link ChatGPT accounts (`astrabox model-account login chatgpt`, or the console's new **Model accounts** page), and a `chatgpt_plan` RuntimeProfile runs Codex on the conversation owner's account. With the team pool on, shared accounts take over when one reaches its limit. [Guide](https://www.astrabox.ai/docs/models)
- **Claude Code on your own account.** `anthropic_api_key` runs Claude Code on the owner's Anthropic API key; `claude_login` runs it on the login the user makes inside the sandbox. [API key](https://www.astrabox.ai/docs/models#anthropic-api-key) · [Login](https://www.astrabox.ai/docs/models#claude-login)
- **Several provider accounts for one model** on the bundled gateway. [Guide](https://www.astrabox.ai/docs/models#several-accounts)
- **Sandbox size per RuntimeProfile**: CPU and memory. [Guide](https://www.astrabox.ai/docs/deploy#size-sandboxes-and-cap-what-they-use)
- **A container engine in the sandbox.** `sandbox_container_engine: docker` gives a conversation a rootless Docker Engine, on Docker and on Kubernetes. [Guide](https://www.astrabox.ai/docs/providers/opensandbox#container-engine)
- **Host networks and storage.** A RuntimeProfile can join Docker networks and mount host directories, volumes or PersistentVolumeClaims the operator allows. [Guide](https://www.astrabox.ai/docs/providers/opensandbox#host-networks-and-storage)
- **Execd access token** (`ASTRABOX_SANDBOX_EXECD_ACCESS_TOKEN`, off by default, bundled Docker only). [Guide](https://www.astrabox.ai/docs/deploy#sandbox-execd-authentication)
- **OAuth2 Vault credentials.** An environment-variable credential can get its value from a `password` or `client_credentials` grant; the server renews the token, also while a response runs.
- **Assistants accept every Vault credential type**, not only MCP credentials.
- **Signed `generic_json` requests**, a continuing conversation by `conversation_id`, and an event's fields in `data`. [Guide](https://www.astrabox.ai/docs/webhooks#continuing-conversation)
- **Session list filters**: `agent_id` and `runtime_status` on `GET /api/v1/sessions`.
- **Installer settings review**: the installer shows and asks for the settings that depend on the host and the team. [Guide](https://www.astrabox.ai/docs/deploy#installer-settings)

### Fixed and improved

- A conversation whose runtime fails to start reports the code in the Session's new `last_error_code`.
- A response can run longer than the sandbox lease without losing its box.
- Kubernetes: pausing an idle sandbox no longer loses it while OpenSandbox is still committing.
- Kubernetes: hibernating, deleting and replacing a sandbox no longer wait about 15 seconds for the Pod to stop.
- A Claude Code conversation that left a background shell running is ready for the next message; the console lists the shells, each with a Stop.
- A2A `CancelTask` stops the work a task's message started. It used to be refused.
- Deleting an Agent stops the boxes its conversations hold.
- Deleting an Assistant or one of its conversations no longer fails after the Assistant's box was replaced.
- A command that prints a NUL character no longer stops the conversation for good.
- A conversation's sandbox no longer dies while starting on a busy host.
- `POST /api/v1/sessions/{session_id}/inputs` refuses a field it does not take instead of dropping it.
- Compose: every operator setting in `containers/.env` reaches the server; 108 documented settings did not.
- An Assistant on a non-default engine starts under a resource preparation provider again.
- A Hermes Assistant's workspace starts about a tenth sooner on a new box.
- The server names the signal when a bundled service is killed at startup; the server container needs 4 GiB.
- The source-development stack loads the checkout's providers and engines.
- A fractional sandbox CPU limit above the host's CPU count no longer fails every create on Docker.
- `astrabox verify-opensandbox-snapshots` no longer times out on a slow-starting Pod.
- Codex 0.169.0; dependency updates.

### Upgrading

- Update the server image and every sandbox image together. New images: `egress` and `sandbox-dsh-superagent`.
- OpenSandbox moves to 1.2.1. On Kubernetes, install the controller, CRDs and ingress Gateway from `release-1.2.1`. With an existing OpenSandbox service, set `terminationGracePeriodSeconds: 1` in its BatchSandbox template. [Guide](https://www.astrabox.ai/docs/providers/opensandbox#connect-an-existing-opensandbox-service)
- Remove `ASTRABOX_SANDBOX_SERVER_KUBE_INFORMER` from the settings.
- Every account that can sign in may now use the deployment (`ASTRABOX_ENVIRONMENT_ENTRY_POLICY=authenticated`). Select `members` to keep the Environment member list.
- Codex and DeepSeek Harness conversations start in `danger-full-access` when no permission mode is selected.
- On Docker, Advanced-level sandboxes run without masked `/proc` and `/sys` paths; give that level only to trusted teams.
- A first install without a terminal needs `ASTRABOX_SANDBOX_QUOTA_MEMORY`.
- `POST /api/v1/admin/sandbox-idle-sweep` reports `idle_parking_started` and `idle_parking_in_flight`.
- PostgreSQL applies schema revisions 0017 to 0027 on startup; external persistence providers need the new schema.
- Provider authors: `pause` returns True only once the box is paused; `SandboxClientPoolStatus.last_error` is a message; engine, networks and mounts need the provider's capability flags; model endpoint providers declare `credential_owner`.
- A host-run lifecycle server that publishes sandbox ports on a non-loopback address is refused at startup.

## 中文

### 新增

- **dsh-superagent Assistant。** Assistant 可以运行在 [dsh-superagent](https://github.com/deepseek-ai/dsh-superagent-prototype) 上：从 GitHub 或你自己的工单服务接收请求，通过 A2A 让所有者的 Agent 完成工作。[文档](https://www.astrabox.ai/docs/assistants#panel-runtimes)
- **A2A 任务结果。** Agent 用 `report_outcome` 报告任务结果：拒绝的请求以 `TASK_STATE_REJECTED` 结束，分支、提交和 pull request 通过扩展传递。[文档](https://www.astrabox.ai/docs/a2a#task-outcome-v1)
- **Codex 使用 ChatGPT 订阅。** 用户关联 ChatGPT 账号（`astrabox model-account login chatgpt`，或控制台新增的 **Model accounts** 页面），`chatgpt_plan` RuntimeProfile 用对话所有者的账号运行 Codex。开启团队池后，某个账号用量到限时由共享账号接替。[文档](https://www.astrabox.ai/docs/models)
- **Claude Code 使用自己的账号。** `anthropic_api_key` 用所有者的 Anthropic API key 运行 Claude Code；`claude_login` 用用户在沙箱内自行登录的账号运行。[API key](https://www.astrabox.ai/docs/models#anthropic-api-key) · [登录](https://www.astrabox.ai/docs/models#claude-login)
- **一个模型配多个供应商账号**（内置网关）。[文档](https://www.astrabox.ai/docs/models#several-accounts)
- **按 RuntimeProfile 设置沙箱大小**：CPU 和内存。[文档](https://www.astrabox.ai/docs/deploy#size-sandboxes-and-cap-what-they-use)
- **沙箱内的容器引擎。** `sandbox_container_engine: docker` 给对话一个 rootless Docker Engine，Docker 和 Kubernetes 上都可用。[文档](https://www.astrabox.ai/docs/providers/opensandbox#container-engine)
- **主机网络与存储。** RuntimeProfile 可以加入 Docker 网络，挂载运维人员允许的主机目录、卷或 PersistentVolumeClaim。[文档](https://www.astrabox.ai/docs/providers/opensandbox#host-networks-and-storage)
- **execd 访问令牌**（`ASTRABOX_SANDBOX_EXECD_ACCESS_TOKEN`，默认关闭，仅内置 Docker）。[文档](https://www.astrabox.ai/docs/deploy#sandbox-execd-authentication)
- **OAuth2 Vault 凭证。** 环境变量凭证可以通过 `password` 或 `client_credentials` 授权获取值；服务端负责续期，回复进行中也会续。
- **Assistant 接受所有 Vault 凭证类型**，不再只限 MCP 凭证。
- **`generic_json` 签名请求**、按 `conversation_id` 持续的对话，以及用 `data` 携带事件字段。[文档](https://www.astrabox.ai/docs/webhooks#continuing-conversation)
- **Session 列表筛选**：`GET /api/v1/sessions` 支持 `agent_id` 和 `runtime_status`。
- **安装器设置确认**：安装器展示并询问取决于主机和团队的设置。[文档](https://www.astrabox.ai/docs/deploy#installer-settings)

### 修复与改进

- 运行时启动失败的对话会在 Session 新增的 `last_error_code` 中报告错误码。
- 单次回复可以超过沙箱租约时长而不丢失沙箱。
- Kubernetes：OpenSandbox 仍在提交快照时，暂停空闲沙箱不再把它弄丢。
- Kubernetes：休眠、删除和更换沙箱不再为 Pod 停止等待约 15 秒。
- 留下后台 shell 的 Claude Code 对话可以直接接收下一条消息；控制台列出这些 shell，每个都有 Stop。
- A2A `CancelTask` 会停止任务消息引发的工作，此前一律拒绝。
- 删除 Agent 会停止其对话占用的沙箱。
- Assistant 的沙箱被更换后，删除 Assistant 或其对话不再失败。
- 命令输出 NUL 字符不再让对话永久停住。
- 主机繁忙时，对话的沙箱不再在启动过程中退出。
- `POST /api/v1/sessions/{session_id}/inputs` 拒绝它不接收的字段，不再静默丢弃。
- Compose：`containers/.env` 里的每个运维设置都会传给 server，此前有 108 个文档列出的设置没有传到。
- 使用非默认引擎的 Assistant 在资源准备 provider 下可以再次启动。
- Hermes Assistant 的工作区在新沙箱上启动快约十分之一。
- 内置服务在启动时被信号杀死时，server 会报出信号名；server 容器需要 4 GiB 内存。
- 源码开发栈会加载 checkout 中的 provider 和引擎。
- Docker 上，高于主机 CPU 数的非整数沙箱 CPU 上限不再导致每次创建失败。
- `astrabox verify-opensandbox-snapshots` 不再因 Pod 启动慢而超时。
- Codex 0.169.0；依赖更新。

### 升级说明

- server 镜像和所有沙箱镜像一起更新。新增镜像：`egress` 和 `sandbox-dsh-superagent`。
- OpenSandbox 升级到 1.2.1。Kubernetes 上请从 `release-1.2.1` 安装 controller、CRD 和 ingress Gateway。使用已有 OpenSandbox 服务时，在其 BatchSandbox 模板中设置 `terminationGracePeriodSeconds: 1`。[文档](https://www.astrabox.ai/docs/providers/opensandbox#connect-an-existing-opensandbox-service)
- 从设置中删除 `ASTRABOX_SANDBOX_SERVER_KUBE_INFORMER`。
- 所有能登录的账号默认都可以使用部署（`ASTRABOX_ENVIRONMENT_ENTRY_POLICY=authenticated`）。要继续使用 Environment 成员列表，请选择 `members`。
- 未选择权限模式时，Codex 和 DeepSeek Harness 对话以 `danger-full-access` 启动。
- Docker 上，Advanced 级别的沙箱不再遮蔽 `/proc` 和 `/sys` 路径；只把该级别给可信团队。
- 没有终端的首次安装需要设置 `ASTRABOX_SANDBOX_QUOTA_MEMORY`。
- `POST /api/v1/admin/sandbox-idle-sweep` 改为报告 `idle_parking_started` 和 `idle_parking_in_flight`。
- PostgreSQL 启动时应用 schema 修订 0017 到 0027；外部持久化 provider 需要新 schema。
- Provider 作者：`pause` 只在沙箱确实暂停后返回 True；`SandboxClientPoolStatus.last_error` 改为消息；引擎、网络和挂载需要 provider 声明对应能力；模型端点 provider 声明 `credential_owner`。
- 在主机上运行、并把沙箱端口发布到非回环地址的生命周期服务会在启动时被拒绝。

## [0.1.14] - 2026-11-06

## English

### Added

- Serve an Agent to an external chat application over Satori v1 HTTP and WebSocket at `/api/satori/agents/{agent_id}/v1`. Each channel is a conversation owned by the caller that the deployment's identity resolver verified, and a reconnecting client resumes its events from the shared database on any replica. See the Satori Agent integration guide.
- Send images and files to an Agent, from Satori callers through standard `upload.create` and resource elements, and from channel messages through the bundled Satori adapters such as Discord. Images reach the engine as image input; files are written to the conversation workspace under `uploads/`. History lists each message's attachments, and the Satori endpoint serves the Agent's files for download. A message carries up to 10 files of at most 25 MiB each.

### Fixed and improved

- Reading unchanged conversation history no longer reads, decodes and folds every stored part of each reply again. A server process keeps each reply's folded message until that reply stores another part; status, outcome and interaction answers are still read on every request. This covers message history, history blocks and shared conversations.
- A conversation whose runtime was started under one model credential delivery owner, and whose configuration now declares the other, continues in a replacement runtime when the server next connects to it. Previously one direction of the change was misreported as a missing workload identity, both left the conversation's messages waiting indefinitely, and the reader retried the same refusal. The replacement resumes the native conversation, keeps the waiting messages, and records a response the old runtime was producing as failed (`MODEL_DELIVERY_CHANGED`).
- An Assistant conversation whose sandbox serves another program on the Hermes bridge port, such as a server from an older sandbox image, now reads recovery required with the HTTP status it received and the action to take. Previously every reattachment waited the full 300-second startup budget, recorded the failure only in the server log, and the conversation's messages stayed queued with nothing on the page to say why. The messages keep their ids and are delivered once after the image is updated and the conversation recovered.
- Satori event connections no longer queue on a database lock. Each connection used to capture its feed in its own write transaction every 250 ms, locking the feed row with an upsert even when nothing had changed, so several connections of one employee and Agent each held a database connection while waiting for the others. That starved console and conversation requests of connections. A process now captures each feed once for all its connections, a capture with nothing new takes no lock and writes nothing, and new events commit in a short write guarded by the feed counter, so replicas still number each event once.
- An Assistant sandbox no longer fails its native state save when Hermes deletes a profile file while it is being saved, such as the WAL SQLite removes after a checkpoint. The save treated the vanished file as an I/O failure, so a new Assistant box could fail its first save and be replaced. A file deleted after it was listed is now recorded as absent and left out of the profile archive.
- Sending a message no longer waits while the conversation's reader attaches its runtime. The reader held the Session's runtime lock, which accepting an input also takes, for the whole attach, so a message sent while a box or engine was still starting waited until the attach finished, up to five minutes for an Assistant whose gateway was not ready. The lock now covers only the reader's decision and the publication of the attach, and an attach that the conversation outgrew in the meantime (archived, ended, parked or moved to another box) is discarded.
- Name a conversation's Agent beside its title: in the conversation list, and in the conversation header, where it links back to the Agent's page. A generated title says what was asked, not which Agent answers, so conversations of different Agents could not be told apart. List rows no longer mark the ready state, so the name has the row's width; ended conversations show a labelled dot. A deleted Agent's conversations keep its name and read terminated in the list, as they already did in their header.
- Update AI SDK, the MCP SDK, hastscript, Starlette, hatchling, pytest, pytest-asyncio, Ruff, mypy and qs.

### Upgrading

- Update the server image and the Assistant (Hermes) sandbox image together. The other sandbox runtime images are unchanged from 0.1.13.
- PostgreSQL applies the schema changes on startup. External persistence providers need the Satori event position, staged input attachment and channel message attachment schema shipped with this release.
- Runtime preparation providers can receive a `SessionUserActionContext` whose `session_id` is `None`: a Satori caller is authorized before any conversation exists. Key personal delegation by principal and subject.
- Channel providers that report attachments on inbound messages implement `ChannelProvider.fetch_attachment`. Providers that report none need no change.
- The Satori endpoint relies on a `WebIdentityResolver` that verifies the delegated execution identity. The bundled single-user resolver must not expose it to untrusted callers.

## 中文

### 新增

- 通过 Satori v1 HTTP 与 WebSocket 将 Agent 提供给外部聊天应用，地址为 `/api/satori/agents/{agent_id}/v1`。每个频道是一段归属于调用方的会话，调用方身份由部署的身份解析器校验；客户端重连后可在任一副本上从共享数据库续读事件。详见 Satori Agent 接入指南。
- 支持向 Agent 发送图片和文件：Satori 调用方使用标准 `upload.create` 与资源元素，渠道消息经内置 Satori 适配器（如 Discord）传入。图片作为图像输入交给引擎，文件写入会话工作区的 `uploads/` 目录；历史记录列出每条消息的附件，Satori 接口提供 Agent 生成文件的下载。每条消息最多 10 个文件，每个不超过 25 MiB。

### 修复与改进

- 读取未变化的会话历史时，不再每次重新读取、解码并折叠每条回复的全部已存片段。服务进程保留每条回复折叠后的消息，直到该回复写入新片段；状态、结果与交互回答仍在每次请求时读取。消息历史、历史区块和分享会话均适用。
- 运行时按一种模型凭据交付方启动、而配置现在声明另一种交付方的会话，在服务端下次连接时改由替换运行时继续。此前其中一个方向被误报为缺少 workload 身份，两个方向都会让会话中的消息无限等待，reader 反复重试同一拒绝。替换运行时恢复原生会话、保留等待中的消息，并把旧运行时正在生成的回复记为失败（`MODEL_DELIVERY_CHANGED`）。
- Assistant 会话的沙箱若在 Hermes bridge 端口上运行着其他程序（例如旧版沙箱镜像中的服务），现在会显示为需要恢复，并说明收到的 HTTP 状态码和应采取的操作。此前每次重新挂接都要等满 300 秒启动时限，失败只记在服务端日志中，会话里的消息一直排队，页面上看不到原因。更新镜像并恢复会话后，这些消息按原 ID 只投递一次。
- Satori 事件连接不再排队等待数据库锁。此前每条连接每 250 毫秒各自在写事务中捕获一次 feed，即使没有变化也会用 upsert 锁住 feed 行，同一员工和 Agent 的多条连接各占一个数据库连接互相等待，挤占了管理台和会话接口的连接。现在每个进程对每个 feed 只为所有连接捕获一次；没有新内容的捕获不加锁、不写入；新事件在以 feed 序号为条件的短写入中提交，多个副本仍只为每个事件编号一次。
- Hermes 在保存过程中删除 profile 文件（例如 SQLite 在 checkpoint 后移除的 WAL 文件）时，Assistant 沙箱的原生状态保存不再失败。此前保存会把消失的文件当作 I/O 错误，新的 Assistant 沙箱可能在首次保存时失败并被替换。现在列出后被删除的文件记为不存在，不写入 profile 归档。
- 会话的 reader 挂接运行时期间，发送消息不再被阻塞。此前 reader 在整个挂接过程中都持有 Session 的运行时锁，而接受输入也需要这把锁；沙箱或引擎仍在启动时发出的消息要等挂接结束才会被接受，Assistant 网关未就绪时最长要等五分钟。现在这把锁只覆盖 reader 的判断和挂接结果的发布；挂接期间会话若已归档、结束、暂停或换了沙箱，这次挂接结果会被丢弃。
- 会话标题旁显示该会话所属的 Agent：会话列表每一行都会显示，会话页头部也会显示，并可点击回到该 Agent 的页面。自动生成的标题只说明问了什么，不说明由哪个 Agent 回答，此前不同 Agent 的会话无法区分。列表行不再标注“就绪”，把宽度留给 Agent 名；已结束的会话改用带说明的圆点标记。Agent 删除后，其会话保留它的名字，并在列表中显示为已终止，与会话页头部一致。
- 更新 AI SDK、MCP SDK、hastscript、Starlette、hatchling、pytest、pytest-asyncio、Ruff、mypy 和 qs。

### 升级说明

- 服务端镜像与 Assistant（Hermes）沙箱镜像一起升级；其他沙箱运行镜像与 0.1.13 相同。
- PostgreSQL 在启动时自动升级结构；外部持久化提供方需补齐本版本的 Satori 事件位置、待发送附件与渠道消息附件结构。
- 运行时准备提供方可能收到 `session_id` 为 `None` 的 `SessionUserActionContext`：Satori 调用方在会话存在之前就要完成授权。个人委托应按主体与授权对象区分。
- 在入站消息中报告附件的渠道提供方需实现 `ChannelProvider.fetch_attachment`；不报告附件的提供方无需改动。
- Satori 接口依赖能校验委托执行身份的 `WebIdentityResolver`；内置的单用户解析器不得把它暴露给不受信任的调用方。

## [0.1.13] - 2026-11-01

## English

### Added

- Rename conversations from the conversation title or its row menu. Automatic title generation keeps the owner's chosen title.
- Create personal schedules for an Assistant. Scheduled work runs in its main conversation, and scheduled messages are labeled in chat.
- Connect user-bound MCP services when the Session identity is available, including when claiming a prewarmed native process. Unsupported runtime configurations report an actionable configuration error.
- Browse the complete HTTP API reference on the documentation site, including native A2A and optional OIDC endpoints, with request and response schemas generated from registered routes.
- Credential Vault providers can deliver a credential through a named request header for allowed domains. The API and console expose this only for sandbox providers that declare the capability.
- Agent creators and assigned administrators can manage their channels and use their own execution account. Assigning someone else's account still requires platform administrator authorization.

### Fixed and improved

- Run Hermes through its native gateway with durable input admission, using unmodified supplier source. Conversations of the same Assistant share its runtime environment.
- Keep user messages at native input-consumption boundaries during a running reply, after reload and across history pages.
- Recover Claude replies already committed behind old compacted cursors; retain whole runner frames and responses during journal acknowledgement and compaction.
- Keep Claude diagnostics out of chat and show complete Workflow child conversations, including tools and native parent relationships.
- Synchronize Agent resources on cold starts and retain startup user actions without repeatedly replacing the sandbox.
- Reject duplicate keys in console JSON editors and ignore object-key ordering when detecting unsaved changes.
- Improve sandbox browser stability and handle large runner-link messages.
- Read existing Agent runtime ledgers without creation transactions. List child runs through incremental native metadata indexes rather than repeatedly decoding complete transcripts.
- Update the eight dependency groups for AI SDK, React, Vite, FastAPI, Tenacity, Ruff, Zod and eventsource-parser.

### Upgrading

- Update the server and sandbox runtime images together. Recreate Assistant sandboxes when moving from the previous Hermes backend to the native gateway; old Hermes sessions are not carried across that protocol change. Stored platform history remains available.
- PostgreSQL applies the schema changes on startup. External persistence providers need the Vault credential delivery column, native child relationship index, and Assistant schedule schema shipped with this release.
- Sandbox providers use seam contract 11. They must revoke credentials removed from the environment's managed credential set. Header delivery requires the declared provider capability; OpenSandbox does not advertise it.
- Live sandboxes created before the environment credential identity changes may require replacement before they can reattach.

## 中文

### 新增

- 可从对话标题或列表菜单重命名会话，自动标题不会覆盖用户设置的名称。
- 支持为 Assistant 创建个人定时任务，任务在助手主对话中运行，定时发出的消息带有来源标记。
- 在 Session 身份就绪后连接用户绑定的 MCP 服务，支持认领预热的原生进程；不支持的运行时配置会给出明确的配置错误。
- 文档站提供完整 HTTP API 参考，覆盖原生 A2A 和可选 OIDC 接口；请求与响应结构从实际注册的路由生成。
- Credential Vault 提供方可将凭证投递到允许域名的指定请求头；只有声明支持该能力的沙箱提供方才会在 API 和控制台开放此选项。
- Agent 创建者和已分配管理员可以管理其消息渠道，并使用自己的执行账号；指定其他人的账号仍需平台管理员授权。

### 修复与改进

- Hermes 改用原生网关和持久输入接收机制，供应商源码保持原样；同一 Assistant 的会话共享运行环境。
- 按原生运行时接收输入的位置展示用户消息，生成中、刷新后及历史分页的顺序保持一致。
- 恢复旧压缩游标之后已落库的 Claude 回复；runner 确认和日志压缩保留完整帧与整轮回复。
- Claude 诊断事件不再混入聊天；Workflow 子会话展示完整消息、工具记录和原生父子关系。
- Agent 冷启动时同步资源；需要用户操作的启动保留原有提示，不再反复更换沙箱。
- 控制台 JSON 编辑器拒绝重复键；判断未保存改动时忽略对象键顺序。
- 改进沙箱内浏览器稳定性，支持较大的 runner-link 消息。
- 已有 Agent 运行记录采用只读查询；子会话列表读取增量关系索引，避免反复解码完整历史。
- 更新 AI SDK、React、Vite、FastAPI、Tenacity、Ruff、Zod 和 eventsource-parser 八组依赖。

### 升级说明

- 服务端与沙箱运行镜像一起升级。从旧 Hermes 后端切换到原生网关时，需重新创建 Assistant 沙箱；旧 Hermes 会话不跨该协议切换恢复，平台已保存的历史仍可查看。
- PostgreSQL 在启动时自动升级结构；外部持久化提供方需补齐本版本的 Vault 凭证投递列、原生子会话关系索引和 Assistant 定时任务结构。
- 沙箱提供方使用接口契约 11，必须撤销已从环境托管集合移除的凭证。请求头投递需要提供方明确声明支持；OpenSandbox 不声明该能力。
- 环境凭证身份结构变更前创建的运行中沙箱，可能需要更换后才能重新连接。

## [0.1.10] - 2026-10-20

This release collects the fixes and developer-facing improvements made after 0.1.9.

### Upgrade notes

- Update the server and sandbox runtime images together. Native recovery, interaction settlement and observed runtime versions require matching components. Process transport fixes also require the updated execd and sandbox images; existing sandboxes retain their installed binaries.
- The relational schema adds a nullable sessions.runtime_versions observation. The built-in PostgreSQL provider applies the schema upgrade at startup; external persistence providers must supply the corresponding physical schema.
- The provider seam version remains 7. PostgreSQL remains the built-in database; dialect-aware tag expressions do not constitute a bundled MySQL persistence provider.
- Assistant profile placement defaults to its existing behavior. Deployments can set ASTRABOX_ASSISTANT_PROFILE_ON_WORKSPACE_VOLUME=false to keep the live profile sandbox-local while retaining optional persistent workspace files. Native state and profile recovery still use database snapshots and the acknowledged save barrier.

### Runtime and recovery

- Forward busy Claude inputs through the native SDK queue and retain all input-to-response bindings in live output and cold history.
- Preserve answered approvals across reader-owner loss, reconcile native acceptance before expiry, and avoid stale host connections that can query state without receiving events.
- Give resumed pending tools their native response owner before publishing their gates.
- End a failed native CLI response without abandoning its journal or losing unresolved-question outcomes. Transport loss alone still does not imply engine death.
- Advance the pinned Claude Code CLI to 2.1.302.
- Resolve prepared plugin paths from the installed capability plan across claim, reconnect and replacement.
- Reject known unmet startup prerequisites before storing console input, and refresh readiness after lifecycle changes or return from consent.
- Restore Stop controls when a successor response starts after a missing finish.

### Assistant capabilities

- Preserve the exact sandbox until native/profile saving is acknowledged, including failed activation and cold materialization.
- Complete hibernation when Supervisor reports an exited state writer, while retaining the save barrier and useful redacted snapshot diagnostics.
- Authorize Browser access against the owner's current workspace allocation, including after sandbox replacement.
- Add the built-in astrabox-agent-task Hermes skill for long A2A work. It uses the existing Task API and native notified background execution to deliver results back to the original conversation. A disconnected observer does not resubmit business work; observation processes do not survive sandbox loss.

### Channels and developer integration

- Close withdrawn questions from native terminal facts without inventing answers. Browser-only runtime-loss notices no longer open an extra failed channel reply, while a genuine existing reply retains its text and delivery identity.
- Keep native startup notices in Session history without broadcasting them to channels.
- Offer an optional execution-identity validator before channel binding or credential writes.
- Expose deployment-owned console HTTP recovery through the shared transport, and support confirmed logout or identity-provider top-level navigation with explicit failure handling.
- Expand Agent tags through native PostgreSQL/MySQL expressions while retaining visibility, distinct counts and ordering.

### Console and diagnostics

- Persist actual in-box runner, SDK and CLI version observations with sandbox and runtime-instance provenance. Management reads report saved observations without allocating compute.
- Retain visible Agent definitions while marking unavailable configurations and disabling Start conversation.
- Preserve deleted-Agent history as read-only without offering an unusable recovery action.
- Bound streaming render work, retain localization updates, preserve opened reasoning and tool details, and stabilize activity-row geometry.
- Preserve complete history across navigation, cancelled older-page requests and optional file-list failures.
- Show recorded questionnaire questions, options, selections and settlement with answer controls disabled after closure.
- Render stored process groups without a duplicate disclosure, retaining nested choices across parent toggles.
- Synchronize saved Environment cards with masked server values while preserving unrelated drafts.
- Remove abandoned preview content on native replacement while retaining completed tools; document abnormal-ending folding without disguising failed outcomes.

### Process transport and operations

- Drain stdout and stderr before sending process exit and release holder ownership safely on cancellation.
- Resolve expired process endpoints before new requests or attachments without restarting the native process or retrying permission failures.
- Preserve native occupied and missing-process refusal codes through proxies that upgrade WebSockets early.
- Expose notification-listener liveness and terminal diagnostics; realign stale stored expiry projections from the current live sandbox binding.

Full comparison: https://github.com/Colton-z/AstraBox/compare/v0.1.9...v0.1.10

## [0.1.9] - 2026-10-15

**Upgrading:**

- PostgreSQL remains the supported default database. With the built-in
  `postgres` persistence provider, startup upgrades the schema with Alembic;
  concurrent replicas serialize upgrades on a PostgreSQL advisory lock.
  This provider requires a `postgresql://` `ASTRABOX_DB_URL` and a direct
  connection or a pooler in session mode for PostgreSQL notifications.
  The selected provider validates its native URL; selecting an external
  provider does not establish support for another database. See
  [The AstraBox database](docs/deploy.md#the-astrabox-database).
- There is no automatic conversion of 0.1.8 data. Operators preserving selected
  records can convert and load the current PostgreSQL schema before startup;
  the [offline import guide](docs/data-import.md) defines ordering, identity,
  credential and history/native-state requirements. It is not an automatic
  importer or arbitrary legacy-format compatibility. The documented fresh-start
  option discards old AstraBox records and creates a new installation identity,
  which does not own the old installation's sandboxes. See
  [Upgrade from AstraBox 0.1.8](docs/deploy.md#upgrade-from-0-1-8).
- Clients send a message with `POST /api/v1/sessions/{id}/inputs`
  (`{content, client_message_id?}`), which returns a receipt
  (`{session_id, input_id, client_message_id, accepted_at, state, duplicate}`)
  and accepts a message while the Agent is working. Output arrives only on
  `GET /api/v1/sessions/{id}/stream?after_seq=N`: the recorded parts after
  `after_seq`, then live, one response per connection. An interaction is
  answered with `POST /api/v1/sessions/{id}/interactions/{interaction_id}/answer`
  (`{answer}`). `POST .../turn-inputs`, `POST` and `GET .../ai-stream`, and
  `POST .../interaction-respond` are removed. `POST .../interrupt` returns
  `{session_id, status}` with `accepted`, or `idle` when no response is
  running, and refuses with `INTERRUPT_UNAVAILABLE` while a running response's
  runtime is out of reach; the web terminal has its own
  `POST .../terminal/interrupt`. See [Sessions](docs/sessions.md) and
  [SSE Event Stream](docs/events-stream.md).
- Stream parts: `data-resume-cursor` carries `data.seq` in place of `frameSeq`
  and `turnId`; a response's `start` part carries `messageMetadata`
  `{response_id, input_ids, origin}`; a message the Agent program or the
  deployment refused is a `data-input-failed` part; `data-turn-accepted`,
  `data-turn-failure`, `data-input-consumed` and `data-child-runs-changed` are
  removed. A transient `data-session-changed` part tells a page to read the
  Session again (its generated title arrived), and a `data-tool-card` part
  carries a card a platform tool recorded. A `data-subagent` part no longer
  carries the engine's `engineRef`, `parentEngineRef` or `controlRef`; address
  a sub-agent by its id from `GET .../child-runs`. An interaction part names
  its `response_id` in place of `turn_id`. An image a person sent appears in
  history as an AI SDK `file` part with a data URL.
- A message that can no longer be answered fails with a `data-input-failed`
  part naming `CONVERSATION_ENDED` (the conversation ended while it waited) or
  `RUNTIME_START_FAILED` (the replacement for a lost sandbox did not start;
  send it again to retry). `POST .../inputs` refuses a conversation whose Agent
  was deleted with `AGENT_DELETED`.
- Session records: `state` is `CREATING`, `READY`, `PROCESSING`,
  `WAITING_INPUT`, `TERMINATED` or `DELETED`. `runtime_status` and the referenced
  Agent's `agent_state` are added, and
  the detail adds `current_responses`, `last_response`, `held_inputs` and
  `output_seq`. `current_turn_id`, every `last_turn_*` field, `delivery_state`,
  `delivery_failure`, `pending_inputs`, `background_task_state`,
  `recovery_policy`, `runtime_binding`, `runtime_warning`, `agent_runtime`,
  `template_name` and `deleted` are removed. `GET .../messages` returns AI SDK
  UI messages with an opaque `before` cursor and, on the first page,
  `output_seq` and `pending_interaction`; `GET .../file-changes` returns
  `{through_seq, responses}`.
- `SEAMS_API_VERSION` is 7. A provider that pins `seams_api_version = 6` is
  refused at startup; update the pin after making the changes below.
- The document-collection interface `astrabox.seams.AsyncDocumentCollection`,
  the `astrabox.providers.repository` entry-point group, the `mongo` extra and
  `astrabox.testing.collection_conformance` are removed. Relational providers
  now register through `astrabox.providers.persistence` and are selected by
  `ASTRABOX_PERSISTENCE_PROVIDER` (default `postgres`). Business repositories
  remain shared, as in 0.1.8; providers supply SQLAlchemy engines, native
  conflict operations, schema initialization, error classification and physical
  coordination: transaction-bound notifications, runtime locks and listening
  with resynchronization. Reusable MySQL conflict operations are not a complete
  MySQL backend. See
  [Relational persistence providers](docs/providers/relational-persistence.md).
- `SchedulerProvider.configure` takes `database_url`, the platform's PostgreSQL
  URL, in place of `repository_backend`.
- Inline Environment credentials require a Secret Store derived from
  `EncryptedCollectionSecretStore`, so credentials and their references commit
  together. Both built-in stores support this; other stores refuse inline
  credentials with `ENVIRONMENT_SECRET_STORE_NOT_TRANSACTIONAL`.
- Engine adapters serve the runtime contract in
  `astrabox/core/service/orchestrator/engine/runtime.py`: declare a
  `RuntimeClient` class as `EngineAdapter.engine_client_type`, and return from
  `activate_runtime()` a `SessionRuntime` whose `engine_client` is that client,
  checked with `initialize_runtime_client`. `EngineClient` and its delivery and
  stream methods are removed. Bind `RuntimeClientContractSuite` from
  `astrabox.testing.engine_conformance`. See
  [Add an Agent program](docs/writing-an-engine-adapter.md).
- `RuntimePreparationProvider.prepare_turn` is called by the Session's reader
  before each input is written to the engine; `TurnPreparationContext.turn_id`
  and `dispatch_attempt_id` carry the input's id. There is no durable
  per-Session preparation guard, and the platform does not call `prepare_turn`
  again while the engine works on an input, so `turn_validity_seconds` is
  removed.
- The settings `ASTRABOX_DB_BACKEND`, `ASTRABOX_DB_NAME`,
  `ASTRABOX_MONGODB_URI`, `MONGODB_URI`, `ASTRABOX_MONGO_RETRY_ATTEMPTS`,
  `ASTRABOX_MONGO_RETRY_BASE_DELAY_SECONDS`,
  `ASTRABOX_RUNTIME_INDEX_CREATION_ENABLED`, `ASTRABOX_PERSISTENCE_SLOW_OP_S`,
  `ASTRABOX_RECONCILE_SCAN_INTERVAL_S`, `ASTRABOX_RECONCILE_HEARTBEAT_STALE_S`,
  `ASTRABOX_LOOP_STALL_DUMP_S`, `ASTRABOX_STREAM_START_TIMEOUT_SECONDS` and
  `ASTRABOX_STARTUP_SETTLE_RETRY_WINDOW_SECONDS` are removed; nothing reads
  them.
- `RuntimePreparationProvider.synchronize` and `recover` are called for
  Assistants as well as Agents. `AgentPreparationOperation` and
  `AgentPreparationContext` are now `ResourcePreparationOperation` and
  `ResourcePreparationContext`: `operation.agent_id` is
  `operation.subject` (`PreparationSubject(kind, id)`), `creator_user_id` is
  `owner_user_id`, and `config_version` is the string `revision`.
  `SessionPreparationContext` and `SessionUserActionContext` carry `subject` and
  `revision` in place of `agent_id` and `config_version`. The error codes
  `AGENT_RESOURCE_SYNC_BUSY`, `AGENT_RESOURCE_SYNC_UNRESOLVED` and
  `AGENT_RESOURCE_SYNC_FAILED` are now `RESOURCE_SYNC_BUSY`,
  `RESOURCE_SYNC_UNRESOLVED` and `RESOURCE_SYNC_FAILED`.
- An Assistant's workspace box uses its own resource envelope,
  `ASTRABOX_ASSISTANT_SANDBOX_*`, instead of the conversation box's. Its CPU
  request defaults to `100m`; set the limits for your Assistants' workload.
- `ChannelEvent.turn_id` is removed and `CHANNEL_EVENT_VERSION` is 3. A
  streaming channel provider identifies the reply by `response_id`.
- Scheduler providers admit a Run's input instead of a turn:
  `RunHandler.admit_turn` is `admit_input` and returns
  `RunInputBinding(input_id)`, and `RunRecord.turn_id` is `input_id`. Store the
  input ID where the turn was stored. A `deployment_service` replacement
  implements `admit_run_input` (returning `{"input_id": ...}`) in place of
  `drive_run_turn`.
- An A2A task is the response to its message. Task metadata carries
  `response_id` in place of `turn_id` and `command_id`, and a task artifact's
  data part is `{"parts": [...]}`, the message parts the Session's history
  carries, in place of `{"blocks": [...]}`.
- The Agent MCP facade's `get_status` adds `runtime_status` (`idle`, `working`
  or `waiting`) and `last_response`. Its `recent_messages` include the reply
  still being written and name each reply's `response_id` in place of
  `turn_id`, and `current_turn_id` is removed. `send_message` returns
  `SUBMITTED` with the `input_id` while the Session is still starting.
- `astrabox run` sends its task as one Session input and prints only the reply
  to it. Its JSON result counts `parts` in place of `frames` and carries
  `pending_interaction` when the Agent asks a question.
- The admin session trace takes `response_id` and `part_limit` in place of
  `turn_id` and `frame_limit`, and returns `current_response_ids`,
  `selected_response_id`, `responses`, `parts` and `truncated_part_count` in
  place of its turn and frame fields. Session rows in the admin errors list
  carry no `turn_id`.

### Added
- Assistants are prepared ahead of their conversations. Creating an Assistant,
  including a user's primary one, prepares its workspace at once, and a running
  workspace whose Assistant changed (an edit, a connector, its Environment or
  the inherited defaults) is prepared again in place. A new conversation
  attaches to a ready workspace instead of waiting for it.
- An Assistant's Skills and packages are in its box before the deployment's
  runtime-preparation integration synchronizes them, and synchronization runs
  before Hermes starts from them. See
  [Runtime preparation](docs/providers/runtime-preparation.md#synchronize-prepared-resources).

### Fixed
- Fresh Docker installations initialize the database schema before the bundled
  sandbox service reads the installation identity.
- Local sandbox-image builds build the default execd image first. An explicitly
  selected `EXECD_IMAGE` remains supplied by the caller.
- Reader reconnects dispatch accepted Stop requests, retain saved Claude
  permission and question answers, and resolve Claude interrupt targets from
  native runner state before event replay catches up.
- Platform tool cards survive a reader disconnect while their lookup is pending,
  and connection failures no longer strand delivered messages outside recovery.
- PostgreSQL notification listening reconnects after its setup connection is lost.
  Concurrent Environment reads, saves and deletion keep inline credentials
  consistent with their stored references.
- The idle sweep leaves a sandbox running while an accepted message waits for
  preparation or delivery.
- Terminal commands reuse a shell only after a recorded command exit, rather
  than after a runner lease expires. Replaying an ended command closes the
  stream even when the caller's cursor already includes its exit.
- Delayed history reads retain newer live replies and newly discovered inputs.
  Reconnecting mid-reply continues the same Markdown document instead of
  splitting it. The chat composer remains usable in development StrictMode.
- Sending a refused message again retains its images and offers the required
  authorization action. Repeating an input receipt does not erase its recorded
  refusal from the open conversation.
- Inputs with images are refused before acceptance when the selected engine
  does not support them. Codex forwards images when its model declares support.
- Codex conversations with a JSON output schema refuse additional input while
  a response is running, instead of accepting it without preserving the schema.
- Pi refuses an expired live output position instead of resending inputs whose
  native status is unknown. A prompt rejected after its preflight wait is
  recorded as a failed input instead of remaining unsettled.
- Scheduled Runs retry temporary input-admission throttling instead of failing
  permanently. Concurrent channel reply projection does not let an empty reply
  block later replies.
- Assistant conversation deletion uses its saved Hermes identity when the local
  runtime client has been evicted. Reconnecting before a new Hermes draft's
  native identity was saved finds and resumes that draft instead of creating
  another conversation with the same title.
- Concurrent backend startup and workspace storage operations publish complete
  derived Kubernetes configuration files, so readers do not encounter an empty
  file while another process updates it.
- A stopped Pi response is shown as cancelled when the native runtime reports
  the acknowledged cancellation as an error.
- Hermes no longer reaches external package catalogs while constructing a
  Session, or restarts in an Assistant workspace that is being paused.
- Configured Hermes plugins can install their declared Python dependencies
  through Hermes' installer into the profile's private package directory.
- Detaching a Hermes backend connection settles its pending requests, so a
  profile change does not leave conversation deletion waiting on an abandoned request.
- New Assistant conversations persist their native Hermes session and confirm
  its database snapshot before publishing a resume key, including before the
  first user message.
- Concurrent reader starts claim the Session's reader lease once, and a
  permanently stopped reader releases its runtime. An Assistant workspace's
  own records do not create conversation readers.
- A reader that cannot connect during startup leaves the new runtime intact,
  so the first input can create the engine's native conversation.
- Reader attachment and archive cleanup take the same PostgreSQL lock, keeping
  a reconnect from recreating a shared placement during a successful archive.
- Shared Agent preparation warms only the requested capacity in each pool
  box instead of serially preparing every available seat.
- A lost runtime connection on a bound sandbox reaches the existing liveness
  check instead of immediately treating that sandbox as lost.
- Stopping a pending Claude permission or question keeps the native tool
  rejection inside its response until the runtime supplies the final result.
- Pi reports foreground workflow children while they run and reads child text
  and tools from their native session files in the stored Session history.
  Materialized workers retain their workflow child identity, and inventory
  updates and completed results have distinct immutable event identities.
- Open child transcripts refresh when native history is committed, including
  a final answer that arrives after the child's completion event.
- Reading a nested Claude Agent's history preserves its native parent and
  depth instead of rejecting it as an invalid first-level transcript.
- Error records without a Session remain readable without advertising an
  unavailable record link.
- A2A task results retain the same saved tool-approval decisions as conversation
  history.
- New artifact cards open the artifact panel when they arrive, including when
  the response finishes before React renders the card.
- Sandbox uploads stream through execd's existing file writer without first
  spooling the entire multipart body. File and directory sync and native
  permission handling remain in place; failed uploads can leave partial files.
- Open process details stay open when a live reply becomes saved history.
  An idle network disconnect does not show an active-response failure banner.
  Deleted-Agent conversations retain readable history and disable new input.
- An Assistant no longer fails to start when its sandbox provider accepts a
  connection to the Hermes backend before the backend serves it. The platform
  now waits inside the box until the backend answers before attaching, and
  reports `HERMES_BACKEND_NOT_READY` when it does not answer in time, instead
  of inferring readiness from how a refused connection fails.
- A new box no longer fails to start when the sandbox ingress drops the
  connection to its execd while the box's in-box service is being probed. The
  probe only reads, so it runs again within the same deadline; other in-box
  commands still report a dropped connection at once.

### Changed
- Issuing a browser endpoint keeps its bound Agent-conversation sandbox exempt
  from conversation-idle parking for that sandbox's lifetime. Application
  traffic goes directly to OpenSandbox and cannot be measured from conversation
  activity. Absolute expiry and explicit termination still apply.
- Each conversation's state is the Agent program's own. AstraBox records what
  the Agent program reports, relays its output to the console as it arrives,
  and keeps the history it showed, so a server restart or another replica
  continues a response from the recorded position. A supported message sent
  while the Agent is working is accepted and waits in the Agent program's queue.
  Codex refuses such input when a JSON output schema is configured. When a
  sandbox is lost, the response it was producing ends as failed, and messages
  the Agent program had not taken yet are delivered to a new sandbox.
- A scheduled Run reports `input_id` instead of `turn_id`, and its status is the
  Session's response to that input: `RUNNING`, `WAITING_INPUT`, then
  `COMPLETED`, `FAILED` or `CANCELLED`. A Run whose Session was deleted reports
  `UNKNOWN` instead of `COMPLETED`.
- A channel message for a conversation the agent is still answering is
  accepted at once and answered after the current reply, instead of waiting
  for that reply to finish before it is sent. Replies reach a channel as soon
  as the agent ends them or stops at a question, instead of on the channel
  reconciler's next pass.
- A streaming channel delivery opens its reply once the reply has text, a
  question or a failure to show; a reply of only tool work is not delivered.
- A webhook trigger answers with an error when its message cannot be sent to
  the new conversation, instead of accepting it and dropping it in the
  background.
- A message sent to a running conversation is delivered and prepared once, and
  its reply is read as soon as the engine has it. Before, the input was
  delivered three times, the deployment's turn preparation ran twice, and the
  platform re-read its own records several more times before reading the
  engine's output; with a slow database or preparation service, a short reply
  waited seconds behind those checks.
- A conversation whose runtime startup waits on a user action stays open
  instead of ending. Its next message starts the runtime again once the user
  has acted, and is refused with the same action until then.
- A lost sandbox never ends a conversation: when its replacement fails to
  start, the conversation stays open and a later message tries again.
- A Claude conversation counts as working while a background task it started
  runs, so the idle sweep no longer parks its sandbox under the task.
- An Assistant's reply shows Hermes' token usage, and a Claude plugin's
  SessionStart message appears in the conversation again.
- Stopping a Pi command that is showing a dialog ends its reply as cancelled.

## [0.1.8] - 2026-10-13

**Upgrading:**

- turn preparation moved from the sandbox backend to the runtime-preparation
  integration. `SandboxProvider.prepare_turn`, `supports_turn_preparation`,
  `turn_preparation_contract_version` and `turn_preparation_validity_seconds`
  are removed; implement `RuntimePreparationProvider.prepare_turn` and
  `turn_validity_seconds` instead. The session's sandbox backend must still
  declare `sandbox_is_profile_exclusive`. `TurnPreparationUserActionRequired`
  is now `PreparationUserActionRequired`, raised from either preparation hook.
- on Kubernetes, browser-facing preview and desktop links require the
  OpenSandbox ingress Gateway; a Pod address is no longer handed to a browser.
  An HTTPS console needs an HTTPS Gateway. See
  [OpenSandbox](docs/providers/opensandbox.md).

### Added
- Files opens workspace contents in place: text and code in a read-only
  viewer, rendered Markdown, images, PDFs, and HTML with live relative assets
  through expiring, root-bound preview links. Larger or unsupported files
  still download in full. See [Files](docs/files.md).
- A Browser panel shows the desktop of a conversation's own sandbox through a
  scoped viewer link; shared sandboxes keep the desktop disabled.
- Assistants call the owner's accessible Agents over A2A with Hermes' bundled
  tools, and managed Agents serve an Agent Card and A2A 1.0 JSON-RPC to
  authenticated clients. Each call runs in an ordinary Session owned by the
  caller. Personal Agent schedules created through an Assistant are managed in
  account settings. See [Agent-to-Agent communication](docs/a2a.md).
- Channel Deployments can let a model decide whether the agent answers an
  ordinary group message nobody addressed to it. `attention_policy`
  `participated` judges messages in topics the agent already answered, and
  `proactive` judges every ordinary message; `response_instruction` tells the
  judge when to speak. Each message is judged once, the decision is recorded
  and recovered, a declined message stays context, and a judge error never
  becomes an answer. The built-in judge uses the title model; a deployment can
  install its own through `astrabox.providers.channel_response`. Both settings
  are editable in the console. See
  [Channel response judges](docs/providers/channel-response.md).
- Platform administrators can import a migrated conversation's earlier
  messages into its Session for reading, through
  `POST /api/v1/admin/sessions/{id}/history-import`. Imports run nothing and
  change no Session state, keep tool calls, images and reply parents, show a
  reply the old system never recorded an ending for as such, and are
  idempotent. See [Sessions](docs/sessions.md#import-earlier-history).
- One deployment integration, `astrabox.providers.runtime_preparation`,
  prepares an Agent and its Sessions at every point of their lifecycle:
  Agent resource synchronization before prewarmed inventory is published,
  Session files and environment before the engine initializes (cold start,
  claim, reattachment, sandbox replacement), files and provider state before
  every engine write, and the Session owner's prerequisites and explicit
  operations in the console. Session-bound engines initialize only after
  claim and material delivery, so their boxes can prewarm without personal
  credentials or Credential Vault. See
  [Runtime preparation integrations](docs/providers/runtime-preparation.md).

### Fixed
- Opening a conversation whose runtime is gone only reads its history. The
  console no longer recovers the runtime on open; the next message restores
  it, and the explicit Recover action still does.
- A user's first conversations started at the same time no longer fail with
  `500` when they record the user's profile concurrently.
- Agent and Assistant settings list only apps an administrator has
  configured and published, and hide the apps card when none are available.
- User-action refusals survive durable replay and appear in the session
  console. Failed submissions retain their text and images for an explicit
  retry; the console does not automatically resend previously dispatched work.

## [0.1.7] - 2026-10-11

**Upgrading:**

- an Agent's tags (`display_meta.tags`) are at most five, each at most 32
  characters, and are stored lower case with words joined by `-`. An Agent
  that carries more is refused when it is next saved until its tags are cut.
- a sandbox provider package must give its handle the declared data-plane
  faces: `files` (`SandboxFiles`), `commands` (`SandboxCommands`), `processes`
  (`SandboxProcesses`, or `UnsupportedSandboxProcesses` from a provider that
  does not declare `supports_process_sessions`), `get_endpoint` returning a
  `SandboxEndpoint`, and `get_signed_endpoint`. Core no longer reads the
  OpenSandbox SDK's objects off a handle. A provider whose boxes run the
  image's execd builds the first three from `astrabox.providers.execd`; see
  [Add a sandbox provider](docs/writing-a-sandbox-provider.md). The seam
  contract version is 6, one past the extension provider change.
- Agents stored without a model are given the deployment's current model when
  the server upgrades, and no longer follow later changes to the deployment's
  model. Resolving an Agent that still has no model returns
  `409 AGENT_MODEL_REQUIRED`.

### Added
- Skills accept structured sources and deployment-installed content providers
  through `astrabox.providers.skills`; Git uses the same acquisition and cache
  path. SSH Git Skills accept approved named deploy keys with verified host
  keys and invocation-scoped credential cleanup. See
  [Skill content providers](docs/providers/skill-content.md).

- The home page lists Agents under tabs: **Favorites**, **All**, then the
  Agent categories a platform administrator defines and orders on the console's
  **Agent categories** page (`/api/v1/admin/agent-categories`). Whoever may
  manage an Agent lists it under any number of categories (`categories`, ids
  from `GET /api/v1/agent-categories`) and gives it up to five tags
  (`display_meta.tags`), stored lower case with words joined by `-`. A search
  box matches names, tags, categories and descriptions within the current tab,
  and clicking a tag on a card filters by it. Each user favorites Agents with
  the star on their cards (`PUT`/`DELETE /api/v1/agents/{agent_id}/favorite`);
  the home page opens on the last tab the user chose, or on Favorites when the
  user has any. `GET /api/v1/agent-tags` lists the tags of the Agents the
  caller may see. Deleting a category takes it off its Agents.

- `astrabox.testing.sandbox_data_conformance` checks, on a live box, that a
  sandbox handle's `files`, `commands` and `processes` keep the contract core
  relies on: exact bytes whole and streamed, the mode and ownership a write or
  directory creation gives, `lstat` kinds, one-level listing, name search,
  moves that refuse an existing destination, removal that never follows a
  symlink, and literal paths; for commands a shell command line run as root,
  the exit status as data, stdout and stderr apart, the environment passed
  literally, an empty stdin, a signal as a negative status, and a deadline
  that raises `TimeoutError` and stops the command in the box; and, for a
  provider that declares `supports_process_sessions` (`PROCESSES_CONTRACT`),
  stdin in and the exit as the last frame, a reattach that replays from an
  offset, one holder unless another takes over, a replay that never starts
  past its cursor, a signal that reaches only a running process, `close` that
  stops a process and forgets it, and an exited process that runs again when
  attached. A provider binds it in its own live tests; the built-in
  OpenSandbox provider runs it on each engine image in the E2E suite.

### Changed
- A sandbox backend that cannot look a sandbox up by its create assignment
  (no `supports_correlated_create`) creates sandboxes; every create path used
  to refuse it with `501 SANDBOX_CORRELATED_CREATE_UNSUPPORTED` at the first
  conversation. AstraBox creates each sandbox once on it: a create that raises
  fails the start with that error, and a start a platform restart interrupted
  is refused with `409 SANDBOX_CREATE_INTERRUPTED` rather than creating a
  second sandbox; a sandbox the backend made for that start is left to the
  backend's own expiry. See
  [Add a sandbox provider](docs/writing-a-sandbox-provider.md).

- `SandboxProvider.read_memory_headroom` and `read_listening_ports` have
  default implementations that read the box's cgroup v2 memory files and
  `/proc/net/tcp` through its `commands`, so a provider that declares
  `supports_isolated_sessions` no longer has to write them.
- A sandbox handle carries the box's files as a declared contract,
  `SandboxHandle.files` (`SandboxFiles` in `astrabox.seams.sandbox_data`):
  absolute paths taken literally, POSIX permission bits such as `0o640`,
  account names, and three typed failures, `SandboxPathNotFound`,
  `SandboxPathRejected` and `SandboxUnreachable`, which is now also a
  `ConnectionError`. The built-in provider implements it over the execd every
  bundled image carries, with `astrabox.providers.execd.ExecdFiles`, which
  another provider whose boxes run execd can reuse. A third-party sandbox
  provider's handle must provide `files`; the handle methods `get_filesystem`
  and `search_file_paths` (`SandboxEndpointFilesystem`) are removed.
- A sandbox handle runs commands through a declared contract,
  `SandboxHandle.commands` (`SandboxCommands`): one shell command line run as
  root, with an optional environment and a deadline kept on the caller's side,
  answered with a `SandboxCommandResult` of exit status, stdout and stderr. A
  non-zero exit is data; the box refusing the command raises
  `SandboxCommandRefused`, a run it gives no exit status for raises
  `SandboxCommandOutcomeUnknown`, and an unreachable box `SandboxUnreachable`.
  Core no longer passes the OpenSandbox SDK's `RunCommandOpts` or
  `ExecutionHandlers` or reads its `Execution`. The built-in provider implements
  the contract with `astrabox.providers.execd.ExecdCommands`; a third-party
  sandbox provider's handle must provide `commands`. A command whose report
  carried no exit status is no longer taken for a success.
- A sandbox handle's `get_endpoint(port)` returns a `SandboxEndpoint`
  (`astrabox.seams.sandbox_data`): an absolute `http(s)` URL and the headers
  every request to it carries. `get_signed_endpoint(port, expires_at=...)` is
  part of the handle contract and returns one whose URL carries a credential
  until `expires_at`; a backend that cannot sign raises the 501
  `SANDBOX_SIGNED_ENDPOINT_UNSUPPORTED`. `SandboxEndpointRef` is removed. A
  provider says which sandbox one of its endpoint strings names with
  `SandboxProvider.endpoint_names_sandbox`; a persisted endpoint whose backend
  cannot tell is resolved again from the sandbox id without the "discard
  unverifiable sandbox endpoint" warning.
- A sandbox handle runs long-lived processes through a declared contract,
  `SandboxHandle.processes` (`SandboxProcesses`): a process started from one
  shell command line is named by an id that any replica can attach to; one
  attachment holds it at a time and another may take it over; its output,
  stdout and stderr together, is numbered in bytes, and an attachment replays
  it from an offset the box still holds or fails with
  `SandboxProcessReplayGap`; `signal` and `close` act by id. The terminal of a
  conversation with its own box and the pi engine use it instead of execd's
  PTY API. A provider declares `SandboxProvider.supports_process_sessions`;
  the built-in provider implements the contract with
  `astrabox.providers.execd.ExecdProcesses`, and a provider without it returns
  `UnsupportedSandboxProcesses`, whose every operation raises the 501
  `SANDBOX_PROCESS_SESSIONS_UNSUPPORTED`.
- An Environment that pairs the pi engine with conversation tenancy, and an
  Agent that turns on the terminal panel in such an Environment, are refused
  with `400` on a sandbox backend that does not declare
  `supports_process_sessions`, instead of failing at the first conversation.
  An engine says it runs as a box process with
  `EngineRuntimeCapabilities.requires_process_sessions`.
- The file panel answers `503 SANDBOX_UNREACHABLE` when the box cannot be
  reached, where it answered 502; a refusal by the box stays a 502, with the
  box's reason in the server log. A path holding `$` is refused, where the
  panel read or wrote another path. Deleting a symlink removes the link
  itself, including a link to a directory, which failed, and a link to
  nothing, which reported success and stayed.

### Removed

- The runtime NAS mount of the shared Assistant root,
  `EnginePlatform.mount_assistant_workspace_storage` and its implementation,
  which nothing called, and the `assistant_workspace_root_preprovisioned`
  sandbox provider declaration that only it read.

### Fixed
- Channel sender allowlists and account links show the selected provider's
  identity format. Generic JSON accepts the original `sender` value; Satori
  uses `platform:user-id`.

- Administrators see the name a signed-in user's identity provider gives for
  the conversations that user starts, where they saw the user id. A failure to
  store the name fails the start instead of being ignored.
- An `astrabox.yaml` exported with `astrabox export` applies again, where the
  server refused it. `apply` sets an Agent's `display_name`, `icon` and `tags`
  inside `display_meta`, keeping the stored members the file does not name.
- An Agent edit that loses a race with a concurrent edit is refused with
  `409 AGENT_VERSION_CONFLICT` whatever it changes; one that changed only a
  name, description, tag or category was dropped and reported as saved.
- The Agents a new installation seeds could not be saved from the console
  (`model is required`). They are created with the deployment's model, and
  existing ones are given it when the server upgrades.
- A failed Agent, Environment or Assistant save shows its error beside the
  Save that was pressed. Agent forms also mark the field the error names
  until the next edit or save.
- A turn on a sandbox provider that declares `supports_turn_preparation` runs
  the provider's `prepare_turn` and reaches the engine, where every such turn
  was refused with `TURN_PREPARATION_FAILED`.
- Such a provider's `prepare_turn`, and the refresh of a conversation's MCP
  credentials, finish before each message is handed to the engine, including a
  message sent while a turn is running. A message whose sandbox cannot be
  prepared or whose credential cannot be refreshed is refused when it is sent,
  with `TURN_PREPARATION_FAILED`, `409 TURN_PREPARATION_USER_ACTION_REQUIRED`
  (the provider's user action in `error.evidence.user_action`) or the
  credential's error such as `VAULT_CREDENTIAL_EXPIRED`, and never reaches the
  engine.
- A user action a provider's `prepare_turn` asks for while a turn begins ends
  the turn with `TURN_PREPARATION_USER_ACTION_REQUIRED` and the provider's
  message, where it was reported as `ENGINE_INPUT_DELIVERY_FAILED`.
- The console's session record and **Errors** page name a session's running
  turn (`current_turn_id` of `GET /api/v1/admin/sessions/{session_id}/trace`,
  `turn_id` of `GET /api/v1/admin/errors`), where both showed none.
- Conversation and share-link file downloads stream a file of any size from
  the sandbox, where a file above 64 MiB was refused with
  `502 AGENT_RUNTIME_ERROR`. A failure after the download has started closes
  the connection short of its `Content-Length`. An upload now waits for the
  sandbox's answer for a time that grows with the file, where a large upload
  could fail with `503 SANDBOX_UNREACHABLE` while the sandbox was still
  writing it into place.

## [0.1.6] - 2026-10-10

**Upgrading:**

- a conversation's own box is limited to 1 CPU and 1Gi (requests 250m and 1Gi),
  and an Agent's shared box to 4 CPU and 4Gi (requests 1 CPU and 4Gi); every
  box was limited to 4 CPU and 4Gi with 200m and 768Mi requests.
  `ASTRABOX_SANDBOX_*` and `ASTRABOX_SHARED_SANDBOX_*` set them. Running boxes
  keep their size until they are replaced.
- the bundled sandbox server on a Docker host refuses a box that would take the
  memory limits of the boxes it runs, and their egress sidecars', past the
  host's memory less 4 GiB. `ASTRABOX_SANDBOX_QUOTA_MEMORY` sets another
  ceiling, and `unlimited` removes it.
- each box's egress sidecar is limited to 1 CPU and 128Mi on a Docker host. On
  Kubernetes, give the sandbox namespace a LimitRange with that container
  default; OpenSandbox 0.2.3 creates the sidecar without resources. See
  [Size sandboxes and cap what they use](docs/deploy.md#size-sandboxes-and-cap-what-they-use).
- an extension provider package must declare
  `features = ExtensionProviderFeatures(display_name=..., management_console=...)`
  on its `ExtensionProvider`, and implement `open_management_console` if it
  declares a console; registration refuses one that does not. The seam contract
  version (`SEAMS_API_VERSION`) is now 5.
- a deployment on the MongoDB repository backend must set
  `ASTRABOX_SCHEDULER_PROVIDER=none` (in `containers/.env` for a Compose
  installation), or install a scheduler provider that supports MongoDB, before
  upgrading. The built-in `dbos` scheduler keeps its
  schedules and Run history in the repository's SQL database, and startup now
  refuses it on a backend without one instead of starting with Schedule creation
  refused. With `none`, startup also refuses while an enabled scheduled Deployment
  is stored, because it would never run: disable or delete such Deployments
  before switching to `none`.

### Added

- A messaging provider can report a message and the permission to answer it as
  two signals with the same `dedup_key`, in either order:
  `ChannelInbound.signal="observation"` records the message as context only,
  and `"authorization"` runs it. AstraBox keeps one record per message, never
  runs an observation, runs an authorized message at most once with the text
  first recorded for it, refuses a signal that names another sender or
  conversation, never runs a message recalled before its authorization, and
  tells the participant when an authorization's message has not arrived after
  a day. See "Separate context and trigger feeds" in the provider guide.
- A messaging provider can group messages into conversations by reply chain.
  With `ChannelInbound.conversation_from_reference=True`, a reply continues the
  conversation of the message its `reference` names when AstraBox recorded
  that message, as an inbound message or as a reply it delivered; otherwise
  the reply's own `conversation_key` applies. Retained context follows the
  same conversations. See "Group messages into conversations" in the provider
  guide.
- A messaging trigger on an Agent can run each sender's messages as that
  sender's own AstraBox account (`execution_mode: "linked"`). Administrators
  link a sender (`platform:user-id`) to a user ID under **Linked accounts** on
  the trigger's page, or through
  `/api/v1/admin/agents/{agent_id}/deployments/{deployment_id}/account-links`.
  The account is resolved once per message and kept with it. A sender
  without a link, or whose account may not use the Agent, is refused with a
  notice and never answered as anyone else. `ASTRABOX_CHANNEL_ACCOUNT_RESOLVER`
  selects another resolver, such as one backed by a directory and registered
  at the `astrabox.providers.channel_accounts` entry point. A provider lists
  the modes its triggers may use in `ChannelDescriptor.execution_modes`; one
  whose work belongs to a person lists only `linked`.
- A deployment can run without an extension catalog:
  `ASTRABOX_EXTENSION_PROVIDER=none` (in `containers/.env` for a Compose
  installation, which now forwards the variable). Agent, Assistant and
  Assistant-defaults pages then show only the record's own MCP servers, Skills
  and packages and send no catalog request, and the catalog routes answer
  `409 EXTENSION_CATALOG_DISABLED`. A catalog selection a record already holds
  is not dropped: startup names each enabled Agent, Assistant and the Assistant
  defaults that hold one, new work for such a record fails with
  `EXTENSION_CATALOG_DISABLED` while its existing conversations stay readable,
  and its page lists the selection with **Remove selections**. Startup refuses
  an `ASTRABOX_EXTENSION_PROVIDER` that no installed provider registers. See
  [The extension catalog](docs/adding-tools.md#extension-catalog).
- `GET /api/v1/extension-provider` returns the selected extension provider's
  name, display name and whether it has a management console, or `null` when
  the deployment runs no catalog.
- AstraBox can be published below a path of a host it shares with other
  applications, such as `https://example.com/astrabox/`. Set
  `ASTRABOX_PUBLIC_PATH_PREFIX` to the path. A reverse proxy removes the path
  before forwarding, or a Python application mounts AstraBox at it. The
  prebuilt console, its API calls and event streams, the sign-in callback,
  cookie paths, share and file links, the MCP server URL and channel callback
  URLs all follow the path. A proxy that forwards the path instead of removing
  it is refused with an error that names the setting. LiteLLM's management
  pages cannot be served below a path. See
  [Publish AstraBox under a path](docs/deploy.md#publish-under-a-path).
- A deployment can enable several installed sandbox backends with
  `ASTRABOX_SANDBOX_BACKENDS` (comma-separated). The list must include
  `ASTRABOX_SANDBOX_BACKEND`, which stays the default; left empty, it enables
  only the default. Environments offer only enabled backends, and a record that
  names an installed backend the deployment does not enable fails with
  `409 SANDBOX_BACKEND_DISABLED` instead of being served by another backend;
  startup logs each enabled Environment that selects such a backend.
  A sandbox provider lists the variables only it reads in `owned_settings`, and
  startup warns when one is set while that backend is not enabled.
- A deployment sets the size of a conversation's own box with
  `ASTRABOX_SANDBOX_CPU_LIMIT`, `ASTRABOX_SANDBOX_MEMORY_LIMIT`,
  `ASTRABOX_SANDBOX_CPU_REQUEST` and `ASTRABOX_SANDBOX_MEMORY_REQUEST`, and of an
  Agent's shared box with `ASTRABOX_SHARED_SANDBOX_CPU_LIMIT`,
  `ASTRABOX_SHARED_SANDBOX_MEMORY_LIMIT`, `ASTRABOX_SHARED_SANDBOX_CPU_REQUEST`
  and `ASTRABOX_SHARED_SANDBOX_MEMORY_REQUEST` (Kubernetes quantities; in
  `containers/.env` for a Compose installation, which now forwards them).
  Prepared and replacement boxes take their kind's size. Startup refuses a value
  that is not a quantity and a request above its limit. A sandbox provider that
  cannot create a box of that shape raises `SandboxResourcesUnsupported`
  (`409 SANDBOX_RESOURCES_UNSUPPORTED`, naming the backend and the envelope)
  from `fit_resources` before anything is allocated.
- A deployment caps what each sandbox backend runs with
  `ASTRABOX_SANDBOX_QUOTA_BOXES`, `ASTRABOX_SANDBOX_QUOTA_MEMORY`,
  `ASTRABOX_SANDBOX_QUOTA_CPU` and `ASTRABOX_SANDBOX_QUOTA_CONCURRENT_CREATES`
  (in `containers/.env` for a Compose installation, which forwards them). Every
  box the backend runs for the deployment counts, across all replicas, at its
  limits plus its egress sidecar's: conversations' boxes, shared boxes,
  prepared boxes, boxes being created and boxes whose removal is unconfirmed. A
  box past a ceiling is not created; the conversation that needed it ends at
  once with an error naming the ceiling, the use and the limit.
  `GET /api/v1/admin/sandbox-quota` and the console's **Sandboxes** page show
  each ceiling, its use, and how many boxes are in use, prepared, starting and
  being cleaned up. A sandbox provider reports what runs beside each
  box through `per_box_overhead`, and whether a paused box releases its
  resources through `paused_box_releases_resources`. See
  [Cap what a sandbox backend runs](docs/deploy.md#cap-what-a-sandbox-backend-runs).
- Scheduled Deployments run through a scheduler provider selected with
  `ASTRABOX_SCHEDULER_PROVIDER`: `dbos` (the default, DBOS Transact embedded in
  the server process, as before) or `none`, which turns scheduled Deployments
  off — creating or enabling one then answers `409 SCHEDULE_UNAVAILABLE`. A
  package can add another engine at the `astrabox.providers.scheduler` entry
  point and check it with `astrabox.testing.scheduler_conformance`; see
  [Add a scheduler](docs/writing-a-scheduler-provider.md).

### Changed

- A channel message the Deployment's attention policy does not address is
  recorded as `OBSERVED` retained context and acknowledged with status
  `observed` (it was `ignored`), so a later signal for the same message that
  addresses the agent can run it. Refused senders and provider-classified
  events stay `IGNORED`.
- `execution_mode` (`owner`, `account` or `linked`) states whose account a
  messaging trigger's messages run as. `execution_user_id` applies only with
  `execution_mode: "account"`: send both to delegate, and
  `execution_mode: "owner"` to return to the Agent's creator; an
  `execution_user_id` without that mode is refused. Existing triggers keep
  running as before: one with an execution account runs as `account`, any
  other as `owner`. A replacement deployment service receives
  `execution_mode` on `create` when a request names it.
- A reply, quote or button press that would continue another account's
  conversation is refused with a notice to the sender. Before, a quote of the
  agent's reply there was refused silently, and a reply to a message that ran
  there, or a press of its button, was not refused at all.
- Retained context no longer depends on the account a message runs as: what
  was said in a room is context for whoever the agent answers there.
- `ChannelEvent.command_id` is removed and `CHANNEL_EVENT_VERSION` is 2. A
  streaming provider identifies the reply by `response_id`, with `turn_id`
  naming the Session turn that produced it.
- WeChat Official Account replies are refused with an explicit error before
  anything is sent. These replies already failed inside the adapter; inbound
  messages still reach the agent.
- The console names the extension catalog after its provider ("MCP servers
  from LiteLLM") instead of calling every catalog LiteLLM-managed, and an
  Agent's **Manage … in** buttons appear only when the provider declares a
  management console; the built-in registry declares none. The console
  session route (`POST /api/v1/agents/{agent_id}/extension-console/session`)
  keeps its path and body and opens the selected provider's console, answering
  `409 EXTENSION_CONSOLE_UNSUPPORTED` for a provider without one.
- An Agent read returns its catalog Skill selection (`extension_catalog`), as
  an Assistant read already did, and the Assistant defaults return the layer's
  catalog selection.
- An Assistant read's `inherited` summary lists the Skills the Assistant
  defaults select from the extension catalog as `catalog_skills`, apart from
  the Skills they write themselves (`skills`, which no longer includes them).
  The Assistant's profile and first-conversation welcome list catalog Skills,
  and the profile its catalog tool servers, only while the deployment runs a
  catalog; without one the profile says those selections are unavailable.
- A sandbox provider answers a box's memory and listening ports through
  declared `SandboxProvider` methods: `read_memory_headroom` returns a
  `SandboxMemoryHeadroom`, or `None` for a box without a memory limit, and
  `read_listening_ports` a `frozenset`. Both raise `SandboxUnreachable` (503)
  for a box that cannot be reached and `SandboxProbeFailed` (502) for an
  answer that cannot be read, instead of answering as if the box had no
  headroom or no listeners. A shared placement now fails, naming the probe,
  when either probe cannot be read, where it used to stop packing boxes or
  skip its port-collision check without a trace.
- `register_sandbox` checks every capability flag against one rule table,
  `SANDBOX_CAPABILITY_RULES`. A provider that declares a flag must implement
  every method the flag obliges (`supports_pause` brings `pause` and `resume`,
  `supports_client_pool` the pool methods and the new `client_pool_readiness`)
  and declare the flags it requires, or it is refused when it is installed.
  Saving an Environment or an Agent refuses what the selected backend has not
  declared: shared tenancy without isolated sessions, an Environment on a
  backend that cannot create boxes under a network policy, and prepared
  capacity where the backend's client pool cannot run here
  (`409 AGENT_PREWARM_UNSUPPORTED`). A new Agent's default prepared capacity is
  its backend's answer about that pool, where it was the presence of
  `ASTRABOX_AGENT_PREWARM_REDIS_URL`.
- Whether a box whose control plane still answers is really gone is the
  declared `assess_data_plane`, answering `ALIVE`, `DEAD` or `UNKNOWN`. Only
  `DEAD` replaces the box; a backend that cannot look answers `UNKNOWN`.
- The platform's box resource recipe is fitted by the backend that creates the
  box, through the declared `fit_resources`, and the create spec carries the
  fitted values. The OpenSandbox backend lowers the CPU limit to the host's
  CPU count only when its bundled server runs boxes on this host's Docker; an
  existing OpenSandbox service on Docker now receives the recipe as is, where
  it was clamped to the CPU count of the host running AstraBox.
- Core no longer asks a provider to discard a box's snapshots before
  destroying it. A provider whose pause leaves snapshots reclaims them in its
  own `kill`, as the OpenSandbox provider now does, so every destroy through
  the seam reclaims them, not only the one path that used to ask.
- The census of a shared box's active isolated sessions, consulted before the
  box is destroyed, is the declared `count_active_isolated_sessions`. It
  raises when the box cannot answer, where `count_live_isolated_sessions`
  returned -1; an unanswered census still leaves the decision to the
  ownership records.

### Fixed

- **Sign out** in the console's settings menu signs the user out; it did
  nothing.
- Interrupting a command in a conversation box's terminal stops it; the
  command ran on. The interrupt is now the terminal session's own `SIGINT`.
- A command in a conversation box's terminal shows its output while it runs
  and reports its exit as soon as it ends; short output appeared only when the
  command finished, and the exit about 10 s later.
- A PostgreSQL or SQLite outage answers `503 PERSISTENCE_UNAVAILABLE`
  (retryable) like a MongoDB one, instead of `500 UNEXPECTED_SERVER_ERROR`; the
  error's `owner` is `store` for every repository backend (it read `mongo`),
  and the console recognises the outage by its code.
- `ASTRABOX_DB_BACKEND` naming an installed repository plugin is used even when
  `ASTRABOX_DB_URL` has a `mongodb://` or `postgresql://` scheme; the URL used to
  select the builtin backend of that scheme and the plugin never loaded.
- Emptying a saved JSON block in the Agent, Assistant or Environment editor
  (custom MCP servers, packages, engine options) and saving clears it; the
  server kept the old value while the page showed none.
- A messaging Deployment whose bot is in several chats no longer drops a message
  whose platform number repeats one from another chat, and a quote reply no
  longer resolves into the wrong chat. Message identities now include the chat;
  replies to messages recorded before upgrading no longer find their
  conversation.
- A channel redelivery that takes over an expired or dead message runs the
  input and execution account the message was admitted with; it replaced them
  with the redelivered body and the Deployment's current execution account.
- Crash recovery no longer runs a channel message the attention policy did not
  address.
- Crash recovery of a channel message that reached its conversation only
  through the reply it quotes waits for that conversation's turn lock; it ran
  the turn without the lock.
- Retained group context quotes what each participant wrote; with a
  Deployment prompt prefix, every quoted message repeated the prefix.
- Slack: the agent's reply to a message in a thread is posted in that thread.
- Telegram forum topics: topics of different groups that share a topic number
  are separate conversations, and a reply reaches its topic's group instead of
  a chat named by the topic number. A forum topic's conversation starts a new
  Session after upgrading.
- Zulip: a stream topic is identified by its stream as well as its name, so
  same-named topics in two streams are separate conversations, and replies
  reach their stream or direct recipient; they were sent with neither. A
  stream topic's conversation starts a new Session after upgrading.
- Every concrete messaging platform now receives the addressing of the message
  a reply answers, which the official DingTalk and WeCom adapters read to send
  a direct reply one-to-one and to name the recipient.
- The background sweeps that reclaim sandboxes no record owns and retire
  sandboxes created with stale network wiring read only the `open_sandbox`
  backend. They now run for every enabled backend that can list its sandboxes,
  each on its own, so a deployment whose sandboxes come from another provider
  has them swept too, and one backend's failing control plane no longer stops
  another's sweep; workspace-view reconciliation reads each enabled backend's
  route the same way. A sandbox provider joins the sweeps by declaring
  `supports_inventory_listing = True` (registration checks that it implements
  `list_sandboxes` and `describe_sandbox`), and startup warns about each enabled
  backend that does not.
- A Claude background Agent that recovery closed after a server restart stays
  closed when the engine's retained progress reports reach the journal later;
  it reopened, with a stop operation and its earlier usage, until the replayed
  completion arrived.
- Reading a Claude conversation's child runs or a child's transcript no longer
  attaches the engine. When a server that held no runtime for the conversation
  (after a restart, or on another replica) served such a read, a finished
  background Agent's completion record was held until the parent's own
  continuation ended. Such a read now serves what the journal holds; a
  viewer's or channel's subscription attaches the engine as before.

### Security

- A Skill source whose HTTP(S) URL embeds a username or token
  (`https://user:token@host/repo`) is refused when the Agent or Assistant is
  saved and when its runtime is prepared. The URL was stored with the Agent,
  written to the Skill cache manifest and repeated in download errors. Keep the
  URL clean and assign an HTTP Basic (Git HTTPS) Vault credential for the
  repository, as private Plugin sources already require.
- An admission controller or secret store published as a class at its
  `astrabox.providers.admission` / `astrabox.providers.secrets` entry point is
  installed at startup. It was skipped, so a deployment's quota controller
  silently left every request admitted.

## [0.1.5] - 2026-10-09

This release gives every user an Assistant without setting one up, connects
Assistants and Agents to work apps through a connector hub, runs the scheduled
jobs an Assistant creates and delivers their results to its conversations and
messaging channels, and lets every engine load its own native extensions.
Re-run the installer to upgrade; existing secrets and conversation data are
retained.

**Upgrading:** an Agent's `plugin_repos` and `plugin_paths` are now `packages`
(each entry with `"kind": "claude-plugin"`) and `paths`, and an Assistant's
`mcp_config_override`, `skill_manifest_override` and `plugin_repos_override`
are now `mcp_servers`, `skills` and `packages`. Values stored under the old
names are not carried over: after upgrading, add an Agent's Claude Code plugins
again under **Packages**, and an Assistant's MCP servers, Skills and packages
on its record page. Connectors run only with the connector hub, which the
installer does not start: from a clone, add `containers/compose.connectors.yaml`
(and `containers/compose.connectors-google.yaml` for Google apps) as
[Run the connector hub](docs/deploy.md#run-the-connector-hub) describes.

### Added

- Every user has an Assistant without setting one up. The first visit creates
  a primary Assistant from the deployment's Assistant defaults
  (`POST /api/v1/assistants/primary`), and the rail lists the user's
  Assistants above Sessions. Opening one lands in its main conversation
  (`POST /api/v1/assistants/{id}/main-conversation`), where its scheduled jobs
  report back and whose unread mark the row carries; an empty one lists what
  the Assistant can use, and its header opens a profile for name, timezone,
  instructions, connected apps and the jobs it scheduled for itself
  (`GET /api/v1/assistants/{id}/scheduled-jobs`, read from the program's own
  store in the running workspace). An Assistant's earlier conversations open
  under its row, and Sessions lists Agent conversations only. The Home page's
  Assistant tab is removed.
- Assistant defaults: administrators set, in the console or at
  `/api/v1/admin/assistant-defaults` and its `/extensions`, the Environment new
  Assistants use, the model, organization instructions, and the Skills, MCP
  servers (own or from the extension catalog), packages, Agent-program
  configuration and Credential Vaults every Assistant inherits. An Environment
  the defaults name cannot be deleted. A deployment with one Environment that
  runs Assistants needs no defaults at all.
- Assistant triggers: messaging channels, schedules, and webhooks can target an
  Assistant, managed by its owner through `/api/v1/assistants/{id}/deployments`
  and the trigger form. Channel triggers gain an `allowed_participants` list,
  required on an Assistant.
- Connectors: people connect Gmail, Google Calendar and Drive, Notion, Linear,
  Jira and Confluence, GitHub, and Slack, and turn them on per Assistant or,
  for an Agent's managers, per Agent. A ContextForge connector hub
  (`containers/contextforge`, the v1.0.11 release with two patches that add
  Google offline access and per-user disconnect) holds and refreshes each
  person's tokens and forwards calls to the vendor. Connectors are platform
  MCP servers: the platform relays each call to the hub as the person the
  conversation acts for (an Assistant's owner, an Agent conversation's user),
  so no hub credential enters the sandbox. When an app is not connected, the
  agent is told so and can ask the person to connect it with a card in the
  conversation. An app a person connects is turned on in each of their
  Assistants, and a new Assistant starts with its owner's connected apps;
  turning one off on an Assistant keeps it off there. Google's apps run on the deployment's own
  google_workspace_mcp instances, because Google's MCP servers are a
  developer preview limited to your own organization. Administrators set each
  app up under **Connectors**; see `ASTRABOX_CONTEXTFORGE_*` and the
  `ASTRABOX_*_MCP_URL` variables.
- Unread replies: a conversation records when it last gained a reply
  (`last_output_at`) and when its owner read it (`read_at`,
  `POST /api/v1/sessions/{id}/read`). The console shows unread conversations
  in its list and, once the owner turns notifications on, shows a browser
  notification for each new reply, including one an Assistant sends on its
  own from a scheduled job or heartbeat, which also moves the conversation to
  the top of the list.
- Codex Agents take Codex plugins (`packages` of kind `codex-plugin`),
  including Claude Code, Cursor and Agent Plugins v1.0 plugin directories,
  installed by Codex from a local marketplace before each conversation starts.
- Assistants select MCP servers and Skills from the administrator-managed
  catalog, as Agents do, on their record page or through
  `/api/v1/assistants/{assistant_id}/extensions`.
- MCP servers an Agent's author declares now work on Codex, Pi and DeepSeek
  Harness too (stdio and streamable HTTP), each rendered into the program's
  own MCP configuration.
- DeepSeek Harness Agents take plugin Bundles as their web profile's
  `package.json` dependencies (`engine_options.profile_package`), installed
  with `dsh plugin` before each conversation starts.
- Agents on Codex, Pi and DeepSeek Harness take Skills, placed in
  `~/.agents/skills`, the Skills root all three scan. Where each engine
  discovers Skills is now its adapter's declaration rather than the Claude
  Code configuration directory.
- Every Assistant has AstraBox's `astrabox-proactive` Skill, shipped in the
  Hermes image, which teaches it to offer scheduled briefings and quiet
  monitors when it notices recurring work, and to set them up with the
  user's connected apps once they agree.
- An Assistant has a timezone, its owner's, which the console fills in from
  the browser. Hermes names it in every system prompt and reads the schedules
  of the jobs it creates in it, so a job set for 8 in the morning runs at the
  owner's 8.
- Assistants take Skills, Hermes plugins (`hermes-plugin`), Agent Plugins
  packages (`agent-plugin`) and Hermes `config.yaml` keys
  (`engine_options.config`, applied through Hermes' managed scope), edited on
  the Assistant's record page. Each engine declares what it accepts, and a save
  that names something the Environment's engine does not load is refused.
- Hermes scheduled jobs created by an Assistant now run, through Hermes'
  gateway scheduler in the image, and each run is reported back into the
  conversation that created the job, including its messaging chat.
- Output Hermes produces without a new message (`/loop` and `/heartbeat`
  ticks, finished background work) is published into the conversation and
  delivered to attached channels.
- Messaging channels show the question or approval an Agent is waiting on,
  after the reply written so far, with numbered options and buttons on
  Telegram and Discord. Participants answer by pressing a button, replying
  to the question, or sending the option number; the Agent continues the same
  task. Forms with several questions are asked one at a time.
- Channel provider seam: `ChannelInteraction` on `deliver_outbound` and
  `ChannelEvent` for providers that declare `supports_interaction_actions`, and
  `ChannelInbound.action` for a pressed button. `generic_json` replies carry a
  `message_id` and a structured `question`, and accept `reply_to` and `action`.
- Sandbox provider seam: `SandboxProvider.workspace_route()` returns the
  backend's `WorkspaceRoute` (`astrabox.seams.storage`), so a third-party
  sandbox backend can offer persistent workspaces through its own mounts. A
  route that cannot re-point a created sandbox declares
  `supports_late_binding = False`; Sessions that already have files then start
  on a new sandbox instead of a prepared one.

### Changed

- `plugin_repos` is now `packages`: each entry names its `kind`
  (`claude-plugin` for Claude Code) beside its Git source, and `plugin_paths`
  is `paths`. The Assistant fields `mcp_config_override`,
  `skill_manifest_override` and `plugin_repos_override` are now
  `mcp_servers`, `skills` and `packages`, as on an Agent. The error codes
  `PLUGIN_REPO_INVALID` and `PLUGIN_REPO_UNSUPPORTED_PROTOCOL` are now
  `PACKAGE_INVALID` and `PACKAGE_UNSUPPORTED_PROTOCOL`.
- An Assistant conversation is compressed while it is quiet, once its context
  is 40% full, instead of inside a reply the user waits for.
- An Assistant's Hermes profile state (memory, the skills it created or
  installed, scheduled jobs and its other per-profile stores) is saved in the
  platform database beside its conversation store and restored into a new
  box, so pausing or losing the sandbox no longer needs a persistent
  workspace volume to keep them.
- READY Assistant workspaces keep their sandbox lease renewed, and channel
  delivery keeps an engine reader attached, so an idle Assistant keeps running
  scheduled work and delivering it.
- A channel message that does not answer a waiting question now stops the
  waiting task before it runs. Previously a form was declined and the Agent
  continued on its own before reading the new message.
- Startup refuses `ASTRABOX_SANDBOX_WORKSPACE_VOLUME` when the default sandbox
  backend has no workspace route, instead of failing at the first conversation.

### Removed

- `SandboxProvider.created_sandboxes_self_expire`: no code read it.

### Fixed

- Editing an Agent while its prepared capacity was being rebuilt (for example,
  changing its Environment and then its prompt) no longer leaves a prepared
  sandbox running with nothing to retire it. Each client-pool namespace is now
  recorded on the Agent before it starts, so the next reconciliation retires it.
- A Codex, Pi, DeepSeek Harness or Hermes turn that fails mid-way, for
  example when its sandbox is stopped, no longer stays in the recovery scan,
  which re-queued it every ten seconds for as long as the server ran.
- `DELETE /api/v1/assistants/{id}/workspace` destroys the Assistant's sandbox
  before answering `destroyed: true`. It only changed the workspace's state,
  leaving the box running and free to be rebuilt without a request.
- An Assistant named like an Agent no longer puts its owner's conversations
  in that Agent's managers' session list.
- Deleting an Assistant deletes its conversations. They stayed behind and
  read as ready although none of them could continue without it.
- A page reloaded while a reply was streaming text shows that text. The
  session stream counted the reply's stored text as delivered once the page
  had received its last chunk live, so everything before that chunk was lost
  until the next reload.
- A message sent while a reply is running appears after that reply. The
  console placed it above the first reply of the turn until the page was
  reloaded.
- A prepared Pi conversation starts when its Agent declares a Pi package:
  the conversation no longer replays what the parked process wrote before
  it was claimed, where execd mixes the process's stderr, such as npm
  installing the package, into the JSON it reads.
- A Codex plugin's hooks run: Codex skips a hook until its hash is recorded
  as trusted, and the platform now records it for the plugins an Agent
  declares, as Codex's own review would.
- A Hermes plugin that declares Python dependencies starts under Limited
  networking: PyPI (`pypi.org`, `files.pythonhosted.org`), where Hermes'
  installer fetches them, is admitted for an Assistant with a Hermes plugin.
- A catalog-assigned MCP server works in an Environment that leaves
  `allow_mcp_servers` off: that setting admits MCP URLs declared on the Agent
  itself, and the deployment's extension gateway is now admitted as a platform
  destination.
- An Agent on Codex, Pi or DeepSeek Harness with a connector turned on no
  longer fails to start: the runtime planning counted the connector, a
  platform MCP server those engines reach through the platform, as MCP
  configuration they do not accept.
- DeepSeek Harness boxes no longer send conversations to DeepSeek: the
  harness's session-log upload and its OpenTelemetry feedback export, both on
  by default upstream, are turned off with the vendor's own switches.
- A Hermes scheduled run that answers `[SILENT]` is kept in the job's output
  and no longer delivered to the conversation or its channels.
- Listing connectors no longer fails when the connector hub's per-client rate
  limits trip; the bundled hub runs with them off, because every request
  reaches it from the AstraBox server and all of a deployment's people would
  share one client's allowance.
- A platform tool card, such as a connection request, stays in the
  conversation after its turn ends and appears in Assistant conversations.
- A Hermes reply started by the engine itself no longer ends the next user
  turn early with its own text.
- Recovering a Hermes turn after the server reconnects no longer discards the
  turn's own remaining output.
- A channel conversation no longer stops responding when the Agent waits on an
  approval or a decision: every later message was refused until it was dropped.
- Pi and Codex forms waiting in a channel conversation can be superseded by a
  new message.
- With a persistent workspace volume on Kubernetes, deleting a sandbox no
  longer logs `workspace view release failed` on every reconciliation while
  its Pod terminates; the view is released once the Pod is gone, and an error
  is logged only for a Pod that still mounts the view and is not terminating.
  `WorkspaceRoute.release_mounts` returns False for that wait.


## [0.1.4] - 2026-10-07

This release lets each Agent keep as many prepared runtimes as the conversations
it expects to start at once, including Agents whose conversations share a
sandbox, and starts prepared conversations faster. Re-run the installer to
upgrade; existing secrets and conversation data are retained.

**Upgrading:** the per-Agent prewarm switch is replaced by a prepared capacity,
and Agents created before this release have a capacity of 0, so their
prewarming is off after the upgrade. To keep a fast first conversation, set
**Prepared capacity** to 1 or more in each Agent's **Runtime and availability**
settings, or send `"prepared_capacity": 1` when updating the Agent.

### Added

- Per-Agent prepared capacity (`prepared_capacity`, 0 to 1000): how many new
  conversations can start at the same moment on a prepared runtime. New Agents
  get 1 where the deployment can prewarm. The Agent page shows how many units
  are ready against the target and when a conversation last found none, and
  `astrabox_prepared_capacity_misses_total` counts those misses.
- `ASTRABOX_PREPARED_CAPACITY_LIMIT` refuses an Agent write that would take the
  deployment's total prepared capacity above it.
- Agents whose conversations share a sandbox honour their capacity: each
  prepared sandbox carries as many conversation seats as its memory admits, and
  a burst of concurrent conversations each starts on a prepared seat.

### Changed

- **Breaking:** `prewarm_enabled` is removed from the Agent API, `astrabox.yaml`
  documents and the console; use `prepared_capacity`, where 0 turns prewarming off.
- Changing an Agent's managed MCP selection replaces its waiting prepared
  runtimes, because engines load their MCP servers when they start.
- Prepared conversations start faster: on a Docker host, a claim no longer asks
  Docker for image tags, and gateway-key cleanup and recovery lookups moved off
  the claim path.
- Update the console's AI SDK and Vite families, the end-to-end suite's MCP SDK
  and Hono, and ruff, mypy and anyio.

### Fixed

- Prewarm replenishment stalled for up to 13 minutes after a server restart;
  a restarted server resumes it at once, and another replica takes over within
  about two and a half minutes when one stops for good.
- Collect the platform MCP bindings of prepared runtimes that expired unclaimed.
- A fresh developer install passes `make typecheck` again with version 37 of
  the Kubernetes Python client, which types model fields as optional.

## [0.1.3] - 2026-10-05

This release adds platform-hosted artifacts, updates all five bundled engines,
and fixes DeepSeek Harness images, plans and questions, Pi workflow children,
Hermes history, and session recovery after a backend restart. Re-run the installer to upgrade; existing settings,
secrets, and conversation data are retained.

### Added

- Platform-hosted Agent and Assistant artifacts through built-in, origin-scoped
  `artifacts` MCP tools, with immutable versions, a console viewer and gallery,
  revocable shares, live data and presence, downloads, and consent-controlled
  model requests and Agent runs. Pinned shares fix content under current runtime
  policy; messaging-channel Sessions exclude the tools, and each Agent has an
  Artifacts switch (`artifacts_enabled`, on by default) that removes them from
  its conversations.

### Changed

- Update the bundled engines to Claude Code 2.1.287 (Python SDK 0.2.163),
  Codex 0.160.0, DeepSeek Harness 0.2.0-rc.2, Pi 1.0.0, and Hermes 0.21.5.
- Update Pi's sub-agent extension to 0.74.0, including its upstream Pi 1.0
  child-start compatibility fix, and use its current workflow input.
- Support DeepSeek Harness's native Messages and Files API credential delivery
  alongside its Chat Completions gateway route. DeepSeek catalog models now
  require a Messages-compatible model endpoint.
- Read DeepSeek Harness's current tool-result messages in the main conversation
  and child transcripts, including retained output after backend restarts.

### Fixed

- Preserve native tool identities and complete plan text in DeepSeek Harness
  plan reviews, including approval and the resumed conversation.
- Preserve complete engine usage data in conversation history.
- Route DeepSeek catalog models through LiteLLM's native provider so Messages
  tool histories retain their order during multi-step tasks.
- Carry gateway-declared image capabilities into DeepSeek Harness's model
  configuration so vision-capable gateway aliases can read images.
- Restore DeepSeek Harness image attachments from the platform database after
  sandbox replacement, so earlier images remain usable without re-uploading.
- Preserve conversation ownership when reattaching a runtime after a backend
  restart, including control operations and continued messages.
- Apply nested session cursor filters in SQL, avoiding reads of earlier pages
  while retaining conversation ownership, visibility, and ordering.
- Clean up newly allocated sandbox pool members when creation is cancelled,
  preserving members already handed to a conversation.
- Preserve Hermes's native binary session identities when saving and restoring
  its conversation database after sandbox replacement.
- Read complete saved Hermes child conversations, including tool arguments,
  results, the final reply, model, and usage, without requiring the original runtime.
- Keep Pi workflow children visible with their current names and controls,
  including updates that do not change a child's running state.
- Show Pi tool failures as failed in the live conversation and retained history,
  preserving the complete error output and allowing the conversation to continue.
- Prevent a delayed sandbox lease check from overwriting a newer renewal for
  conversations, shared Agents, and Assistant workspaces.
- Answer a dismissed DeepSeek Harness question with the engine's own
  cancellation result, so the conversation continues normally afterwards.
- Open Hermes conversations with long saved histories quickly by reading their
  native snapshot through its indexed batch instead of scanning earlier snapshots.
- Keep what you type into a new conversation while it starts: a history read
  that arrives after the Session is ready no longer remounts the composer.

## [0.1.2] - 2026-10-01

This release fixes conversation recovery, background reply delivery, Pi dialogs,
long-history navigation, and prepared sandbox admission. Re-run the installer
to upgrade; existing settings, secrets, and conversation data are retained.

### Added

- Voice input in Web conversations through the existing model gateway. Transcripts
  are appended to an editable draft without sending automatically; failed
  recordings can be retried or discarded. Administrators can configure one or
  more transcription models. See the [voice input guide](docs/voice-input.md).
- Administrators can assign a separate execution account to a channel. Conversation
  history and retained context stay isolated when switching between accounts.
- Messaging destinations receive new main-Agent replies from native background
  work and extensions without waiting for another inbound message.
- An optional overlayfs snapshot differ for OpenSandbox Kubernetes nodes, with
  native fallback and [installation guidance](docs/providers/opensandbox-snapshot-differ.md).
- Delete unused Environments from the management console. Active Agent and
  Assistant definitions, and runtime resources awaiting cleanup, prevent deletion.

### Changed

- Web, built-in messaging platforms, and installed channel providers consume
  the same Session output, with reply identities and restart-safe replay.
- Reduce remote commands when installing Pi and DeepSeek Harness instructions
  and Hermes configuration files, retaining content verification and atomic replacement.

### Fixed

- Stop Pi's native dialog as well as its active turn, allowing the next message
  to be answered without leaving an extension waiting for a response.
- Keep Pi's current reply and tool results together when another message is
  queued during a tool call.
- Preserve an autonomous reply's complete text and tool results when a new
  Web input arrives, including DeepSeek Harness after backend restart and Pi
  while the previous reply is still running.
- Restore protected credentials and isolated execution sessions after snapshot
  resume, preserving the conversation's sandbox, account and workspace.
- Install Pi and DeepSeek Harness instructions in the conversation’s own
  workspace when cold-starting inside a shared sandbox.

- Clear confirmed-missing sandbox bindings on deleted Agents, avoiding repeated
  cleanup while preserving bindings that changed during the sandbox check.
- Show the prepared sandbox and preparation time on Agent records, and stop
  reporting expired shared slots as ready capacity.
- Withdraw prepared slots when their sandbox is confirmed missing, and fall
  back to a fresh sandbox if prepared compute disappears during handoff.
- Recheck shared sandbox memory before claiming a prepared runtime, accounting
  for concurrent admissions and rejecting slots that expire during the check.
- Preserve the current question and selected answers when older conversation
  events are replayed after reconnecting.
- Show when a Session record was last read and let operators refresh it while
  a turn is running, so newly recorded incidents can be inspected immediately.
- Preserve the reading position when loading older messages with different
  heights in a long conversation.
- Keep the latest messages visible when an idle history refresh appends replies
  and the reader is already at the bottom of the conversation.
- Keep earlier file changes visible in Diff after reloading a long conversation,
  even when those changes are outside the loaded message history.
- Continue scanning older background tasks when newer completed records fill the
  scan window, so their results can still reach the conversation.
- Track Claude background tasks before the parent turn finishes, preserving
  their results if the parent runtime is lost while the child keeps running.
- Administrator-terminated sessions publish their terminal state and reject
  new messages before automatic runtime recovery. Active sessions still
  recover after sandbox reclamation, and explicit manual recovery remains available.

## [0.1.1]

Upgrading is strongly recommended for every 0.1.0 installation: it fixes
sandbox isolation and access-control vulnerabilities, and engines that could
not complete a first turn on the one-command install. Re-run the installer to
upgrade; settings, secrets and data are kept.

Sandboxes that 0.1.0 started keep their old port bindings until they are
replaced. To close that exposure right away, remove them on the AstraBox host
after upgrading:

```bash
docker ps -aq --filter label=opensandbox.io/id | xargs -r docker rm -f
docker ps -aq --filter label=opensandbox.io/egress-sidecar-for | xargs -r docker rm -f
```

Each conversation continues on a new sandbox with its history. Files in a
removed sandbox's workspace are kept only with the optional persistent
workspace volume.

### Security

- **Sandbox services were reachable from the network.** Each sandbox's command
  and file services were published on every host interface without
  authentication. They are now bound to the Docker bridge gateway only.
- **A sandbox could reach the management API.** With Unrestricted networking,
  code in a sandbox could call the platform API, which in no-login mode acts as
  an administrator. The server no longer publishes its API on the Docker
  bridge; the scoped sandbox edges reach it over a private network.
- **A sandbox could reach another sandbox.** Every sandbox now denies the
  Docker bridge subnet, apart from the scoped edges, in every networking mode.
- **Cloud metadata and raw sockets.** `169.254.0.0/16` is denied in every
  networking mode, and sandbox containers no longer have `NET_RAW` (Docker).
- **Agent fields could widen a sandbox's access.** Plugin, Skill and MCP hosts
  written by an Agent author are now checked against the Environment's policy.
  Private, loopback, link-local and Docker bridge hosts are refused unless an
  administrator has explicitly admitted them in that Environment.
  `deploy_key_secret_name` resolves only names listed in
  `ASTRABOX_DEPLOY_KEY_SECRET_NAMES`, an author's MCP definition cannot select
  the platform's gateway credential, and the Git HTTPS token is sent only to
  `ASTRABOX_GIT_HTTPS_TOKEN_HOST`. Refusals are `403` with registered codes.
- **Team login: members could become administrators.** A member could request
  `astrabox:admin` in their own token. API scopes now count only on tokens
  issued to the configured API client; a user's token carries the user's role.
- **Team login: bundled Casdoor defaults.** The built-in Casdoor administrator's
  default password is replaced with a generated secret at first start, and
  AstraBox accepts only accounts of the configured organization
  (`ASTRABOX_CASDOOR_ORGANIZATION`, default `astrabox`).
- **The name-only egress mode is refused.** `ASTRABOX_SANDBOX_EGRESS_MODE=dns`
  enforces no address rule, so the cloud metadata deny, the Docker bridge deny
  and address entries in Limited allow lists would not apply. The server now
  refuses to start with it instead of warning.
- **IPv6 stays off in every sandbox.** AstraBox now sets OpenSandbox's
  `egress.disable_ipv6` itself instead of relying on its default, so sandboxes
  have no IPv6 route even where the Docker daemon enables IPv6.
- **The server never offers sandboxes its own address.** With
  `ASTRABOX_MCP_PROXY_BASE_URL` unset, the server used its own container
  address as the sandbox callback base, and the protected embedded gateway used
  it as the private gateway address; either let a sandbox reach every port the
  server listens on. Neither is derived any more: an unset callback base fails
  the first sandbox, and the embedded gateway refuses to start without a
  gateway address. The maintained Compose stack sets both to the sandbox edge.
- **Kubernetes sandboxes lose `NET_RAW`.** Sandbox containers on Kubernetes
  could open raw sockets, which Docker sandboxes lost in 0.1.1. The bundled
  lifecycle server now creates every sandbox with `NET_RAW` dropped, through
  the OpenSandbox BatchSandbox template. With
  `ASTRABOX_SANDBOX_SERVER_KUBE_WORKLOAD_PROVIDER=agent-sandbox` the server
  logs a warning instead, because that provider reads a template AstraBox does
  not write.
- **Hermes' session token no longer reaches proxy logs.** AstraBox sent the
  token that opens an Assistant's Hermes backend in the connection URL, and the
  OpenSandbox ingress gateway and the sandbox's command service log every
  request URL. It now travels in a request header, and the Hermes image moves
  it to where Hermes reads it inside the sandbox. Rebuild or pull the
  `sandbox-hermes` image together with the server.
- **The Hermes backend credential is no longer computable from a box's
  identity.** The token that opens an Assistant's Hermes backend was a hash of
  the box's account and home directory, with no deployment secret, so anyone
  who could reach the backend port and knew those identifiers could present it.
  On Kubernetes the sandbox Pod has no ingress firewall, so that port is
  reachable from elsewhere in the cluster. The token is now derived from the
  deployment's own secret and cannot be reproduced from the identity alone.
  Rebuild or pull the `sandbox-hermes` image together with the server.
- **Claude Code and Codex sandboxes admit only the platform on their engine
  ports.** A Claude Code sandbox's runner handed its live conversation to any
  connection that named the conversation's id, which the API shows and which
  the runner's own refusal revealed to a peer that named a wrong one. A Codex
  sandbox's app-server port relayed every connection to the server. On
  Kubernetes a sandbox Pod has no ingress firewall of OpenSandbox's making, so
  any pod in the cluster could reach both, and in an Agent-shared sandbox every
  other conversation could. Both now require a credential derived from the
  deployment's own secret and the sandbox's identity, and refuse a connection
  without it before naming or relaying anything. A new Claude Code sandbox's
  runner also refuses to be prepared until AstraBox has written that
  credential into the sandbox, so the first connection to reach it cannot
  claim it. Rebuild or pull the
  `sandbox-claude-code` and `sandbox-codex` images together with the server;
  sandboxes started before the upgrade keep the old behaviour until they are
  replaced.
- **The sandbox's :8080 services were open to any caller that reached the
  port.** The agent-infra base image serves a file and shell API, a terminal,
  JupyterLab, a VNC desktop, code-server and an MCP hub on :8080 and left them
  unauthenticated, so an unauthenticated request ran arbitrary commands in the
  box. On Kubernetes every Pod in the cluster can reach that port, and on Docker
  every container on the default bridge can, including through the address the
  egress sidecar publishes on the bridge gateway — cross-tenant code execution.
  AstraBox now sets the base image's own `SANDBOX_API_KEY` per box, derived from
  the deployment secret and the box's identity, so the port refuses a caller
  without it. Exposed-port links never carry that credential: port 8080 cannot
  be exposed, and previews use the agent's own web server port. The
  services AstraBox does not use — JupyterLab, code-server, the VNC desktop, the
  browser and the Node REPLs — no longer run at all. Rebuild or pull the
  `sandbox-*` images together with the server.

### Added

- **Team login from the installer.** `ASTRABOX_INSTALL_TEAM_LOGIN=casdoor` turns
  on the bundled Casdoor login; set `ASTRABOX_CONSOLE_ORIGIN` and
  `ASTRABOX_OIDC_ISSUER` for a deployment behind a reverse proxy. The release
  bundle now contains the login overlay.
- **Langfuse tracing through OpenTelemetry.** The bundled gateway sends traces
  with LiteLLM's OTel integration when `LANGFUSE_PUBLIC_KEY` and
  `LANGFUSE_SECRET_KEY` are set, and sends nothing otherwise.
- **Single-container deployment.** `ghcr.io/colton-z/astrabox:0.1.1` runs the
  platform with `docker run`; it keeps its data in a Docker volume and creates
  separate sandbox containers from the matching `sandbox-*` images. See the
  [all-in-one guide](docs/all-in-one.md).

### Fixed

- Assistant workspaces on persistent volumes prepare their private directory
  ownership before startup checks. Replacement sandboxes reuse the same numeric
  account so the existing workspace and Hermes profile remain writable.

- A conversation replacing a lost sandbox could fail its next message because
  background cleanup deleted the replacement during startup. Cleanup now
  preserves the replacement while the conversation's accepted turn is active.
- Prepared-runtime status keeps the existing pool identity while an Agent
  configuration change prepares a replacement.
- The first model request of the bundled gateway failed with
  `400 Invalid request format` for Pi, Hermes, DeepSeek Harness and Codex.
- DeepSeek Harness and Hermes could not start on the one-command install; the
  server now connects to sandboxes directly instead of through the lifecycle
  server's relay.
- Sandboxes could not be created on hosts with fewer than four CPUs.
- The server restarted once during a fresh install while the model gateway
  finished its first boot.
- `docker stop` now stops AstraBox before the services it depends on.
- Claude Code ran without its own system prompt when an Agent had no
  instructions (including the seeded Agent) and its sandbox started cold. It
  now always runs on Claude Code's preset, with Agent instructions appended.
- DeepSeek Harness failed every turn on models other than DeepSeek's (it asked
  for a 256,000-token output). Other models now use the harness's generic
  gateway route with its standard limits.
- Conversation titles and process summaries were never generated on the
  one-command install. Every turn logged `session title generation failed`
  and the conversation kept the Agent's name, because the server sent these
  requests to the sandbox-only gateway name `gateway.astrabox.test`. The
  server now uses the gateway's server-side address and its own gateway
  credential, as model discovery does. The `ASTRABOX_TITLE_MODEL_*` settings
  still override both.
- A lost sandbox now produces the registered, non-retryable `SANDBOX_GONE`
  result; input that was never delivered produces the registered,
  non-retryable `INPUT_NOT_DELIVERED` result instead of looking like a failed
  agent turn.
- Codex child command cards recover an empty command result from the same
  call's recorded native output after the child finishes.
- **Conversations stopped answering after a restart.** On the one-host Docker
  stack, the two sandbox edges can come back at different Docker bridge
  addresses after `docker compose stop` and `start`, or after an edge restarts.
  A conversation whose sandbox was created before then could not reach the
  model: each message retried for about six minutes and failed. Sandboxes now
  record the addresses they were created with; the server removes those
  created with other addresses, and the next message takes a new sandbox, as
  after any other sandbox loss. A server that sees an edge move while it runs
  exits so that Docker restarts it. Sandboxes started by 0.1.0 carry no such
  record; after upgrading, remove them with the commands at the start of these
  notes if a conversation stops answering after an edge restart.
- **`docker stop` reported a failure.** A stop that completes now exits with
  status 0 instead of 241. A process killed by a signal reports 128 plus the
  signal number.
- **Hermes Assistants could not start behind the OpenSandbox ingress
  gateway.** The gateway that Secure Access requires on Kubernetes replaces the
  `Host` header, and Hermes refuses a `Host` other than its loopback address,
  so the workspace never became ready. The Hermes image now presents the
  address Hermes expects, and the server connects to the sandbox address it
  was given, which wildcard gateway routes also need. Rebuild or pull the
  `sandbox-hermes` image together with the server.
- **The Kubernetes Compose stack ignored the ingress settings.**
  `ASTRABOX_SANDBOX_SECURE_ACCESS`, `ASTRABOX_SANDBOX_ENDPOINT_SCHEME` and the
  `ASTRABOX_SANDBOX_SERVER_INGRESS_*` settings never reached the server, so
  sandboxes were served without Secure Access even when it was set. They are
  now passed through, and on Docker the server refuses to start with Secure
  Access set instead of ignoring it.

### Changed

- A user's own OAuth token no longer needs `astrabox:*` scopes; it can call
  every route the user can reach in the console. Tokens issued to OAuth clients
  other than the console and the API client are refused.
- Existing Agents that reference a deploy key name not listed in
  `ASTRABOX_DEPLOY_KEY_SECRET_NAMES` are refused when a Session starts.
- `ASTRABOX_SERVER_SANDBOX_PORT`, `ASTRABOX_MODEL_GATEWAY_HOST_PORT` and
  `ASTRABOX_GATEWAY_DNS_HOST_PORT` are no longer used; remove them from
  `containers/.env`.
- Docker deployments now require Docker Engine 26.0 or later and the Compose
  plugin 2.17.0 or later. The installer checks both before starting.
- **New Agents keep a sandbox ready.** An Agent created without a prewarm
  choice, from the API, the console, the CLI or the seed of a fresh
  installation, now has prewarming on wherever the deployment can prewarm
  (`ASTRABOX_AGENT_PREWARM_REDIS_URL` is set, as in every bundled Compose
  deployment), so its first conversation claims a prepared sandbox instead of
  starting one. Each such Agent holds one idle sandbox. Existing Agents keep
  their setting. The cost per deployment and how to turn it off are in
  [Plan capacity for prepared sandboxes](docs/deploy.md#plan-capacity-for-prepared-sandboxes).

### Documentation

- A reverse-proxy guide for team login: public URLs, and keeping Casdoor's
  administration pages private.
- A sandbox network boundary section in the deployment guide.
- The AstraBox CLI and the plugin interfaces are introduced on the site and in
  the README.

## [0.1.0]

First public release: a self-hosted runtime that turns the Agent programs you
already use into managed cloud Agents, on your own infrastructure and with your
own models.

### Added

- **Five Agent programs behind one platform.** Claude Code, Codex, Hermes,
  DeepSeek Harness and Pi each run through their own engine adapter. The vendor
  program owns its agent loop and its native session; AstraBox owns placement,
  sandbox lifecycle, transport, streaming, credentials and orchestration state.
  Adapters are entry points, so a deployment can install its own.
- **Sandboxes through the OpenSandbox lifecycle API.** One Docker host or a
  Kubernetes cluster runs the sandboxes; a deployment can also point at an
  OpenSandbox service it already operates. Conversations get their own sandbox,
  or share an Agent-owned one through isolated Linux accounts.
- **Prepared capacity.** An Agent keeps warm sandboxes ready, so a conversation
  starts in seconds instead of waiting for a cold container, and resumes the
  same way after its box is gone. Idle boxes pause or terminate by the
  Environment's own rule.
- **Recovery that keeps the conversation.** Every engine's native session store
  is kept in the platform database and restored for the supplier's own resume,
  so a lost sandbox, a restarted server or a replaced box does not cost the
  conversation its history. Persistent workspace volumes stay optional.
- **Web console and HTTP API over the same resources.** Agents, Environments,
  Sessions, Events, Assistants, Deployments, Vaults and channels are one set of
  records; the console and the API operate them the same way. Events stream over
  SSE with tool approval, interruption, reconnect and durable history. The
  console ships in English and Simplified Chinese.
- **Any model through the bundled gateway.** Model requests go through LiteLLM,
  so Anthropic, OpenAI-compatible and local providers all work; an Environment
  names the route, never a vendor key.
- **Credentials the sandbox never holds.** Vault credentials are injected
  outside the sandbox at its egress boundary — model keys, MCP server
  credentials and HTTP Basic repository access. The Agent sees a placeholder;
  a backend that cannot inject reports it instead of degrading.
- **Tools: MCP servers, Plugins and Skills.** Anonymous direct MCP servers,
  managed MCP servers with administrator-held secrets through the gateway, and
  each program's native Plugin and Skill formats.
- **Deployments.** Schedules, webhooks and manual runs start Agents without a
  person present, and messaging channels connect them to chat platforms through
  official Satori adapters.
- **Assistants.** A long-lived Agent with one durable shared workspace across
  its conversations.
- **Identity.** Single-user with no auth out of the box; `trusted_header`,
  verified `jwt`, and OIDC (a bundled Casdoor deployment) add team login,
  ownership and an administrator surface by configuration.
- **One-command install.** `curl -fsSL .../install.sh | bash` pulls published
  images and starts the Compose deployment: API and console, PostgreSQL, Redis,
  the model gateway, the messaging gateway and the local sandbox service.
  Building from source stays documented.
- **Observability.** Prometheus metrics, and OpenTelemetry tracing to a
  collector of your choice (Langfuse included) when you switch it on.
- **Extension seams.** Sandbox backend, storage, model access, secret store,
  repository, identity resolver and engine adapter are all entry points with
  versioned contracts and conformance suites, so a deployment can replace one
  without forking the platform.
