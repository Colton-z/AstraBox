# AstraBox Private Beta · 60 秒开跑生产力模板包 / 60-Second Productivity Templates

别让每月清零的 **Claude Max 免费 API 额度**、**Sign in with ChatGPT 订阅额度** 或 **DeepSeek** 闲置吃灰。  
拿完邀请码后，用这 3 套现成模板，60 秒内把它们跑成 **7×24 云端 Agent**、**静默群聊同事** 与 **有版本、可分享的实时交互网页（Artifact）**。

Don't let expiring monthly **Claude Max free API credits**, **Sign in with ChatGPT plan usage**, or **DeepSeek** quotas sit idle.  
Start from these 3 validated templates and turn them into **24/7 cloud Agents**, **quiet group-chat teammates**, and **versioned, shareable live Artifacts** in 60 seconds.

---

## 模板一览 / Templates

| 目录 / Folder | 场景 / Use Case | 默认引擎与额度 / Engine & Quota | 第一眼可见结果 / First Visible Output |
| :--- | :--- | :--- | :--- |
| [`01-daily-research-artifact/`](./01-daily-research-artifact/README.md) | 每日深度调研 & 实时交互看板<br>Daily research & live interactive dashboard | `claude_code` (`anthropic_api_key`) 或 `deepseek_harness` (`litellm`) | 每天 `08:00` 自动增量更新的 `react` Artifact 看板（带版本历史与免登录分享链接） |
| [`02-silent-group-teammate/`](./02-silent-group-teammate/README.md) | 静默群聊同事（`agent_decided` + `reply_to_channel`）<br>Quiet group-chat teammate | `claude_code` (`anthropic_api_key`，无需额外 judge 模型) | 群里日常零刷屏，遇报错/查证自动跑工具并丢出结论或 Artifact 链接（Telegram / Slack / Discord / 飞书） |
| [`03-cloud-coding-swarm/`](./03-cloud-coding-swarm/README.md) | 云端异步代码与并行助手<br>Async cloud coding & parallel MCP workers | `codex` (`chatgpt_plan`) + `claude_code` (`anthropic_api_key`) | 合盖后台跑代码/调研；附本机 Claude Code 接 `astrabox mcp serve` 与 `/api/v1/mcp` 配置片段 |

---

## 60 秒 3 步开跑 / 3-Step Quickstart

### ① 点击邀请链接激活账号 / Activate your invite link

打开你的内测邀请链接：

```text
https://cloud.astrabox.ai/beta/activate?code=...
```

完成账号激活并登录后，获取你的实例地址与 CLI Token（默认 cloud 节点通常为 `https://cloud.astrabox.ai`）：

```bash
export ASTRABOX_ENDPOINT=https://<your-astrabox-host>
export ASTRABOX_TOKEN=<your-cli-token>
```

### ② 连接 Claude Max 免费 API Key 或 Sign in with ChatGPT / Connect your model account

按你手里有的额度任选（可同时绑定多个）：

```bash
# Claude Max 每月免费 API 额度（或其他 Anthropic API Key，无回显安全录入）
astrabox model-account add anthropic --label "Claude Max API"

# OpenAI Sign in with ChatGPT 订阅额度（浏览器授权，回环至 127.0.0.1，Token 仅存服务端）
astrabox model-account login chatgpt --endpoint "$ASTRABOX_ENDPOINT"
```

> 使用 **DeepSeek**？无需绑定个人账号，直接使用模板 `01` 中预置的 `deepseek-research` RuntimeProfile（走部署的 LiteLLM 网关）。

### ③ 用 `astrabox apply` 导入模板 / Import a template

先用 `diff` 零写入预览，再用 `apply` 导入（这里以 `01` 为例）：

```bash
astrabox diff  -f examples/beta-templates/01-daily-research-artifact/astrabox.yaml
astrabox apply -f examples/beta-templates/01-daily-research-artifact/astrabox.yaml
```

> 导入 `02-silent-group-teammate` 前，请先按其 README 在同目录放好 `telegram-credentials.json`（或替换为 Slack / Discord / 飞书片段）。

### 验证第一个可见结果 / See your first result

先查出刚导入的 `agent_id`，再通过 `astrabox agent task start` 提交任务（`--message-id` 用于幂等防重）：

```bash
astrabox get agents

# 模板 01：立即生成可交互看板 Artifact
astrabox agent task start <daily-research-artifact-agent-id> \
  --message-id research-01 \
  --wait \
  --message "Create the initial Daily Research Radar react artifact tracking AI coding agents over the last 7 days with source links and dates."

# 模板 03：让云端 Codex（ChatGPT 订阅额度）直接干活
astrabox agent task start <cloud-coder-codex-agent-id> \
  --message-id codex-audit-01 \
  --wait \
  --message "Audit this repository layout and summarize the top 3 maintainability risks as a concise markdown Artifact."
```

打开 Web 控制台 **Artifacts**（`/artifacts`）即可交互浏览、查看版本历史并点击 **Share artifact** 生成分享链接；模板 `02` 拉入群聊后发一条日常闲聊验证静默，再丢一条报错或需要核实的问题即可看到它自动调用 `reply_to_channel` 回复。

---

## 安全与配置说明 / Security Notes

- **零明文密钥**：所有 `astrabox.yaml` 模板均不含 API Key、Bot Token 或 OAuth 凭证；`astrabox.yaml` 不会展开 `${VAR}` 环境变量。
- **按会话所有者计费**：`anthropic_api_key` 与 `chatgpt_plan` 均要求 `sandbox_tenancy: conversation` 且 Agent 的 `prepared_capacity: 0`。
- **切勿提交凭证文件**：若在模板目录本地创建了 `*-credentials.json` 或含真实 Token 的 `.mcp.json`，请确保已加入 `.gitignore`。
- **校验参考**：每个模板均针对 `astrabox/cli/document.py` 与 `astrabox/core/service/orchestrator/{agent_schema,runtime_profile_schema,deployment_schema}.py` 校验通过，随时可用 `astrabox schema agent` / `astrabox schema runtime_profile` / `astrabox schema deployment` 核对目标部署字段。

---

## 相关文档 / Related

- CLI 命令参考：[`docs/cli/commands.md`](../../docs/cli/commands.md)
- 模型账号与 ChatGPT / Anthropic API 接入：[`docs/models.md`](../../docs/models.md)
- Artifacts 交互能力与分享规则：[`docs/artifacts.md`](../../docs/artifacts.md)
- 群聊 `agent_decided` 与 `reply_to_channel`：[`docs/channels.md`](../../docs/channels.md)
- 远程 MCP `/api/v1/mcp`：[`docs/agent-mcp.md`](../../docs/agent-mcp.md)
