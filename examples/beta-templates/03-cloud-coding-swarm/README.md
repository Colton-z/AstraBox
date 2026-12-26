# 03 · 云端异步代码与并行助手 Agent

把 **OpenAI Sign in with ChatGPT 订阅额度**（跑 Codex）和 **Claude Max 免费月度 API Key**（跑 Claude Code）接进云端独立沙盒：**合上笔记本任务照跑**，同时让本机 Claude Code 通过 MCP 把调研、单测、重构并行派发给云端 Agent。

---

## 模板包含两个并行云端 Agent

| Agent | 引擎 | 计费来源 | 典型分工 |
| :--- | :--- | :--- | :--- |
| `cloud-coder-codex` | `codex` | `chatgpt_plan`（Sign in with ChatGPT，示例模型 `gpt-6.1-sol`） | 长耗时实现、修 Bug、跑单测、出 diff（默认 `approval_policy: never`） |
| `cloud-worker-claude` | `claude_code` | `anthropic_api_key`（Anthropic API Key，示例模型 `claude-sonnet-4-5`） | 代码审查、调研、补测试、产出可视化 Artifact 报告 |

> 两个 Agent 的 `prepared_capacity` 都必须为 `0`（`session_owner` 按会话所有者计费模式要求）。
> 如果你的部署只开启了 `sandbox_permission_level: default`，请把 `codex-chatgpt-plan` 中的 `advanced` 改为 `default` 或删除该行。

---

## 60 秒部署

### 1. 点击邀请链接激活账号

打开你的内测邀请链接 `https://cloud.astrabox.ai/beta/activate?code=...` 完成激活并登录，配置实例地址与 CLI Token：

```bash
export ASTRABOX_ENDPOINT=https://<your-astrabox-host>
export ASTRABOX_TOKEN=<your-cli-token>
```

### 2. 连接你的两个账号（按需至少连接一个）

```bash
# Anthropic：无回显输入或通过 stdin 传入 Claude Max 免费 API Key
astrabox model-account add anthropic --label "Claude Max API"

# OpenAI：在本机浏览器打开授权页并回环到 127.0.0.1（Token 仅存服务端）
astrabox model-account login chatgpt --endpoint "$ASTRABOX_ENDPOINT"

# 查看绑定状态与账号 ID
astrabox model-account list
```

> 私有仓库克隆说明：可在 `astrabox.yaml` 里取消注释 `default_repo`，并通过 Credential Vault（`astrabox vault`）或服务端 `deploy_key_secret_name` 注入凭证，切勿把私钥/Token 写进 YAML。

### 3. 预览并用 `astrabox apply` 导入模板

```bash
astrabox diff  -f examples/beta-templates/03-cloud-coding-swarm/astrabox.yaml
astrabox apply -f examples/beta-templates/03-cloud-coding-swarm/astrabox.yaml
```

### 4. 直接在终端验证异步任务

```bash
astrabox get agents

astrabox agent task start <cloud-coder-codex-agent-id> \
  --message-id codex-audit-01 \
  --wait \
  --message "Audit this repository layout and summarize the top 3 maintainability risks as a concise markdown Artifact."

astrabox agent task start <cloud-worker-claude-agent-id> \
  --message-id claude-plan-01 \
  --wait \
  --message "Propose a minimal test plan for the auth flow and cite the exact files you read."
```

---

## 让本机 Claude Code 并行调遣云端 Agent

AstraBox 提供两种 MCP 接入面，按你的使用场景选择（两者可同时使用）：

### 方案 A：`astrabox mcp serve`（stdio 管理面 MCP，用于读写配置）

把以下配置加入本机 Claude Code 的 `~/.claude.json` 或项目根目录 `.mcp.json`（注意：不要把含真实 Token 的 `.mcp.json` 提交到 Git）：

```json
{
  "mcpServers": {
    "astrabox-platform": {
      "command": "astrabox",
      "args": ["mcp", "serve"],
      "env": {
        "ASTRABOX_ENDPOINT": "https://<your-astrabox-host>",
        "ASTRABOX_TOKEN": "<your-cli-token>"
      }
    }
  }
}
```

也可以一行命令添加（需确保环境变量在运行 Claude Code 时可用，或按提示替换）：

```bash
claude mcp add astrabox-platform \
  -e ASTRABOX_ENDPOINT="https://<your-astrabox-host>" \
  -e ASTRABOX_TOKEN="<your-cli-token>" \
  -- astrabox mcp serve
```

可用工具：`astrabox_status`、`astrabox_schema`、`astrabox_get`、`astrabox_export`、`astrabox_diff`、`astrabox_apply`。
（`v0.1.22` 起 `astrabox mcp serve` 专注于平台配置管理；派发与跟进 Agent 任务请使用下方方案 B 的 `/api/v1/mcp`，或在终端用 `astrabox agent task start`。）

### 方案 B：远程 `/api/v1/mcp`（Streamable HTTP，真正的「派完就合盖」非阻塞并行）

如果你想让本机 Claude Code **一口气派发 3–5 个云端任务并立即返回**（真正非阻塞并行），先签发一个个人 MCP Token：

```bash
astrabox mcp-token create --name local-claude-code --scope converse
```

然后把返回的 Token 配进 `.mcp.json`（将 `<your-mcp-token>` 替换为上一步输出，Token 仅显示一次）：

```json
{
  "mcpServers": {
    "astrabox-agents": {
      "type": "http",
      "url": "https://<your-astrabox-host>/api/v1/mcp",
      "headers": {
        "Authorization": "Bearer <your-mcp-token>"
      }
    }
  }
}
```

在 `/api/v1/mcp` 中，`list_agent_peers` 查找授权 Agent，`start_agent_task` / `send_agent_message` **接受任务后立刻返回**（返回 `task`、`context_id` 与 `session_id`，不阻塞长连接）；本机 Claude Code 之后可通过 `get_agent_task`（支持最长 30s 的 `wait_seconds`）查询进度、`answer_agent_task` 响应交互请求、`cancel_agent_task` 取消任务，或用 `list_agent_conversations` / `list_agent_tasks` 查阅历史会话。

> 示例提示词（直接贴给本机 Claude Code）：
> 「请并行派发 2 个云端任务：让 `cloud-coder-codex` 在独立分支排查并修复测试套件的 flaky test；让 `cloud-worker-claude` 调研本次升级的破坏性变更并生成一份交互式检查清单 Artifact。派完把两个 `session_id` 给我。」

---

## 常见问题

- **ChatGPT 订阅额度触顶**：返回 `MODEL_PLAN_USAGE_LIMIT`（OpenAI 不返回重置时间，`resets_at` 为 `null`）。可在 ChatGPT Settings → Usage 查看额度；如果部署管理员开启了团队池（`ASTRABOX_MODEL_ACCOUNT_POOL_ENABLED=true`），可用 `astrabox model-account share <account_id>` 共享多余账号。
- **凭证续期失效**：`astrabox model-account list` 显示 `sign_in_required` 时，重新执行 `astrabox model-account login chatgpt --account <account_id>` 即可。
- **模型列表核对**：用 `astrabox model-account models <account_id>` 查看当前账号实际可用的模型 ID，并替换 `astrabox.yaml` 中的 `gpt-6.1-sol` / `claude-sonnet-4-5`。
