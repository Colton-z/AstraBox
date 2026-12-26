# 02 · 静默群聊同事 Agent（`agent_decided` + `reply_to_channel`）

把 Agent 拉进 Telegram、Slack、Discord 或飞书群：**平时完全潜水不刷屏**，只有当群里真出现需要查证的问题、报错日志、数据对比或链接时，它才默默跑工具核实——短结论直接回 2 行，复杂内容直接丢出 **Artifact 页面链接**。

---

## 它和普通群聊机器人有什么区别？

AstraBox 的 `attention_policy: agent_decided` 不依赖单独的 judge/title 模型（与 `participated` / `proactive` 不同）：

- **普通群消息（未 @ 机器人）**：会安静地启动一轮 Agent 思考，普通文本输出**仅留在控制台 Session 内部，不会发到群里**。
- **发言唯一出口**：只有 Agent 主动调用 `reply_to_channel` 工具时，群里才会看到消息；没调用就保持彻底静默。
- **被 @提及 / 私聊 / 引用回复**：与 `mentions` 模式一致，正常流式回复。
- **执行身份（`execution_mode: owner`）**：默认以 Agent 创建者的账号执行，使用你的模型额度并把生成的 Artifact 归到你的名下（如果你希望每个群成员花各自绑定的账号，可在控制台配置 `linked` 并绑定账号映射）。

---

## 60 秒接入（以 Telegram 为例）

### 1. 绑定模型账号

```bash
export ASTRABOX_ENDPOINT=https://<your-astrabox-host>
export ASTRABOX_TOKEN=<your-cli-token>

astrabox model-account add anthropic --label "Claude Max API"
```

### 2. 准备 Bot 凭证（本地保存，勿提交 Git）

先在 `@BotFather` 创建 Bot 并关闭 Privacy Mode（否则机器人看不到未 @ 它的群消息），然后在当前目录创建 `telegram-credentials.json`：

```json
{
  "token": "123456:ABC-your-bot-token"
}
```

### 3. 校验并导入

```bash
# diff 会校验 YAML 与结构，不读取本地凭证文件
astrabox diff  -f examples/beta-templates/02-silent-group-teammate/astrabox.yaml

# apply 会读取 ./telegram-credentials.json 并上传为服务端只写凭证
astrabox apply -f examples/beta-templates/02-silent-group-teammate/astrabox.yaml
```

> 也可以删掉 `astrabox.yaml` 里的 `deployments:` 段，先导入 Agent，再在 Web 控制台 **Console → Triggers → New trigger** 里粘贴 Bot Token 并选择 **Response policy = `agent_decided`**。

---

## 切换到 Slack / Discord / 飞书

将 [astrabox.yaml](./astrabox.yaml) 中 `deployments[0]` 替换为对应片段（字段与仓库 `astrabox/providers/channel_gateway_manifest.json` 严格一致）：

### Slack（Socket Mode，`ws`）

```yaml
  - name: slack-silent-group
    agent: silent-group-teammate
    scene: channel:slack
    enabled: true
    execution_mode: owner
    attention_policy: agent_decided
    response_instruction: |
      Stay silent unless a message needs fact-checking, log diagnosis, or an Artifact.
    credentials_file: ./slack-credentials.json
```

`slack-credentials.json`：

```json
{
  "token": "xapp-...",
  "botToken": "xoxb-..."
}
```

### Discord

```yaml
  - name: discord-silent-group
    agent: silent-group-teammate
    scene: channel:discord
    enabled: true
    execution_mode: owner
    attention_policy: agent_decided
    response_instruction: |
      Stay silent unless a message needs fact-checking, log diagnosis, or an Artifact.
    credentials_file: ./discord-credentials.json
```

`discord-credentials.json`：

```json
{
  "token": "your-discord-bot-token"
}
```

### 飞书（Feishu，`ws` 长连接）

```yaml
  - name: feishu-silent-group
    agent: silent-group-teammate
    scene: channel:feishu
    enabled: true
    execution_mode: owner
    attention_policy: agent_decided
    channel_config:
      appId: "cli_xxxxxxxxxxxx"
    response_instruction: |
      Stay silent unless a message needs fact-checking, log diagnosis, or an Artifact.
    credentials_file: ./feishu-credentials.json
```

`feishu-credentials.json`：

```json
{
  "appSecret": "your-feishu-app-secret"
}
```

> 国际版 Lark 把 `scene` 改为 `channel:lark` 即可。

---

## 实用提醒

- **关于 `allowed_participants`**：留空表示接受平台投递的所有发送者；若只允许特定成员触发，取消注释并填入对应适配器格式（例如 Telegram 使用 `telegram:123456789`）。
- **关于 Artifact 链接可见性**：Artifact 默认是创建者的私有资源。群成员如果没有 AstraBox 账号或无权访问，请在控制台打开对应 Artifact 的 **Share artifact** 设置为合适的访问范围后再转发。
- **排障**：`astrabox deployment deliveries <deployment_id> --agent <agent_id>` 可查看近期入站消息投递状态与错误摘要。
