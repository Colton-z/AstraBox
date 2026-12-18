---
title: CLI 命令详解
---

# CLI 命令详解

**AstraBox CLI** 是与 **AstraBox** 部署交互的核心工具，提供了一套完整的命令，用于简化和自动化部署启动、资源配置与 **Agent** 使用流程。无论是运行本地 AstraBox、管理远程部署，还是向 Agent 发送任务，**AstraBox CLI** 都提供同一套命令。

下面按命令列出功能、参数选项、示例和使用说明。

## 命令总览

**AstraBox CLI** 遵循标准的 `astrabox <command> [arguments] [options]` 格式。

| 命令 | 功能描述 | 核心应用场景 |
| :--- | :--- | :--- |
| `init` | **初始化配置**：创建 `astrabox.yaml`，或把现有部署导出成配置文件。 | 开始使用配置文件、把现有资源纳入文件管理。 |
| `schema` | **查看资源字段**：读取部署支持的 Agent 或 RuntimeProfile 字段。 | 编写有效配置、查看候选值。 |
| `get` | **查看资源**：列出一类资源或其中一项。 | 查看 Agent、RuntimeProfile、Assistant、Session 和远程 MCP Server 配置。 |
| `diff` | **预览变更**：显示 `apply` 将执行的变更，不写入数据。 | 应用配置前进行检查。 |
| `apply` | **应用配置**：创建或更新文件声明的 RuntimeProfile 和 Agent。 | 通过文件管理部署、接入 CI/CD。 |
| `run` | **运行 Agent**：发送任务并流式输出回复。 | 从终端或脚本使用 Agent。 |
| `status` | **查看状态**：检查部署的健康状态和就绪状态。 | 监控本地或远程部署。 |
| `destroy` | **清理资源**：删除文件声明的 Agent。 | 在明确确认后移除 Agent。 |
| `model-account` | **保存模型账号**：登录 ChatGPT 账号并关联到你的用户，添加 Anthropic API key，列出你的账号，或把 ChatGPT 账号共享给团队。 | 让你发起的对话使用你的 ChatGPT 套餐或 Anthropic API key。 |
| `assistant` | **配置 Assistant**：读取和修改你的某个 Assistant 的模型与 Agent 程序配置，设置其运行时要求的凭据，暂停或恢复其工作区。 | 在脚本中切换 Assistant 的模型或推理强度，并保留其历史。 |
| `up` | **本地启动**：启动官方维护的 Compose 部署。 | 从源码目录运行 AstraBox。 |
| `down` | **本地停止**：停止官方维护的 Compose 部署。 | 停止服务或删除数据卷。 |
| `logs` | **查看本地日志**：读取或持续输出 Compose 服务日志。 | 排查本地部署问题。 |
| `mcp serve` | **提供 MCP 工具**：通过 stdio 提供部署管理命令。 | 让 MCP 客户端管理 AstraBox。 |
| `serve` | **运行 API Server**：通过 Uvicorn 启动 FastAPI 应用。 | 本地开发和运维。 |
| `verify-opensandbox-snapshots` | **验证快照**：在 OpenSandbox 上验证暂停和恢复。 | 运维人员验证部署。 |

---

## `astrabox init`

`astrabox init` 命令用于创建 `astrabox.yaml` 配置文件，支持从骨架开始和导出现有部署两种模式，可以减少手工整理配置的工作。

### 使用模式

1. **骨架模式**：不连接部署，创建一份带注释的配置文件，适合从零开始配置。
2. **导出模式**：把部署中已有的 RuntimeProfile 和 Agent 整理成 `astrabox apply` 可以使用的配置文件。

### 命令格式

```bash
# 骨架模式：创建带注释的配置文件
astrabox init [options]

# 导出模式：导出现有部署
astrabox init --from-deployment [options]
```

### 核心参数

- `--file`、`-f`（可选）：
  - **说明**：配置文件的写入位置。
  - **默认值**：`astrabox.yaml`。
  - **限制**：目标文件已存在时，只有添加 `--force` 才会覆盖。

### 骨架模式选项

| 选项 | 说明 | 示例 |
| :--- | :--- | :--- |
| `--file`、`-f` | 把骨架写入其他路径。 | `--file config/astrabox.yaml` |
| `--force` | 覆盖已经存在的目标文件。 | `--force` |

### 导出模式选项

| 选项 | 说明 | 示例 |
| :--- | :--- | :--- |
| `--from-deployment` | 导出正在运行的部署，不创建骨架。 | `--from-deployment` |
| `--endpoint` | 指定部署地址。 | `--endpoint https://astrabox.example.com` |
| `--token` | 向部署发送 Bearer Token。 | `--token <access-token>` |

### 通用选项

| 选项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | `table` |
| `--force` | 覆盖目标文件。 | 不启用 |

### 使用示例

#### 骨架模式

```bash
# 示例 1：在当前目录创建 astrabox.yaml
astrabox init

# 示例 2：在指定路径创建配置文件
astrabox init --file config/astrabox.yaml

# 示例 3：覆盖已经存在的文件
astrabox init --force

# 示例 4：使用路径参数简写
astrabox init -f deploy/astrabox.yaml
```

#### 导出模式

```bash
# 示例 5：导出默认的本地部署
astrabox init --from-deployment

# 示例 6：导出远程部署
astrabox init --from-deployment \
  --endpoint https://astrabox.example.com

# 示例 7：导出到指定路径
astrabox init --from-deployment \
  --file deploy/astrabox.yaml

# 示例 8：使用 Bearer Token 导出
astrabox init --from-deployment \
  --endpoint https://astrabox.example.com \
  --token <access-token>

# 示例 9：以 JSON 格式返回执行结果
astrabox init --from-deployment --output json
```

**最佳实践**

- **从骨架开始**：配置新部署时，先创建带注释的文件，再通过 `astrabox schema` 查看支持的字段。
- **使用导出模式**：部署中已经有可用的 RuntimeProfile 和 Agent 时，直接导出，避免手工重新录入。
- **覆盖前先检查**：已有配置文件时，先使用其他 `--file` 路径或版本控制，再决定是否添加 `--force`。

### 运行效果

#### 骨架模式输出

执行骨架模式后，会看到类似的输出：

```text
{
  "agents": 1,
  "runtime_profiles": 1,
  "file": "astrabox.yaml",
  "from_deployment": false
}
wrote astrabox.yaml
```

生成的文件包含 `version: 1`、一个示例 RuntimeProfile 和一个示例 Agent。通过 `astrabox schema runtime_profile` 和 `astrabox schema agent`，可以查看当前部署接受的字段和值。

#### 导出模式输出

执行导出模式后，会看到类似的输出：

```text
{
  "agents": 2,
  "runtime_profiles": 1,
  "file": "astrabox.yaml",
  "from_deployment": true
}
wrote astrabox.yaml
```

### 导出模式详解

导出模式可以把 Web 控制台中已经配置好的部署整理成 `astrabox.yaml`，不需要手工重新创建。

#### 工作原理

1. **读取字段定义**：从部署读取 Agent 和 RuntimeProfile 的配置字段。
2. **读取资源**：读取部署中的 RuntimeProfile 和 Agent。
3. **保留可写字段**：只保留相应字段定义中允许写入的内容。
4. **写入文件**：生成 `astrabox diff` 和 `astrabox apply` 可以使用的 `version: 1` 文档。

#### 导出文件的内容

生成的配置文件会：

- **先声明 RuntimeProfile**：新部署可以先创建 RuntimeProfile，再创建引用它的 Agent。
- **排除服务端字段**：ID、版本、所有者和时间戳不会写入配置文件。
- **保留已有凭证**：已经保存的密钥会以掩码形式导出，未修改掩码时，应用配置会保留原值。

#### 导出模式要求

```bash
# 已安装 AstraBox CLI
astrabox --help

# 部署可以正常访问
astrabox status
```

#### 常见问题

**问：没有正在运行的部署，也可以创建配置文件吗？**

