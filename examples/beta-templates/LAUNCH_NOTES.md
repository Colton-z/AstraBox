# Private Beta 冷启动发布草稿 & 45 秒录屏分镜脚本

> 使用前请替换文末/正文里的占位符：`[Invite / Beta URL]`、`[GitHub Repo URL]`、`[领取方式/兑换码]`。  
> 语气基调：**克制、纯生产力、工程师对工程师、零营销腔**。

---

## 1. Linux.do 发布草稿（中文）

**标题建议**：  
`开源 AstraBox 内测招募：放 20 个创始邀请码，把月底清零的 Claude/OpenAI 免费额度跑成 7×24 云端 Agent`

**正文**：

大家好，过去一段时间一直在打磨一个开源的云端 Agent 运行环境 **AstraBox**（仓库：`[GitHub Repo URL]`）。最近搭好了托管的 Private Beta，想先找 **20 位高频用 Claude Code / Codex / DeepSeek 的朋友**一起实测踩坑。

做这件事的出发点很直接：不少人手里每个月都有会过期的额度——Claude Max 赠送的 API 额度、OpenAI Sign in with ChatGPT 订阅额度、或者 DeepSeek API——但平时大多只在本地终端里一问一答，合上电脑任务就断，跑出来的分析报告也沉在聊天记录里。

AstraBox 解决的是这三件具体的事：

1. **自带额度进云端，不加价、不截留**：支持直接绑定你自己的 Anthropic API Key（`anthropic_api_key`）或通过 OpenAI 官方 Sign in with ChatGPT 连接 Codex（`chatgpt_plan`），Token 和 Key 都加密存在服务端 Secret Store，沙盒内只有占位符，由出口边界代为注入。也支持走 LiteLLM 网关接 DeepSeek。
2. **产出直接变成有版本、可分享的交互网页（Artifact）**：内建 `create_artifact` / `update_artifact` 工具，定时任务每天醒来增量更新同一份 React/HTML 看板，带完整版本历史、可选免登录只读链接，也支持页面内实时状态（`db` / `room`）和再次触发 Agent。
3. **静默群聊 + 合盖异步干活**：接入 Telegram / Slack / Discord / 飞书时可以开 `agent_decided`——群里闲聊完全不刷屏，遇到需要查证的问题、报错或数据才自己调工具，通过 `reply_to_channel` 回两行结论或甩出 Artifact 链接。也支持本机 Claude Code 通过 `astrabox mcp serve` 或 `/api/v1/mcp` 把任务并行派给云端。

**这批内测提供什么**：
- 托管版 Pro 原价 **$19/月**；
- 首批放 **20 个创始邀请码，免 3 个月算力费**（沙盒托管费用全免，模型费用依然花你自己的额度，零 Token 溢价）；
- 仓库里附了 3 套校验过的现成模板（`examples/beta-templates/`）：每日调研交互看板、静默群聊同事、Codex + Claude Code 并行代码助手，拿到码后 60 秒三条命令就能跑起来。

**想听的反馈**：
- 模板导入和账号绑定哪一步卡住了；
- 定时调研 / 群聊静默 / MCP 并行派发在实际工作流里有哪些边界问题；
- 哪些沙盒预装工具或频道适配器最影响日常使用。

**领取方式**：`[领取方式/兑换码]`  
**入口链接**：`[Invite / Beta URL]`

---

## 2. Reddit `r/ClaudeAI` 发布草稿（English）

**Title option**:  
`Sharing 20 Private Beta invites for AstraBox (open-source cloud runtime): turn expiring monthly Claude/OpenAI credits into scheduled cloud agents & live interactive artifacts`

**Body**:

Hey everyone — disclosure upfront: I'm the maintainer of **AstraBox** (open-source: `[GitHub Repo URL]`), and we're opening a small Private Beta for the hosted version with **20 founder invite codes**.

A pattern I kept running into: monthly API credits from Claude Max, ChatGPT plan usage via Sign in with ChatGPT, or DeepSeek balances sit half-used because local terminal sessions stop the second you close your laptop, and research output gets buried in scrollback.

AstraBox is built to make those existing credits do useful background work without locking you into another markup layer:

- **Bring your own quota (no token markup):** Connect your own Anthropic API key (`anthropic_api_key`) for Claude Code, link OpenAI via official Sign in with ChatGPT (`chatgpt_plan`) for Codex, or route DeepSeek via LiteLLM. Credentials stay in the server secret store and are injected at the egress boundary—never baked into YAML or sandboxes.
- **Versioned, shareable live Artifacts:** Agents publish `react`/`html` pages stored in the DB (surviving sandbox teardown), with immutable version history, View/Interact share links, and optional live `db`/room capabilities. Scheduled runs can update the exact same dashboard every morning.
- **Quiet group-chat teammate & laptop-closed coding:** For Telegram/Slack/Discord/Feishu, `attention_policy: agent_decided` lets unmentioned messages run silently—the agent only speaks when it calls `reply_to_channel`, so you get zero chatter and concise verified replies or Artifact links. You can also dispatch parallel cloud tasks from local Claude Code via `astrabox mcp serve` or `/api/v1/mcp`.

