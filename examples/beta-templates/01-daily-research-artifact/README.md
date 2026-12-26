# 01 · 每日深度调研 & 实时交互看板 Agent

把每月快过期的 **Claude Max 免费 API 额度**（或 **DeepSeek**）跑成一台每天准点干活的云端调研员：定时抓取/整理你关注的行业或竞品动态，增量更新**有版本历史、可一键分享的实时交互 Artifact 看板网页**。

---

## 你会得到什么

- **两个预置 RuntimeProfile**：
  - `claude-max-research`（默认）：`claude_code` + `anthropic_api_key`，直接走你自己的 Anthropic API Key（不经过平台网关，零额外加价，密钥仅存服务端 Secret Store）。
  - `deepseek-research`（可选）：`deepseek_harness` + `litellm`，走部署自带的 LiteLLM 网关路由（适合低成本高频巡检）。
- **一个 Agent**：`daily-research-artifact`，已开启 `artifacts_enabled: true`、`exposure_mode: both`，并在系统提示词里约束了来源引用、事实与推断分离、以及 AstraBox Artifact 沙盒规范（使用内置 React/Recharts/`db` 能力，避免生成无法联网的 `fetch()`）。
- **一个定时触发器**：`daily-research-morning`（`scene: schedule`，每天 `08:00 Asia/Shanghai` 自动创建新 Session 并通过 `list_artifacts` / `update_artifact` 增量更新同一份 `Daily Research Radar` 看板）。

> 为什么 `prepared_capacity: 0`？
> `anthropic_api_key` 属于按会话所有者计费的 `session_owner` 模型连接，预热沙盒在无人认领前没有可绑定的用户凭证，因此 AstraBox 要求显式设为 `0`。

---

## 60 秒部署

### 1. 点击邀请链接激活账号

打开你的内测邀请链接 `https://cloud.astrabox.ai/beta/activate?code=...` 完成激活并登录，配置实例地址与 CLI Token：

```bash
export ASTRABOX_ENDPOINT=https://<your-astrabox-host>
export ASTRABOX_TOKEN=<your-cli-token>
```

### 2. 连接你的 Claude Max 免费 API Key（或 Anthropic API Key）

```bash
# 交互式无回显输入，或从密码管理器通过 stdin 管道传入
astrabox model-account add anthropic --label "Claude Max API"
```

### 3. 预览并用 `astrabox apply` 导入模板

```bash
astrabox diff  -f examples/beta-templates/01-daily-research-artifact/astrabox.yaml
astrabox apply -f examples/beta-templates/01-daily-research-artifact/astrabox.yaml
```

### 4. 立刻跑一次看到第一个交互看板

不等明天早上 8 点，直接手动跑一轮：

```bash
# 方式 A：查出 agent_id 后通过 A2A 任务命令发起并等待完成
astrabox get agents
astrabox agent task start <agent_id> \
  --message-id research-01 \
  --wait \
  --message "Create the initial Daily Research Radar react artifact tracking AI coding agents over the last 7 days with source links and dates."

# 方式 B：直接触发已创建的定时任务
astrabox get deployments -o json
astrabox deployment trigger <deployment_id> --agent <agent_id>
```

完成后，在 Web 控制台打开 **Artifacts**（或 `/artifacts/<id>`），就能看到带版本历史的可交互看板。

---

## 切换为 DeepSeek（2 行修改）

如果你的部署已在 LiteLLM 网关配置了 `DEEPSEEK_API_KEY`，编辑 [astrabox.yaml](./astrabox.yaml) 中 `daily-research-artifact` 的这几行：

```yaml
    model: deepseek-v4-pro # 或 deepseek-flash
    runtime_profile_name: deepseek-research
    engine_options:
      select_model:
        reasoningEffort: high
```

> 说明：`deepseek_harness` 会校验模型声明的 `reasoningEffort`（`deepseek-v4-pro` 与 `deepseek-flash` 默认支持 `low`、`high`、`max`）。

---

## 自定义监控主题与分享看板

- **改监控对象与时间**：编辑 `deployments[0].prompt_prefix` 和 `schedule.cron` / `schedule.timezone`（标准 5 字段 cron + IANA 时区），然后重新 `astrabox apply`。
- **分享给团队或外部读者**：打开 Artifact 页面点击 **Share artifact**：
  - **View + Anyone with the link**：生成免登录只读链接（本模板提示词已要求将最新快照内嵌到视图中，保证匿名访客也能完整渲染）。
  - **Follow the latest version**：链接自动跟随后续每天的新版本；或选 **Pin version** 固定到某期周报/日报。
  - 如需给看板加 `sample`（页面内调模型）或 `agent`（页面内按钮重新跑 Agent）能力，分享受众必须选 **Signed-in viewers only**。
- **清理**：`astrabox destroy -f examples/beta-templates/01-daily-research-artifact/astrabox.yaml --yes`（删除 Agent 与 Deployment，保留 RuntimeProfile 与已发布 Artifact）。