答：可以。`astrabox init` 会直接写入带注释的骨架，不连接任何部署。

**问：为什么命令拒绝写入文件？**

答：目标文件已经存在。请选择其他路径，或检查现有文件后添加 `--force`。

**问：导出的文件可以应用到其他部署吗？**

答：可以，但目标部署需要接受相同的资源字段和候选值。请先通过 `astrabox schema` 和 `astrabox diff` 检查。

---



## `astrabox schema`

`astrabox schema` 用于读取部署在写入 Agent 或 RuntimeProfile 时接受的资源字段。结果包含字段名、类型、是否必填，以及存在固定选项时的候选值。

### 使用方法

```bash
# 查看 Agent 字段
astrabox schema agent

# 查看 RuntimeProfile 字段
astrabox schema runtime_profile
```

### 两类资源字段

#### 🎯 Agent 字段

Agent 字段描述一个 Agent 使用什么以及如何工作，包括名称、模型、RuntimeProfile、系统提示词、MCP Server、Skill、Plugin、代码仓库和部署支持的其他设置。

```bash
astrabox schema agent
```

#### ⚡ RuntimeProfile 字段

RuntimeProfile 字段描述可供 Agent 使用的 Agent 程序、模型服务连接、凭证和默认设置。

```bash
astrabox schema runtime_profile
```

### 主要参数

#### 资源类型

| 参数 | 说明 | 可选值 |
| :--- | :--- | :--- |
| `kind` | 需要查看字段的资源类型。 | `agent`、`runtime_profile` |

#### 候选值

字段只有固定选项时，表格输出会在 `ENUM` 列显示候选值。JSON 输出会返回完整的字段说明，包括嵌套列表项的格式。

```bash
# 便于阅读的字段表格
astrabox schema runtime_profile

# 完整、可供程序读取的字段定义
astrabox schema runtime_profile --output json
```

候选值由部署提供。例如，`engine_kind` 用于选择已经安装的 Agent 程序，`endpoint_provider` 用于选择模型服务连接类型。

### 控制选项

| 选项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `--endpoint` | 部署地址。 | `ASTRABOX_ENDPOINT`，之后是官方维护的本地地址 |
| `--token` | Bearer Token。 | `ASTRABOX_TOKEN`，之后是 OAuth 客户端凭证 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | `table` |

### 使用示例

#### 示例 1：查看 Agent 字段

```bash
astrabox schema agent
```

表格会显示字段名、类型、是否必填和候选值。这些字段可以写在 `astrabox.yaml` 的 `agents:` 列表中。

#### 示例 2：查看 RuntimeProfile 字段

```bash
astrabox schema runtime_profile
```

这些字段可以写在 `astrabox.yaml` 的 `runtime_profiles:` 列表中。

#### 示例 3：读取嵌套字段格式

```bash
astrabox schema agent --output json
```

JSON 输出包含字段说明和表格中无法完整展示的列表项格式。

#### 示例 4：查看远程部署

```bash
astrabox schema agent \
  --endpoint https://astrabox.example.com
```

#### 示例 5：使用 Bearer Token

```bash
astrabox schema runtime_profile \
  --endpoint https://astrabox.example.com \
  --token <access-token>
```

#### 示例 6：使用环境变量

```bash
export ASTRABOX_ENDPOINT=https://astrabox.example.com
export ASTRABOX_TOKEN=<access-token>
astrabox schema agent
```

#### 示例 7：在 CI/CD 中使用

```bash
astrabox schema agent --output json > agent-schema.json
astrabox schema runtime_profile --output json > runtime-profile-schema.json
```

### 配置验证

`astrabox schema` 不验证本地文件。`astrabox diff -f astrabox.yaml` 会解析文档、检查顶层结构、读取这些字段定义，并在不发送写入请求的情况下验证每一个资源字段。

### 最佳实践

1. **编写配置前先查看字段**：读取计划管理的目标部署。
2. **自动化时使用 JSON**：JSON 会保留完整的字段说明。
3. **不要在脚本中写死候选值**：从目标部署读取固定选项，不要假设每个部署都安装了相同的 Agent 程序或模型连接。
4. **先预览再应用**：修改 `astrabox.yaml` 后运行 `astrabox diff`。
5. **不要把密钥提交到代码仓库**：优先通过 Web 控制台或部署的 Secret 管理能力配置凭证；导出的密钥会显示为掩码。

---

## `astrabox get`

`astrabox get` 用于查看部署中保存的资源。它既可以列出一类资源，也可以按名称或 ID 查看其中一项。

### 使用方法

```bash
astrabox get <kind> [name] [options]
```

### 参数说明

| 参数/选项 | 说明 | 是否必填 |
| :--- | :--- | :--- |
| `kind` | 要读取的资源类型。 | 是 |
| `name` | 查看一项资源，先按名称匹配，再按 ID 匹配。 | 否 |
| `--endpoint` | 部署地址。 | 否 |
| `--token` | Bearer Token。 | 否 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | 否 |

### 资源类型

#### 支持的类型

| 类型 | 返回内容 |
| :--- | :--- |
| `agents` | 可以创建对话并执行任务的 Agent。 |
| `runtime_profiles` | 可复用的 Agent 程序与模型服务设置。 |
| `assistants` | 部署提供的 Assistant。 |
| `sessions` | 对话及其当前状态。 |
| `mcp-servers` | 部署中保存的远程 MCP Server 配置。 |

#### 完整示例

```bash
# 列出所有 Agent
astrabox get agents

# 按名称查看一个 Agent
astrabox get agents researcher

# 按 ID 查看一个 Session
astrabox get sessions <session-id>

# 返回完整的 RuntimeProfile 文档
astrabox get runtime_profiles --output json
```

#### 使用场景

- **修改前查看资源**：先读取当前资源，再通过 Web 控制台或 `astrabox.yaml` 修改。
- **为自动化流程取得 ID**：JSON 输出包含完整的资源文档。
- **查看对话状态**：列出 Session，可以看到 ID 和当前状态。
- **了解模型设置**：为 Agent 选择 RuntimeProfile 前，先查看已有 RuntimeProfile。

### 运行结果

默认表格会显示所选资源中用于识别和日常查看的字段；`--output json` 会返回完整文档。

```text
NAME        MODEL         RUNTIME_PROFILE_NAME  ENABLED  AGENT_ID
researcher  <model-name>  default               true     <agent-id>
```

### 使用示例

```bash
# 示例 1：列出 Agent
astrabox get agents

# 示例 2：列出 RuntimeProfile
astrabox get runtime_profiles

# 示例 3：列出 Assistant
astrabox get assistants

# 示例 4：列出 Session
astrabox get sessions

# 示例 5：列出远程 MCP Server 配置
astrabox get mcp-servers

# 示例 6：按名称查看一项资源
astrabox get agents researcher

# 示例 7：按 ID 查看一项资源
astrabox get sessions <session-id>

# 示例 8：查看远程部署
astrabox get agents --endpoint https://astrabox.example.com

# 示例 9：以 JSON 格式输出
astrabox get agents --output json
```

### 注意事项

- 按名称或 ID 查找不到资源时，命令以退出码 1 结束。
- 多项资源匹配同一个名称时，JSON 输出会返回匹配列表，不会自行选择其中一个。
- 表格输出只保留常用字段；脚本需要嵌套设置或服务端字段时，应使用 JSON。
- `get` 只读取资源，不发送写入请求。

---

## `astrabox diff`

`astrabox diff` 用于预览应用 `astrabox.yaml` 后会发生的变化。它执行与 `astrabox apply` 相同的读取操作，但不发送写入请求。

### 使用方法

```bash
astrabox diff --file <path> [options]
```

### 参数说明

| 参数/选项 | 说明 | 是否必填 |
| :--- | :--- | :--- |
| `--file`、`-f` | `astrabox.yaml` 的路径。 | 是 |
| `--endpoint` | 部署地址。 | 否 |
| `--token` | Bearer Token。 | 否 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | 否 |