To avoid dumping people into an empty console, I put 3 validated starter templates in `examples/beta-templates/`:
1. **Daily Research Dashboard** — scheduled crawl/synthesis updating one live versioned React Artifact.
2. **Silent Group Teammate** — `agent_decided` + `reply_to_channel`, no separate judge model needed.
3. **Cloud Coding Swarm** — Codex (`chatgpt_plan`) + Claude Code (`anthropic_api_key`) with `.mcp.json` snippets for local orchestration.

**Beta offer:** Pro is normally **$19/mo**. The first **20 founder codes waive the compute/hosting fee for 3 months** (you still bring and control your own model credits).

Not looking to spam—mostly want sharp technical feedback on setup friction, `agent_decided` precision, and async MCP ergonomics. If you want to try it: `[Invite / Beta URL]` / `[How to claim one of the 20 codes]`.

---

## 3. X (Twitter) 发布草稿

### 版本 A：单条精简版（直接可发）

> Built AstraBox (open-source) to stop wasting expiring monthly Claude Max API credits & ChatGPT plan usage.
>
> Connect your own key/plan -> apply 1 YAML -> run 7×24 cloud agents that:
> - update versioned, shareable live Artifacts on a schedule
> - lurk quietly in TG/Slack/Discord/Feishu (`agent_decided`) & only speak via `reply_to_channel`
> - code async after you close your laptop (Codex + Claude Code + MCP)
>
> Opening 20 founder invites for Private Beta (Pro is $19/mo; compute waived for 3 months, zero token markup).
>
> 3 validated templates ready in `examples/beta-templates/`.
> `[Invite / Beta URL]`

### 版本 B：3 条极简 Thread（配 45 秒录屏）

- **1/3** Most of us let monthly Claude Max API credits or Sign in with ChatGPT quota expire because local agents die when the laptop closes. AstraBox (open-source) runs them as 7×24 cloud agents with versioned live Artifacts — BYO key/plan, zero token markup. `[attach 45s demo video]`
- **2/3** Ships with 3 validated 60-second templates (`examples/beta-templates/`):
  1. Scheduled research -> updates one shareable interactive React dashboard every morning
  2. Quiet group teammate (`agent_decided`) -> zero chatter, replies only via `reply_to_channel` + Artifact link
  3. Cloud coding swarm -> Codex (`chatgpt_plan`) + Claude Code (`anthropic_api_key`) driven from local Claude Code over MCP
- **3/3** Opening 20 founder invites for Private Beta (Pro is $19/mo — compute fee waived for 3 months). Looking for honest feedback on rough edges. Link & repo: `[Invite / Beta URL]` | `[GitHub Repo URL]`

---

## 4. 45 秒效率录屏分镜脚本

**录制规格**：1080p/60fps，深色终端（字号 16px+）与浏览器左右或平滑切屏；无背景口水话、无夸张转场，节奏利落。

| 时间 | 画面操作 | 屏幕角标文字（中 / 英） | 旁白 / 字幕要点 |
| :--- | :--- | :--- | :--- |
| **00–05s** | 分屏：左侧是一份月底即将过期的额度页/简单提示词，右侧是空白终端；光标敲下 `astrabox model-account add anthropic`（Key 输入打码）。 | `BYO Claude / OpenAI / DeepSeek`<br>`Zero token markup` | “别让月底清零的免费额度闲置，60 秒把它接进云端。” |
| **05–13s** | 终端执行 `astrabox apply -f examples/beta-templates/01-daily-research-artifact/astrabox.yaml`，输出 `create` 列表；随后敲 `astrabox run daily-research-artifact ...` 并瞬间合屏/切走表示后台持续运行。 | `1 YAML -> Cloud Agent + Cron` | “一条命令导入定时调研模板，合上电脑任务继续在云端跑。” |
| **13–24s** | 浏览器打开 **Artifacts** 里的 `Daily Research Radar` 交互看板：点击筛选标签、切换 **Version history**（v1 → v2），点 **Share artifact** 复制只读链接并在无痕窗口秒开。 | `Versioned Live Artifact`<br>`One-click share` | “结果不是聊天记录，而是带版本历史、能筛选交互、可分享的实时网页。” |
| **24–34s** | 切到 Telegram/Slack 群聊：连发两句闲聊（“中午吃啥”“+1”），Bot 完全静默；接着丢一条真实报错/数据对比问题，几秒后 Bot 仅发回 2 行结论 + Artifact 链接。 | `agent_decided + reply_to_channel`<br>`Quiet until useful` | “放进群聊开启 agent_decided：平时零刷屏，真需要查证才开口并甩出报告链接。” |
| **34–42s** | 回到本机 Claude Code 终端，通过 MCP 同时派发 2 个云端任务（`cloud-coder-codex` + `cloud-worker-claude`），右侧控制台同时出现两条运行中的 Session 与 diff 预览。 | `Local Claude Code -> Cloud Swarm (MCP)` | “本机还能通过 MCP 并行派发 Codex 和 Claude Code 到云端异步跑。” |
| **42–45s** | 极简尾卡：`AstraBox Private Beta` / `Pro $19/mo · 20 Founder Codes (3 Months Compute Waived)` / `[Invite URL]`。 | `20 Founder Invites` | “20 个创始邀请码，免 3 个月算力费，链接在下方。” |