### 对比过程

1. **读取配置**：读取并解析 YAML 文档。
2. **检查结构**：要求使用 `version: 1`、已知的顶层字段和正确的资源列表格式。
3. **读取字段定义**：根据目标部署验证每一个 Agent 和 RuntimeProfile。
4. **匹配资源**：按名称匹配配置文件与部署中的资源。
5. **报告操作**：显示每项资源将被创建、更新还是保持不变。

Agent 名称存在歧义时，`diff` 会停止，不会自行选择。这个冲突处理方式与 `apply` 相同。

### 使用示例

```bash
# 示例 1：预览默认配置文件
astrabox diff --file astrabox.yaml

# 示例 2：使用简写
astrabox diff -f astrabox.yaml

# 示例 3：预览远程部署的变更
astrabox diff -f astrabox.yaml \
  --endpoint https://astrabox.example.com

# 示例 4：返回可供程序读取的结果
astrabox diff -f astrabox.yaml --output json
```

### 对比完成后

默认表格会为每项声明显示一行：

```text
KIND             NAME        ACTION     FIELDS
runtime_profile  default     unchanged
agent            researcher  update     model, system
```

- `create`：资源不存在，`apply` 将创建它。
- `update`：资源已经存在，列出的字段发生了变化。
- `unchanged`：资源已经与声明一致。

检查结果后，运行 `astrabox apply -f astrabox.yaml` 发送写入请求。

---

## `astrabox apply`

`astrabox apply` 用于创建或更新 `astrabox.yaml` 中声明的所有 RuntimeProfile 和 Agent。

### 使用方法

```bash
astrabox apply --file <path> [options]
```

### 参数说明

| 参数/选项 | 说明 | 是否必填 |
| :--- | :--- | :--- |
| `--file`、`-f` | `astrabox.yaml` 的路径。 | 是 |
| `--dry-run` | 只报告将发生的变更，不发送写入请求。 | 否 |
| `--endpoint` | 部署地址。 | 否 |
| `--token` | Bearer Token。 | 否 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | 否 |

### 执行流程

```
读取并验证 astrabox.yaml
        ↓
读取资源字段和当前资源
        ↓
先应用 RuntimeProfile，再应用 Agent
        ↓
创建或更新每项声明
        ↓
返回每项资源的处理结果
```

- **RuntimeProfile 会被完整替换**：需要声明所有必填字段。从 `astrabox init --from-deployment` 导出的配置开始修改，可以避免漏掉现有设置。
- **Agent 使用更新操作**：命令会发送文件中声明的字段，并携带已保存的版本；存在并发修改时会拒绝覆盖。
- **不会隐式删除**：文件中没有出现的资源会保留在部署中。需要删除已声明的 Agent 时使用 `astrabox destroy`。

### 使用示例

```bash
# 示例 1：应用默认配置文件
astrabox apply --file astrabox.yaml

# 示例 2：使用简写
astrabox apply -f astrabox.yaml

# 示例 3：通过 apply 预览
astrabox apply -f astrabox.yaml --dry-run

# 示例 4：应用到远程部署
astrabox apply -f astrabox.yaml \
  --endpoint https://astrabox.example.com

# 示例 5：在 CI/CD 中返回 JSON
astrabox apply -f astrabox.yaml --output json
```

### 为什么使用 apply

- ✅ **统一声明**：在一个文件中管理相关的 RuntimeProfile 和 Agent。
- ✅ **依赖顺序**：先创建或更新 RuntimeProfile，再处理引用它的 Agent。
- ✅ **冲突保护**：Agent 版本过期或名称有歧义时，命令会失败，不覆盖、不猜测。
- ✅ **结果可重复**：声明与部署已经一致时，再次执行会报告 `unchanged`。
- ✅ **支持自动化**：JSON 输出和稳定退出码可以用于脚本和 CI/CD。

---

## `astrabox run`

`astrabox run` 会通过 Agent 创建对话、发送一项任务，并持续输出回复，直到回复结束或 Agent 提出问题。也可以用它继续已有的 Session。

### 使用方法

```bash
astrabox run <agent> <task> [options]
```

### 参数说明

| 参数/选项 | 说明 | 是否必填 | 默认值 |
| :--- | :--- | :--- | :--- |
| `agent` | Agent 名称或 Agent ID。使用 `--session` 时仍需保留这个位置参数。 | 是 | — |
| `task` | 发送给 Agent 的任务。 | 是 | — |
| `--session` | 继续已有的 Session，不创建新对话。 | 否 | 创建新对话 |
| `--timeout` | 整次运行的超时时间，包括沙箱启动和回复。 | 否 | `900` 秒 |
| `--endpoint` | 部署地址。 | 否 | 官方维护的本地地址 |
| `--token` | Bearer Token。 | 否 | 环境变量或 OAuth 客户端凭证 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | 否 | `table` |

### 使用示例

#### 示例 1：直接发送任务

```bash
astrabox run researcher "总结本周的代码变更"
```

命令会按名称或 ID 查找 `researcher`，创建对话，发送任务，然后流式输出回复。对话的沙箱启动前，任务会先暂存。

#### 示例 2：发送较长的任务

```bash
astrabox run researcher \
  "比较 docs/ 中的两份方案，并列出每项结论使用的依据"
```

#### 示例 3：使用远程部署

```bash
astrabox run researcher "检查尚未合并的变更" \
  --endpoint https://astrabox.example.com
```

#### 示例 4：使用 Bearer Token

```bash
astrabox run researcher "整理发布说明" \
  --endpoint https://astrabox.example.com \
  --token <access-token>
```

#### 示例 5：继续已有的 Session

```bash
astrabox run researcher "继续上一次任务" \
  --session <session-id>
```

命令格式仍要求提供 `agent` 位置参数，但任务会发送到 `--session` 指定的现有对话。如果 Agent 仍在回答之前的消息，任务会排在后面，命令只输出对这项任务的回复。

#### 示例 6：返回一份 JSON 结果

```bash
astrabox run researcher "返回最新状态" --output json
```

JSON 模式会把完整回复放进结果对象，确保 stdout 是一份可以直接解析的 JSON 文档。

#### 示例 7：缩短超时时间

```bash
astrabox run researcher "执行冒烟检查" --timeout 120
```

### 运行效果

使用默认输出时，回复文本会边生成边显示。回复结束或 Agent 提出问题后，命令会报告 Session ID，以及 Agent 是否正在等待回答。

```text
正在检查代码仓库……
发布清单还有三项未完成。
session <session-id>
```

使用 `--output json` 时，结果包含累积的 `text`、已读取的回复 part 数量 `parts`、`errors`、`session_id` 和 `pending_interaction` 字段。

### 注意事项

1. **无需等待就绪**：新对话在沙箱就绪之前就已存在。部署会先暂存任务，直到沙箱启动，因此命令会立即发送任务。
2. **整次运行共用一个超时**：`--timeout` 同时限制沙箱启动和流式输出的回复。
3. **提问会结束本次运行**：回复因问题或审批暂停时，命令会将其报告为 `pending_interaction`。
4. **通过其他入口回答问题**：请在 Web 控制台或通过 [HTTP API](../api.md) 回答。
5. **两种输出方式不同**：默认输出会实时显示文本；JSON 输出会缓存文本，确保结果可以解析。
6. **Agent 错误会改变退出码**：回复包含错误，或部署无法把任务交给 Agent 时，命令以退出码 1 结束。

---

## `astrabox status`

`astrabox status` 用于检查部署的健康状态和就绪状态。它可以连接本地或远程部署，不要求当前目录是 AstraBox 源码目录。

### 使用方法

```bash
astrabox status [options]
```

### 参数说明

| 选项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `--endpoint` | 部署地址。 | `ASTRABOX_ENDPOINT`，之后是 `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT` |
| `--token` | Bearer Token。 | `ASTRABOX_TOKEN`，之后是 OAuth 客户端凭证 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | `table` |

### 输出示例

#### 🏠 本地部署

```bash
astrabox status
```

```json
{
  "detail": "ready",
  "endpoint": "http://127.0.0.1:8088",
  "healthy": true,
  "ready": true
}
```

#### ☁️ 远程部署

```bash
astrabox status --endpoint https://astrabox.example.com
```

```json
{
  "detail": "ready",
  "endpoint": "https://astrabox.example.com",
  "healthy": true,
  "ready": true
}
```

### 状态说明

| 字段 | 说明 |
| :--- | :--- |
| `endpoint` | 本次检查的部署地址。 |
| `healthy` | `/healthz` 是否成功响应。 |
| `ready` | `/readyz` 是否表示部署已经可以提供服务。 |
| `detail` | 健康检查失败时返回健康状态详情，否则返回就绪状态详情。 |

没有部署响应时，命令以退出码 4 结束；JSON 输出中会包含部署地址和检查详情。

### 使用示例

```bash
# 示例 1：查看默认的本地部署
astrabox status

# 示例 2：查看远程部署
astrabox status --endpoint https://astrabox.example.com

# 示例 3：通过环境变量指定部署
ASTRABOX_ENDPOINT=https://astrabox.example.com astrabox status

# 示例 4：返回可供程序读取的结果
astrabox status --output json
```

---

## `astrabox destroy`

`astrabox destroy` 用于删除 `astrabox.yaml` 中声明的所有 Agent。命令要求明确确认，并把文件中声明的 RuntimeProfile 报告为 `retained`。

### 使用方法

```bash
astrabox destroy --file <path> --yes [options]
```

### 参数说明

| 参数/选项 | 说明 | 是否必填 |
| :--- | :--- | :--- |
| `--file`、`-f` | `astrabox.yaml` 的路径。 | 是 |
| `--yes` | 确认命令将删除正在使用的 Agent。 | 是 |
| `--endpoint` | 部署地址。 | 否 |
| `--token` | Bearer Token。 | 否 |
| `--output`、`-o` | 输出格式：`table` 或 `json`。 | 否 |

### 安全确认

命令不会显示交互式确认提示。没有 `--yes` 时会拒绝执行：

```bash
astrabox destroy -f astrabox.yaml --yes
```

确认删除前，请先检查配置文件，并执行 `astrabox diff` 或 `astrabox get agents`。

### 会删除什么

#### Agent

命令会按名称匹配 `agents:` 中的每一项，并删除已经存在的 Agent。声明的 Agent 已经不存在时，结果为 `absent`。

#### RuntimeProfile

`runtime_profiles:` 中的每一项都会报告为 `retained`。不再使用的运行配置可以在控制台删除。

配置文件中没有声明的资源不会受到影响。

### 运行效果

```text
KIND             NAME        ACTION    FIELDS
agent            researcher  delete
runtime_profile  default     retained
```

### 使用示例

```bash
# 示例 1：删除文件中声明的 Agent
astrabox destroy --file astrabox.yaml --yes

# 示例 2：使用简写
astrabox destroy -f astrabox.yaml --yes

# 示例 3：删除远程部署中声明的 Agent
astrabox destroy -f astrabox.yaml --yes \
  --endpoint https://astrabox.example.com

# 示例 4：返回可供程序读取的结果
astrabox destroy -f astrabox.yaml --yes --output json
```

### 重要提示

1. **apply 不会自动删除**：从 `astrabox.yaml` 移除 Agent 不会删除部署中的 Agent。需要删除时，请使用包含该 Agent 声明的文件执行 `destroy`。
2. **匹配时不需要完整 Agent 内容**：命令根据 `name` 匹配，但配置文件仍需通过文档和资源字段检查。
3. **名称有歧义时会失败**：部署中有多个同名 Agent 时，命令返回冲突，不会自行选择。
4. **不支持删除 RuntimeProfile**：RuntimeProfile 会保留在部署中。
5. **保留可恢复的声明**：如果以后可能重新创建 Agent，请把经过检查的配置文件保存到版本控制中。

---

## `astrabox model-account`

`astrabox model-account` 在你的 AstraBox 用户下保存为你的模型请求付费的模型账号：通过 OpenAI 的 Sign in with ChatGPT 关联的 ChatGPT 账号，以及 Anthropic API key。部署保存每个账号的令牌或 key；`list` 从不显示它们。参阅[使用 ChatGPT 套餐](../models.md#use-a-chatgpt-plan)和[使用你自己的 Anthropic API key](../models.md#anthropic-api-key)。

### 用法

```bash
astrabox model-account login chatgpt [--account <account_id>] [--timeout <seconds>] [options]
astrabox model-account add anthropic [--label <label>] [--account <account_id>] [options]
astrabox model-account list [options]
astrabox model-account share <account_id> [options]
astrabox model-account unshare <account_id> [options]
```

### 参数说明

| 选项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `chatgpt` | 账号的厂商（仅 `login`）。 | 必填 |
| `anthropic` | 账号的厂商（仅 `add`）。 | 必填 |
| `--account` | `login`：重新登录这个已关联的账号，而不是关联另一个账号。`add`：替换这个账号的 key，而不是添加账号。 | 无 |
| `--label` | 添加的账号的名称（仅 `add`）。 | `Anthropic API key …` 加上 key 的最后四个字符 |
| `<account_id>` | 要共享给团队池或停止共享的 ChatGPT 账号（`share` 和 `unshare`）。 | 必填 |
| `--timeout` | 等待浏览器返回的秒数（仅 `login`）。 | `600` |
| `--endpoint` | 部署的基础 URL。 | `ASTRABOX_ENDPOINT`，然后是 `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT` |
| `--token` | Bearer Token。 | `ASTRABOX_TOKEN`，然后是 OAuth 客户端凭证 |
| `--output`, `-o` | 输出格式：`table` 或 `json`。 | `table` |

### `login` 的工作方式

OpenAI 会把浏览器送回 `http://127.0.0.1:<port>/auth/callback`，这个地址指向运行浏览器的那台计算机。请在那台计算机上针对你的部署地址运行 `login`：

1. 命令在 `127.0.0.1` 的一个空闲端口上监听。
2. 命令请部署为这个地址开始一次登录，并在浏览器中打开部署返回的 OpenAI 页面。它也会打印这个页面的地址，供浏览器没有自动打开时使用。
3. 你在 OpenAI 批准该账号及其套餐用量。浏览器回到监听器，并显示一个可以关闭的页面。
4. 命令把浏览器带回的结果交给部署，部署兑换授权码、验证登录并保存账号。命令打印已关联的账号。

一次已开始的登录只能完成一次，并且必须在十分钟内完成。你关联的第一个 ChatGPT 账号会成为你的默认 ChatGPT 账号。

### `add` 的工作方式

`add anthropic` 提示输入 key 且不回显；标准输入不是终端时，读取标准输入的第一行。因此 key 不会出现在命令行或 shell 历史中。部署用这个 key 读取 Anthropic 的模型列表来检查它，只有 Anthropic 接受时才保存；否则命令以 `MODEL_ACCOUNT_API_KEY_REJECTED` 失败。你的第一个 key 会成为你的默认 Anthropic API key。

### 与团队共享账号

`share` 让其他成员的对话在他们自己的账号达到套餐用量上限后使用该账号的 ChatGPT 套餐；`unshare` 从他们的下一次回复起收回该账号。部署的团队池必须开启（`ASTRABOX_MODEL_ACCOUNT_POOL_ENABLED`），否则 `share` 以 `MODEL_ACCOUNT_POOL_DISABLED` 失败。只有 ChatGPT 账号可以共享：共享 Anthropic API key 会以 `MODEL_ACCOUNT_NOT_SHAREABLE` 失败。`list` 显示 `shared`、团队池最近一次把该账号交给队友使用的时间（`pool_last_used_at`），以及已报告的用量上限让它暂停使用到何时（`usage_limited_until`）。参阅[与团队共享账号](../models.md#share-accounts-with-the-team)。

### 使用示例

```bash
# 示例 1：在远程部署上把一个 ChatGPT 账号关联到你的用户
astrabox model-account login chatgpt --endpoint https://astrabox.example.com

# 示例 2：重新登录状态为 sign_in_required 的账号
astrabox model-account login chatgpt --account mact_0123456789abcdef0123456789abcdef

# 示例 3：在提示中输入并添加一个 Anthropic API key
astrabox model-account add anthropic --label "Personal key"

# 示例 4：用密码管理器的输出替换某个账号的 key
op read "op://Private/Anthropic/credential" | astrabox model-account add anthropic --account mact_0123456789abcdef0123456789abcdef

# 示例 5：列出你的账号
astrabox model-account list

# 示例 6：以可供程序读取的格式列出
astrabox model-account list --output json

# 示例 7：把 ChatGPT 账号共享给团队池，然后停止共享
astrabox model-account share mact_0123456789abcdef0123456789abcdef
astrabox model-account unshare mact_0123456789abcdef0123456789abcdef
```

### 输出

`login` 打印已关联的账号，`list` 打印所有已关联的账号，列为 `LABEL`、`VENDOR`、`EMAIL`、`STATUS`、`IS_DEFAULT`、`SHARED`、`USAGE_LIMITED_UNTIL`、`POOL_LAST_USED_AT` 和 `ACCOUNT_ID`。`STATUS` 为 `active`；OpenAI 永久拒绝续期该账号的访问令牌后为 `sign_in_required`。登录被拒绝时，命令以退出码 5 结束，并带有部署的 `MODEL_ACCOUNT_AUTHORIZATION_DECLINED`。

---

## `astrabox assistant`

`astrabox assistant` 读取和修改你的某个 [Assistant](../assistants.md)：它的模型、Agent 程序配置、运行时要求你提供的凭据，以及它的工作区。每个命令发送的请求与 Assistant 管理页执行同一操作时发送的相同，因此控制台显示的就是命令所做的修改。只有 Assistant 的所有者可以使用这些命令。

`astrabox.yaml` 不声明 Assistant：Assistant 属于它的所有者，并持有只写的凭据。`diff`、`apply` 和 `destroy` 遇到 `assistants` 字段会失败，并指出本命令。

### 用法

```bash
astrabox assistant show <assistant> [options]
astrabox assistant set <assistant> [--model <model> | --inherit-model] [--engine-option <key>=<json>]... [options]
astrabox assistant secret list <assistant> [options]
astrabox assistant secret set <assistant> <key> [--from-file <path>] [options]
astrabox assistant hibernate <assistant> [options]
astrabox assistant wake <assistant> [options]
```

### 参数说明

| 选项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `<assistant>` | Assistant 的 ID 或显示名称。`astrabox get assistants` 列出你的 Assistant。你的多个 Assistant 共用同一显示名称时，命令以退出码 5 结束并列出它们的 ID。 | 必填 |
| `--model` | Assistant 使用的模型，取其 RuntimeProfile 的模型连接提供的模型名称（仅 `set`）。保存为 `model_config_override.model_name`。 | 不变 |
| `--inherit-model` | 移除 Assistant 自己的模型，改用 [Assistant 默认配置](../assistants.md#defaults)指定的模型（仅 `set`）。 | 不变 |
| `--engine-option` | `KEY=JSON`：用该 JSON 值替换 `engine_options` 中 Agent 程序的配置块 `KEY`，其他配置块保持不变；`null` 移除该配置块（仅 `set`）。可重复。键和字段都是该程序自己的，即管理页 **技能、插件与配置** 卡片中显示的那些。 | 不变 |
| `<key>` | 凭据的键，与 `secret list` 显示的一致（仅 `secret set`）。 | 必填 |
| `--from-file` | 从该文件读取凭据（仅 `secret set`）。 | 终端或标准输入 |
| `--endpoint` | 部署的基础 URL。 | `ASTRABOX_ENDPOINT`，然后是 `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT` |
| `--token` | Bearer Token。 | `ASTRABOX_TOKEN`，然后是 OAuth 客户端凭证 |
| `--output`, `-o` | 输出格式：`table` 或 `json`。 | `table` |

### 修改模型和推理强度

`set` 只发送你指定的字段。部署在保存前会按 Assistant 的 Agent 程序检查每个值。dsh-superagent Assistant 的推理强度写在其 `default_model` 配置块的原生字段 `reasoningEffort` 中（见 [dsh-superagent](../assistants.md#dsh-superagent)）：

```bash
astrabox assistant set <assistant> --model <model-name> \
  --engine-option 'default_model={"reasoningEffort": "xhigh"}'
astrabox assistant show <assistant>
```

保存修改后，`READY` 状态的工作区会在当前沙箱中刷新，文件和运行时的历史都保留；dsh-superagent 运行时会在沙箱内重启其 harness，以读取变更后的模型或配置。未运行的工作区在下次启动时读取变更。Hermes 的情况见[修改何时生效](../assistants.md#修改何时生效)。

### 设置凭据

`secret list` 显示 Assistant 运行时声明的凭据（例如 dsh-superagent 的 `github_token`）以及每项是否已设置。`secret set` 从不回显输入的提示符读取值；标准输入不是终端时从标准输入读取；或者从 `--from-file` 读取，去掉首尾空白后保存。值不会出现在命令行或任何输出中：部署把它保存在密钥存储中，只报告 `configured`、最近设置时间（`updated_at`）、部署是否提供共享值（`deployment_default`），以及运行时启动是否需要它（`required`）。再次设置会替换原值，`READY` 状态的工作区会用新值重新准备。

模型连接本身的凭据不是 Assistant 的设置。它属于 Assistant 的 RuntimeProfile，由管理员配置；如果模型连接使用你自己的模型账号，则通过 `astrabox model-account` 管理。

### 暂停和恢复工作区

`hibernate` 对应管理页的 **暂停工作区**：部署把 Agent 程序的原生状态保存到数据库，然后释放沙箱。如果两步无法都得到确认，命令以退出码 1 结束并输出部署的应答，请再次运行。`wake` 对应 **恢复工作区**：部署把保存的状态恢复到新沙箱。部署接受请求后 `wake` 即返回；用 `show` 查看 `workspace_state`，直到它变为 `READY`。应答中 `retryable: true` 表示先前的沙箱尚未确认销毁，请再次运行 `wake`。恢复的内容见[暂停与恢复工作区](../assistants.md#暂停与恢复工作区)。

| `workspace_state` | 含义 |
| :--- | :--- |
| `NOT_MATERIALIZED` | Assistant 还没有工作区。 |
| `MATERIALIZING` | 正在为工作区准备沙箱。 |
| `READY` | 工作区运行在 `current_sandbox_id` 中。 |
| `HIBERNATING` | 带有 `current_sandbox_id` 时，正在保存状态，之后释放该沙箱；没有时，工作区已暂停。 |
| `RECOVERY_REQUIRED` | 工作区需要处理：部署尚未确认 `current_sandbox_id` 已销毁，或工作区已被销毁。`wake` 会先销毁该沙箱，再构建新的沙箱。 |

启动失败时，`show` 会报告 `workspace_action`（只有所有者能完成的操作，例如设置凭据）或 `workspace_error`。

### 使用示例

```bash
# 示例 1：查看 Assistant 的配置和工作区状态
astrabox assistant show "Model evaluation"

# 示例 2：切换模型和推理强度
astrabox assistant set asst_0123 --model deepseek-v4-pro \
  --engine-option 'default_model={"reasoningEffort": "high"}'

# 示例 3：恢复使用 Assistant 默认配置的模型和 DSH 自身的默认推理强度
astrabox assistant set asst_0123 --inherit-model --engine-option default_model=null

# 示例 4：列出运行时要求的凭据
astrabox assistant secret list asst_0123

# 示例 5：从密码管理器设置 GitHub 代理账号令牌
op read "op://Private/GitHub bot/token" | astrabox assistant secret set asst_0123 github_token

# 示例 6：暂停工作区、恢复它并查看状态
astrabox assistant hibernate asst_0123
astrabox assistant wake asst_0123
astrabox assistant show asst_0123 --output json
```

### 输出

`show` 和 `set` 为 Assistant 的 ID、名称、Agent 程序、RuntimeProfile、`model_config_override`、每个 `engine_options` 配置块，以及（仅 `show`）工作区状态和沙箱各输出一行 `FIELD`/`VALUE`；嵌套值以 JSON 输出。`--output json` 输出完整记录。`secret list` 和 `secret set` 输出 `KEY`、`CONFIGURED`、`DEPLOYMENT_DEFAULT`、`REQUIRED`、`UPDATED_AT` 和 `LABEL`。`hibernate` 和 `wake` 输出部署的应答。

---

## 从本地 Agent 委托任务 {#agent-task}

让电脑上的 Agent 可以执行 `astrabox` 命令，配置 `ASTRABOX_ENDPOINT`，通过密钥管理器注入 `ASTRABOX_TOKEN`。
不要把令牌写进提示词、命令行参数或对话记录。发现 Agent 和查询任务需要 `astrabox:read`，
发送、答复或取消任务还需要 `astrabox:write`。目标 Agent 的访问权限和会话归属限制仍然生效。
平台内的 Agent 直接使用带签名的 [agents MCP 工具](../a2a.md#message-an-existing-conversation)。

让本地 Agent 执行 `astrabox agent list -o json`，选取目标的 `agent_id` 作为 `$AGENT_ID`。
用标准输入传递指令。把返回的 `task.id` 保存为 `$TASK_ID`，保留 `session_id` 和 `context_id` 供追溯。

```bash
printf '%s\n' '昨天有多少进件？' | astrabox agent task start "$AGENT_ID" --message-id daily-01 --message-file - -o json
astrabox agent task get "$AGENT_ID" "$TASK_ID" --history-length 0 -o json
astrabox agent task follow-up "$AGENT_ID" "$TASK_ID" --message-id daily-02 --message "按渠道拆开看。" -o json
```

`start` 创建会话并提交首条消息，受理后立即返回。先检查命令退出码，再读 `task.status.state`。
状态为 `TASK_STATE_COMPLETED` 时读取 `task.artifacts`，`TASK_STATE_SUBMITTED` 或 `TASK_STATE_WORKING`
时保留任务 ID，稍后再查。失败、取消、拒绝时告知用户。遇到 `TASK_STATE_INPUT_REQUIRED`
或 `TASK_STATE_AUTH_REQUIRED` 时暂停，等待用户答复。

新指令使用新的消息 ID。断线时用相同 ID 和原参数重试。`follow-up` 先读取指定任务，再沿用其上下文发送消息。
`get` 返回当前状态、结果及待处理的交互。长消息可以用 `--message-file PATH` 读取，或用 `--message-file -` 从标准输入读取。

遇到需要用户答复或授权的交互，先取得用户的明确答复。再使用 `get` 返回的交互 ID 和符合交互约定的 JSON 回答。

```bash
astrabox agent task answer <agent-id> <task-id> --interaction-id <id> --answer-file answer.json --message-id daily-03
```

需要提供上下文时，用 `--reference-task-id` 指定已有任务，`--data-file` 传 JSON 数据，
`--url` 传链接，`--attach` 携带本地文件。多个文件可以重复传参。
用 `--wait` 等待任务结束或请求交互，用 `--stream` 逐行打印 JSON 事件。
使用 `-o json` 时，流异常中断的最后一行会返回 `ok: false`，进程以非零状态退出。
已受理的任务会继续运行，可用任务 ID 查询或重新订阅。`--outcome` 可请求[任务结果扩展](../a2a.md#task-outcome-v1)。

```bash
astrabox agent task card <agent-id>
astrabox agent task list <agent-id> --status working --page-size 10 --binding http
astrabox agent task subscribe <agent-id> <task-id>
astrabox agent task cancel <agent-id> <task-id> --yes
astrabox agent task push create <agent-id> <task-id> --from-file callback.json
astrabox agent task push list <agent-id> <task-id>
astrabox agent task push get <agent-id> <task-id> <config-id>
astrabox agent task push delete <agent-id> <task-id> <config-id> --yes
```

默认使用 JSON-RPC。使用 TLS gRPC 时，指定 `--binding grpc` 和可信的
`--grpc-target HOST:PORT`，并提供带作用域的 API 令牌。私有证书可用 `--grpc-ca FILE`。
用 `--timeout` 设置读取超时秒数。[任务通知](../a2a.md#a2a-push)配置通过私有文件或标准输入 `-` 读取。
文件内容示例为 `{"id":"daily","url":"https://alerts.example.org/tasks"}`。
发送时可带上 `--push-config callback.json` 一起注册，平台会校验部署方允许的地址。

## 自动预热 Webhook {#agent-prewarm}

为每个发送端创建独立的 [Webhook](../authoring-agents.md#prewarm-webhooks)。将 `create` 一次性返回的 `secret` 保存到只有自己可读的文件，或通过 `--secret-file -` 从标准输入读取。`trigger` 会实际请求重新预热。每次新构建使用不同的投递标识。可选的 `--payload-file` 指定参与签名的原始正文。

```bash
astrabox agent prewarm webhook create <agent-id> --name build -o json
astrabox agent prewarm webhook list <agent-id>
astrabox agent prewarm webhook trigger <webhook-id> --secret-file ./webhook.secret --idempotency-key build-42
astrabox agent prewarm status <agent-id>
astrabox agent prewarm webhook rotate <agent-id> <webhook-id> --yes
astrabox agent prewarm webhook delete <agent-id> <webhook-id> --yes
```

`rotate` 只显示一次新密钥，请立即更新发送端。`delete` 会使回调地址失效。手动预热用 `astrabox agent prewarm refresh <agent-id>`。

## 群聊模板与消息附件

`astrabox deployment preview-prompt` 在本地渲染 `agent_decided` 模板。不传参数时预览默认模板，传入部署 ID 时读取已保存的配置。预览不会改配置或向群聊发送消息。

```bash
astrabox schema deployment -o json
astrabox deployment get "$DEPLOYMENT" --agent "$AGENT" -o json
astrabox deployment preview-prompt --mentioned --with-history
astrabox deployment preview-prompt "$DEPLOYMENT" --agent "$AGENT" --message "已解决，无需回复。"
astrabox deployment preview-prompt --channel-prompt-template-file prompt.txt --validate-only
astrabox deployment preview-prompt --from-file group.json --participant Sam --mentioned -o json
astrabox deployment update "$DEPLOYMENT" --agent "$AGENT" --from-file group.json
astrabox deployment update "$DEPLOYMENT" --agent "$AGENT" --reset-channel-prompt
astrabox deployment deliveries "$DEPLOYMENT" --agent "$AGENT" -o json
```

[一次性订正旧配置](../channels.md#群聊消息模板)时，预览和更新可以用同一份 JSON 文件。新建时在 `deployment create` 指定 Agent、渠道和 `--attention-policy agent_decided`。新建和更新都能用 `--channel-prompt-template` 直接传文本，或用 `--channel-prompt-template-file` 读 UTF-8 文件，路径写 `-` 代表标准输入。在 `astrabox.yaml` 声明 `channel_prompt_template` 后，`astrabox diff` 和 `astrabox apply` 也能识别变更。

预览时用 `--timestamp` 指定时间。用 `--history-file` 传入 JSON 数组，每条历史消息包含 `participant`、`timestamp` 和 `content`。只想校验时使用 `--validate-only`，不会打印模板和原文，模板无效时退出码为 2。投递记录中的 `recall_timestamp` 表示渠道上报的撤回时间。

```bash
astrabox session send "$SESSION" "对比这两份材料" --attach chart.png --attach report.pdf --client-message-id "$MESSAGE_ID"
astrabox run "$AGENT" "核对指标" --attach metrics.csv
```

重复使用 `--attach` 可按顺序传入多个附件，也可以只发附件。CLI 先上传每个文件（最多 10 个，每个 25 MiB），再发送消息，只有文件名会离开本机。Agent 在工作区的 `uploads/<输入 id>/` 下找到每个文件；引擎能直接阅读的文件（例如 Claude Code 的图片）也会放进消息里。见[附加文件](../sessions.md#attach-files)。重试同一条 `session send` 消息时沿用原来的客户端消息 ID 即可去重。`astrabox session attachment <session_id> <attachment_id>` 下载消息带的文件，ID 见消息的 `metadata.attachments`。

## 通用选项

### --help 查看帮助

所有命令都支持 `--help`：

```bash
# 查看某个命令的帮助
astrabox apply --help
astrabox run --help

# 查看所有命令
astrabox --help
```

### 连接选项

需要访问部署的命令使用相同的连接选项：

| 选项 | 说明 |
| :--- | :--- |
| `--endpoint` | 部署地址。 |
| `--token` | 本次执行使用的 Bearer Token。 |
| `--output`、`-o` | 面向用户的 `table` 输出，或面向脚本的 `json` 输出。 |

部署地址按以下顺序确定：

1. `--endpoint`
2. `ASTRABOX_ENDPOINT`
3. `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT`；变量未设置时端口为 `8088`

直接通过 `astrabox serve` 启动的 Server 默认使用 `8000` 端口。连接这个进程时，应设置 `--endpoint http://127.0.0.1:8000`。

### 鉴权 {#authentication}

默认本地身份模式不需要凭证。部署启用鉴权后，CLI 按以下顺序使用凭证：

1. `--token`
2. `ASTRABOX_TOKEN`
3. OAuth 客户端凭证

使用 OAuth 客户端凭证时，需要同时设置三个必填变量：

```bash
export ASTRABOX_CLIENT_ID=<client-id>
export ASTRABOX_CLIENT_SECRET=<client-secret>
export ASTRABOX_TOKEN_URL=https://identity.example.com/oauth/token
export ASTRABOX_SCOPE=astrabox:admin  # 可选
astrabox get agents
```

OAuth 配置不完整时，命令以退出码 2 结束，并列出缺少的变量。只有设置了 `ASTRABOX_SCOPE` 时，CLI 才会在换取 Token 时发送 Scope。

`apply`、`diff` 和 `destroy` 会访问管理接口，因此用于这些命令的 OAuth 客户端需要 `astrabox:admin` Scope。Scope 和 Token 规则见 [API 鉴权](../api-authentication.md)。

### 输出格式和退出码

资源、Agent 和状态命令都接受面向用户的默认输出和可供程序读取的 JSON 输出；默认输出的具体格式取决于命令。使用 `--output json` 时，成功和失败都会返回 JSON。

`astrabox logs` 是例外：日志本身就是结果，因此无论选择哪种输出格式，命令都会输出原始 Compose 日志。`astrabox mcp serve` 则会在 stdout 中写入 MCP 协议消息。

| 退出码 | 含义 |
| :--- | :--- |
| `0` | 执行成功。 |
| `1` | 部署拒绝请求、资源不存在，或 Agent 执行结果包含错误。 |
| `2` | 命令参数错误，或配置文件无法读取、格式无效。 |
| `3` | 鉴权或权限检查失败。 |
| `4` | 无法访问部署、Token 地址或 Session 数据流，或超过就绪等待时间。 |
| `5` | 命令无法在不猜测的情况下继续，例如名称有歧义或 Agent 版本过期。 |

API 请求失败时，JSON 输出会在 `code` 字段中保留部署注册的错误码。

---

## 平台服务命令

除了资源命令，AstraBox CLI 还提供本地部署、MCP 集成和运维命令。

### `astrabox up`

在 AstraBox 源码目录中启动官方维护的 Compose 部署，并默认等待服务就绪。

```bash
# 启动部署
astrabox up

# 启动前重新构建服务镜像
astrabox up --build

# 修改就绪等待时间
astrabox up --wait-seconds 600

# Compose 启动服务后立即返回
astrabox up --no-wait

# 返回可供程序读取的启动结果
astrabox up --output json
```

启动前检查会确认当前目录包含 AstraBox 源码、Docker CLI 与 Daemon 可用，并且官方维护的 Compose 文件完整。执行结果会报告源码目录、Docker Server 版本、访问地址、就绪结果和 Agent 沙箱镜像状态。默认 Agent 沙箱镜像不存在时，请运行 `make build-agent-image`。部署使用其他 Agent 沙箱镜像时，请设置 `ASTRABOX_AGENT_IMAGE`。

### `astrabox down`

在 AstraBox 源码目录中停止官方维护的 Compose 部署。

```bash
# 停止服务，保留数据卷
astrabox down

# 停止服务，并删除数据库和所有命名数据卷中的状态
astrabox down --volumes
```

`--volumes` 会删除数据。没有这个选项时，命名数据卷会保留到下次启动。

### `astrabox logs`

读取官方维护的 Compose 部署日志。

```bash
# 显示每项服务最后 200 行日志
astrabox logs

# 查看一项服务
astrabox logs server

# 修改日志行数
astrabox logs server --tail 100

# 持续输出所有服务的新日志
astrabox logs --follow
```

可选参数使用 Compose 服务名，例如 `server`、`postgres`、`redis`、`sandbox-edge` 和 `sandbox-dns-edge`。即使添加 `--output json`，日志也保持原始文本格式。

### `astrabox mcp serve`

通过 stdio 把 AstraBox 管理操作作为 MCP 工具提供给其他应用。

```bash
astrabox mcp serve

astrabox mcp serve \
  --endpoint https://astrabox.example.com
```

MCP Server 通过 stdin/stdout 使用逐行 JSON-RPC，并提供以下工具：

| 工具 | 操作 |
| :--- | :--- |
| `astrabox_schema` | 读取 Agent 或 RuntimeProfile 配置字段。 |
| `astrabox_get` | 列出一类资源。 |
| `astrabox_export` | 把 RuntimeProfile 和 Agent 导出成 `astrabox.yaml` 文档。 |
| `astrabox_diff` | 预览文档变更，不写入数据。 |
| `astrabox_apply` | 创建或更新文档声明的资源。 |
| `astrabox_status` | 检查部署的健康状态和就绪状态。 |
| `astrabox_run` | 创建或继续对话，并发送一项任务。 |

请在客户端中把它注册为 stdio MCP Server。这个命令用于管理 AstraBox 部署；部署自身的 `/api/v1/mcp` 接口则用于[调用已经通过 MCP 提供的 Agent](../agent-mcp.md)。

### 运维命令

#### `astrabox serve`

通过 Uvicorn 启动 AstraBox FastAPI 应用。这是一个直接运行的 Server 进程，不是官方维护的 Compose 部署。

```bash
astrabox serve
astrabox serve --host 0.0.0.0 --port 8000
astrabox serve --channel-file-max-bytes 52428800
astrabox serve --reload --log-level debug
```

| 选项 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `--host` | 监听地址。 | `ASTRABOX_HOST`，之后是 `127.0.0.1` |
| `--port` | 监听端口。 | `ASTRABOX_PORT`，之后是 `8000` |
| `--a2a-push-url` | 每个获准接收通知的 HTTPS [回调地址](../a2a.md#a2a-push)传一次。 | `ASTRABOX_A2A_PUSH_URLS`，默认关闭 |
| `--a2a-grpc-config` | TLS [gRPC 监听器](../a2a.md#a2a-grpc)的 TOML 配置文件。 | `ASTRABOX_A2A_GRPC_CONFIG`，默认关闭 |
| `--channel-file-max-bytes` | [渠道普通文件](../channels.md#图片与文件)的单文件字节上限，包含历史引用。范围为 1 到 262144000。 | `ASTRABOX_CHANNEL_FILE_MAX_BYTES`，之后是 `26214400` |
| `--reload` | 代码变更后自动重载，只用于开发。 | 不启用 |
| `--log-level` | Uvicorn 日志级别。 | `ASTRABOX_LOG_LEVEL`，之后是 `info` |

当监听地址不是 loopback 且 `ASTRABOX_WEB_IDENTITY` 为 `none` 时，这个命令会拒绝在没有鉴权的情况下启动。请配置支持的身份认证方式；只有部署所在网络已经阻止未授权访问时，才显式设置 `ASTRABOX_ALLOW_UNAUTHENTICATED_BIND=1`。

#### `astrabox verify-opensandbox-snapshots`

创建一个真实沙箱，写入标记，暂停沙箱，恢复同一个沙箱，读取标记，最后删除测试沙箱。

```bash
astrabox verify-opensandbox-snapshots

astrabox verify-opensandbox-snapshots \
  --image <agent-image> \
  --lifecycle-base-url http://127.0.0.1:8080 \
  --timeout-seconds 720 \
  --json-out snapshot-evidence.json
```

这个运维命令会连接真实的 OpenSandbox 生命周期服务。没有传入 `--image` 时会使用 `ASTRABOX_AGENT_IMAGE`；超时时间必须在 1 到 720 秒之间；`--json-out` 会以原子方式写入不含密钥的验证结果。

---

## 常用工作流

### 📝 完整的本地部署流程

适合从源码目录启动 AstraBox，再通过配置文件管理：

```bash
# 1️⃣ 安装软件包
make install

# 2️⃣ 构建 Agent 沙箱镜像
make build-agent-image

# 3️⃣ 启动官方维护的部署
.venv/bin/astrabox up

# 4️⃣ 检查就绪状态
.venv/bin/astrabox status

# 5️⃣ 创建或导出配置文件
.venv/bin/astrabox init --from-deployment

# 6️⃣ 预览并应用修改
.venv/bin/astrabox diff -f astrabox.yaml
.venv/bin/astrabox apply -f astrabox.yaml

# 7️⃣ 向 Agent 发送任务
.venv/bin/astrabox run <agent-name> "检查部署状态"
```

执行最后一条命令前，请先通过 Web 控制台或 `astrabox.yaml` 连接模型服务并创建 Agent。

### 🔄 管理已有的远程部署

适合 AstraBox 已经运行在其他主机上的情况：

```bash
# 1️⃣ 设置部署地址和凭证
export ASTRABOX_ENDPOINT=https://astrabox.example.com
export ASTRABOX_TOKEN=<access-token>

# 2️⃣ 检查部署
astrabox status

# 3️⃣ 导出当前配置
astrabox init --from-deployment --file remote.astrabox.yaml

# 4️⃣ 检查修改
astrabox diff -f remote.astrabox.yaml

# 5️⃣ 应用修改
astrabox apply -f remote.astrabox.yaml

# 6️⃣ 使用 Agent
astrabox run <agent-name> "报告代码仓库的当前状态"
```

### 🔄 快速迭代流程

修改 `astrabox.yaml` 后：

```bash
# 方式 1：先 diff，再 apply
astrabox diff -f astrabox.yaml
astrabox apply -f astrabox.yaml

# 方式 2：先使用 apply 的 dry-run，再正式 apply
astrabox apply -f astrabox.yaml --dry-run
astrabox apply -f astrabox.yaml
```

同一个 Agent 被其他用户修改后，版本冲突会阻止本次更新。请重新执行 `diff`，检查最新状态后再应用。

### 🌍 管理多个部署

为每个部署使用独立的配置文件和访问地址：

```bash
# 开发环境
astrabox diff -f development.astrabox.yaml \
  --endpoint https://dev.astrabox.example.com
astrabox apply -f development.astrabox.yaml \
  --endpoint https://dev.astrabox.example.com

# 生产环境
astrabox diff -f production.astrabox.yaml \
  --endpoint https://astrabox.example.com
astrabox apply -f production.astrabox.yaml \
  --endpoint https://astrabox.example.com
```

配置文件本身不保存目标地址；确实需要时，也可以用同一份声明检查多个部署。

---

## 常见问题

### ❌ 找不到配置文件

**错误信息：**

```
astrabox.yaml: file does not exist
```

**解决办法：**

```bash
# 新配置
astrabox init

# 部署中已经有 RuntimeProfile 和 Agent
astrabox init --from-deployment

# 或指定已有文件
astrabox diff --file path/to/astrabox.yaml
```

### ❌ Docker 没有运行（本地部署）

**错误信息：**

```
astrabox: Docker is installed but its daemon is not answering
```

**解决办法：**

1. 启动 Docker Desktop 或 Docker Engine 服务。
2. 确认 `docker info` 可以成功执行。
3. 在 AstraBox 源码目录中重新运行 `astrabox up`。

`up`、`down` 和 `logs` 需要源码目录，因为官方维护的 Compose 配置保存在代码仓库中。

### ❌ 远程部署没有配置鉴权

**错误信息：**

```
astrabox: deployment refused the request with HTTP 401
```

**解决办法：**

```bash
# 使用 Bearer Token
export ASTRABOX_TOKEN=<access-token>

# 或配置 OAuth 客户端凭证
export ASTRABOX_CLIENT_ID=<client-id>
export ASTRABOX_CLIENT_SECRET=<client-secret>
export ASTRABOX_TOKEN_URL=https://identity.example.com/oauth/token
export ASTRABOX_SCOPE=astrabox:admin  # 可选
```

OAuth 客户端凭证只配置了一部分时，命令以退出码 2 结束，并列出缺少的变量。

### ❌ apply 执行失败

请根据退出码和 JSON 错误判断原因，不要匹配错误文案：

```bash
astrabox apply -f astrabox.yaml --output json
```

常见原因包括：

1. 文件不是有效的 YAML，或使用了不支持的文档版本。
2. 资源包含目标部署不接受的配置字段。
3. RuntimeProfile 没有包含完整替换所需的必填字段。
4. 部署中存在多个同名 Agent，无法确定要修改哪一个。
5. CLI 读取 Agent 后又发生了其他修改，版本检查拒绝了过期更新。

修改配置或检查最新资源状态后，请重新运行 `astrabox diff -f astrabox.yaml`。

### 💡 调试技巧

```bash
# 查看命令格式
astrabox apply --help

# 检查部署能否访问以及是否就绪
astrabox status --output json

# 查看可以配置的资源字段
astrabox schema agent --output json
astrabox schema runtime_profile --output json

# 查看完整资源文档
astrabox get agents --output json
astrabox get runtime_profiles --output json

# 查看本地 Server 日志
astrabox logs server --tail 200
```

本地启动失败时，`astrabox up` 会分别报告源码文件、Docker、就绪状态和 Agent 沙箱镜像的问题。

### CLI 不负责管理的内容

- **Deployment 绑定**：CLI 没有 `astrabox get deployments`，`apply` 也不配置 Channel 或定时任务绑定。请在 Web 控制台中配置，参阅 [Deployment](../deployments.md)。
- **回答 Agent 的待处理问题**：`run` 会报告 Agent 正在等待回答，但不能提交答案。请使用 Web 控制台或 [HTTP API](../api.md)。
- **非 Compose 部署的生命周期**：`up`、`down` 和 `logs` 只操作官方维护的 Compose 部署。Kubernetes 或已有 OpenSandbox 的部署方式见[部署 AstraBox](../deploy.md)；部署启动后，`status`、`get` 和 `apply` 等客户端命令仍可使用。

---

## 下一步

- 📖 [配置文件说明](./configuration.md) - 深入了解文件结构和资源字段
- 🚀 [快速开始](../quickstart.md) - 启动 AstraBox 并创建第一个 Agent
- 🛠️ [部署 AstraBox](../deploy.md) - 配置和运行自行部署的 AstraBox
