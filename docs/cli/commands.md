---
title: CLI Command Reference
---

# CLI Command Reference

**AstraBox CLI** is the core tool for interacting with an **AstraBox** deployment. It provides a complete set of commands designed to simplify and automate deployment startup, resource configuration, and **Agent** use. Whether you are running AstraBox locally, administering a remote deployment, or sending an Agent a task, **AstraBox CLI** provides the same command surface.

Each command below includes its purpose, parameters/options, examples, and operating notes.

## Command Overview

**AstraBox CLI** follows the standard format: `astrabox <command> [arguments] [options]`.

| Command | Description | Core Use Cases |
| :--- | :--- | :--- |
| `init` | **Initialize configuration**: Create `astrabox.yaml`, or export a deployment into one. | Start configuration as code; bring existing resources into a file. |
| `schema` | **View resource fields**: Read the Agent, RuntimeProfile, or Deployment field definitions from a deployment. | Author valid configuration; inspect candidate values. |
| `get` | **View resources**: List a collection or one member. | Inspect Agents, RuntimeProfiles, Assistants, Deployments, Schedules, Sessions, Artifacts, Connectors, Sandboxes, MCP Servers/Tokens, and Vaults. |
| `diff` | **Preview changes**: Show what `apply` would change without writing. | Review a configuration before applying it. |
| `apply` | **Apply configuration**: Create or update declared RuntimeProfiles, Agents, and Deployments. | Configure a deployment from a file; CI/CD integration. |
| `deployment` | **Manage Deployments & webhooks**: Configure webhooks, channel bindings, schedules, runs, delivery logs, and account links. | Full webhook/channel lifecycle without the Web console. |
| `schedule` | **Manage personal schedules**: Create, edit, trigger, and replay `/api/v1/me/schedules`. | Automate personal recurring Agent or Assistant tasks. |
| `session` | **Control Sessions & workspaces**: Send inputs, upload/download files, run terminal commands, manage shares, and run admin diagnostics. | Interact with and debug live Sessions from scripts or terminals. |
| `agent` | **Manage Agents & extensions**: CRUD Agents, inspect versions, prewarm/hibernate, configure categories, access, MCP servers, skills, connectors, and Vaults. | Full Agent lifecycle from CLI. |
| `assistant` | **Configure Assistants & defaults**: Create/list/delete Assistants, configure models/options/secrets/extensions/connectors, pause/resume workspaces, and edit admin defaults. | Full Assistant lifecycle from CLI. |
| `whoami` | **Inspect identity**: Print current user and auth session info. | Verify CLI authentication context. |
| `runtime-profile` | **Manage RuntimeProfiles**: List, inspect, upsert from JSON, delete, and list models. | Administer execution environment presets. |
| `environment` | **Manage Environments**: List, inspect current/named Environment, and update members. | Multi-environment administration. |
| `mcp-server` / `mcp-token` | **Manage MCP integration**: Administer global MCP servers and personal `/api/v1/mcp` tokens. | Wire external MCP servers and client tokens. |
| `connector` | **Manage connectors**: Configure OAuth client credentials, verify/publish, authorize, and disconnect. | Connect third-party work apps from CLI. |
| `artifact` | **Manage Artifacts**: List, inspect, rename, restore versions, and manage shares. | Scriptable Artifact inspection and sharing. |
| `sandbox` / `system` | **Operate the platform**: Inspect sandboxes/quotas, trigger idle sweeps, and view overview, health, errors, logs, and integrations. | Operator diagnostics without opening the console. |
| `api` | **Raw authenticated HTTP**: Send arbitrary `GET`/`POST`/`PUT`/`PATCH`/`DELETE` requests using CLI endpoint & token resolution. | Escape hatch for custom or newly added endpoints. |
| `run` | **Run an Agent**: Send a task and stream the reply. | Use an Agent from a terminal or script. |
| `answer` | Submit structured answers to a pending interaction. | Continue the same response after a question or approval. |
| `follow` | Read an existing response from a cursor. | Recover output after a disconnected stream. |
| `status` | **View status**: Probe the deployment's health and readiness endpoints. | Monitor a local or remote deployment. |
| `destroy` | **Clean up resources**: Delete the Agents declared in a file. | Remove declared Agents with explicit confirmation. |
| `model-account` | **Keep model accounts**: Sign in to a ChatGPT account and link it to your user, add an Anthropic API key, list your accounts, or share a ChatGPT account with your team. | Let conversations you start spend your ChatGPT plan or your Anthropic API key. |
| `assistant` | **Configure an Assistant**: Read and change one of your Assistants' model and Agent-program configuration, set the credentials its runtime asks for, and pause or resume its workspace. | Switch an Assistant's model or reasoning effort from a script and keep its history. |
| `vault` | **Manage Credential Vaults**: Create, inspect, archive, and delete Credential Vaults and write-only credentials. | Provision Vaults and rotate secrets from `-f` or stdin without putting secrets on the command line. |
| `up` | **Start locally**: Start the maintained Compose deployment. | Run AstraBox from a source checkout. |
| `down` | **Stop locally**: Stop the maintained Compose deployment. | Stop services or delete their volumes. |
| `logs` | **View local logs**: Read or follow Compose service logs. | Diagnose a local deployment. |
| `mcp serve` | **Serve MCP tools**: Expose administration commands over stdio. | Let an MCP client administer AstraBox. |
| `serve` | **Run the API server**: Start the FastAPI application with Uvicorn. | Local development and operator workflows. |
| `verify-opensandbox-snapshots` | **Verify snapshots**: Exercise pause and resume against OpenSandbox. | Deployment verification by operators. |

---

## `astrabox init`

`astrabox init` guides you through creating an `astrabox.yaml` file. It supports both “start from a skeleton” and “export an existing deployment”, significantly improving configuration efficiency.

### Modes

1. **Skeleton Mode**: Create an annotated file without contacting a deployment. Suitable for developers starting configuration from scratch.
2. **Export Mode**: Project the RuntimeProfiles and Agents already held by a deployment into a file that `astrabox apply` accepts.

### Syntax

```bash
# Skeleton mode: create an annotated configuration file
astrabox init [options]

# Export mode: export an existing deployment
astrabox init --from-deployment [options]
```

### Core Parameter

- `--file`, `-f` (optional):
  - **Description**: Where to write the configuration file.
  - **Default**: `astrabox.yaml`.
  - **Constraints**: The command refuses to overwrite an existing file unless `--force` is present.

### Skeleton Mode Options

| Option | Description | Example |
| :--- | :--- | :--- |
| `--file`, `-f` | Write the skeleton to another path. | `--file config/astrabox.yaml` |
| `--force` | Overwrite the target if it already exists. | `--force` |

### Export Mode Options

| Option | Description | Example |
| :--- | :--- | :--- |
| `--from-deployment` | Export a running deployment instead of writing the skeleton. | `--from-deployment` |
| `--endpoint` | Set the deployment base URL. | `--endpoint https://astrabox.example.com` |
| `--token` | Send a bearer token to the deployment. | `--token <access-token>` |

### Common Options

| Option | Description | Default |
| :--- | :--- | :--- |
| `--output`, `-o` | Output format: `table` or `json`. | `table` |
| `--force` | Overwrite the target file. | Disabled |

### Examples

#### Skeleton Mode

```bash
# Example 1: create astrabox.yaml in the current directory
astrabox init

# Example 2: create the file at a specified path
astrabox init --file config/astrabox.yaml

# Example 3: overwrite an existing file
astrabox init --force

# Example 4: shorthand for a specified path
astrabox init -f deploy/astrabox.yaml
```

#### Export Mode

```bash
# Example 5: export the default local deployment
astrabox init --from-deployment

# Example 6: export a remote deployment
astrabox init --from-deployment \
  --endpoint https://astrabox.example.com

# Example 7: export to a specified path
astrabox init --from-deployment \
  --file deploy/astrabox.yaml

# Example 8: export with a bearer token
astrabox init --from-deployment \
  --endpoint https://astrabox.example.com \
  --token <access-token>

# Example 9: export and return the result as JSON
astrabox init --from-deployment --output json
```

**Best practices**

- Resolve duplicate Agent names before export. `init --from-deployment` refuses an ambiguous name and leaves the output file untouched rather than writing a document `apply` cannot identify.

- **Start from a skeleton**: For a new deployment, start with the annotated file and read the accepted fields with `astrabox schema`.
- **Use export mode**: When a deployment already has working RuntimeProfiles and Agents, export it instead of recreating those resources by hand.
- **Review before overwriting**: Use a different `--file` path or version control before combining `--force` with an existing file.

### Output

#### Skeleton mode output

After running a skeleton-mode command, you will see output similar to:

```text
{
  "agents": 1,
  "runtime_profiles": 1,
  "file": "astrabox.yaml",
  "from_deployment": false
}
wrote astrabox.yaml
```

The generated file contains `version: 1`, one example RuntimeProfile, and one example Agent. Use `astrabox schema runtime_profile` and `astrabox schema agent` to replace the example fields with values accepted by the deployment.

#### Export mode output

After running an export-mode command, you will see output similar to:

```text
{
  "agents": 2,
  "runtime_profiles": 1,
  "file": "astrabox.yaml",
  "from_deployment": true
}
wrote astrabox.yaml
```

### Export mode deep dive

Export mode lets you move a deployment configured in the web console into an `astrabox.yaml` file without recreating it by hand.

#### How it works

1. **Read the field schemas**: Reads the Agent and RuntimeProfile authoring schemas from the deployment.
2. **Read the resources**: Reads the RuntimeProfiles and Agents the deployment holds.
3. **Project writable fields**: Keeps only fields declared by the corresponding authoring schema.
4. **Write the file**: Writes a `version: 1` document that `astrabox diff` and `astrabox apply` accept.

#### What the export does

The generated file is responsible for:

- **Declaring RuntimeProfiles first**: A fresh deployment can create a RuntimeProfile before an Agent refers to it.
- **Excluding server-managed fields**: IDs, versions, ownership, and timestamps are not written into the file.
- **Preserving stored secrets**: Masked secret values can be applied unchanged to keep the secret already stored by the deployment.

#### Requirements for export mode

```bash
# AstraBox CLI must be installed
astrabox --help

# The deployment must be reachable
astrabox status
```

#### FAQ

**Q: Can I create a file without a running deployment?**

A: Yes. `astrabox init` writes the annotated skeleton and contacts nothing.

**Q: Why did the command refuse to write the file?**

A: The target already exists. Choose another path or pass `--force` after reviewing the existing file.

**Q: Can the exported file be applied to another deployment?**

A: Yes, when the target deployment accepts the same resource fields and candidate values. Check it with `astrabox schema` and `astrabox diff` first.

---

## `astrabox schema`

`astrabox schema` reads the resource fields that a deployment accepts when writing an Agent or RuntimeProfile. The schema includes every field's key, type, whether it is required, and its candidate values where it has a fixed set.

### Usage

```bash
# Read the Agent field schema
astrabox schema agent

# Read the RuntimeProfile field schema
astrabox schema runtime_profile
```

### Two resource schemas

#### 🎯 Agent schema

The Agent schema describes the settings that define what an Agent uses and how it behaves, including its name, model, RuntimeProfile, system prompt, MCP Servers, Skills, Plugins, repository, and other supported settings.

```bash
astrabox schema agent
```

#### ⚡ RuntimeProfile schema

The RuntimeProfile schema describes the Agent program, model-service connection, credentials, and defaults available to Agents that use the RuntimeProfile.

```bash
astrabox schema runtime_profile
```

### Main parameters

#### Resource kind

| Parameter | Description | Allowed values |
| :--- | :--- | :--- |
| `kind` | Resource type whose authoring schema should be shown. | `agent`, `runtime_profile` |

#### Candidate values

When a field accepts only a fixed set, the table output shows those values in the `ENUM` column. The JSON output includes the complete field descriptors, including nested item schemas.

```bash
# Human-readable field table
astrabox schema runtime_profile

# Complete machine-readable schema
astrabox schema runtime_profile --output json
```

The candidate values are supplied by the deployment. For example, `engine_kind` selects an installed Agent program and `endpoint_provider` selects a model-service connection type.

### Control options

| Option | Description | Default |
| :--- | :--- | :--- |
| `--endpoint` | Deployment base URL. | `ASTRABOX_ENDPOINT`, then the maintained local address |
| `--token` | Bearer token. | `ASTRABOX_TOKEN`, then OAuth client credentials |
| `--output`, `-o` | Output format: `table` or `json`. | `table` |

### Examples

#### Example 1: inspect Agent fields

```bash
astrabox schema agent
```

The table lists the field key, type, required status, and candidate values. Use those keys inside an item under `agents:` in `astrabox.yaml`.

#### Example 2: inspect RuntimeProfile fields

```bash
astrabox schema runtime_profile
```

Use those keys inside an item under `runtime_profiles:` in `astrabox.yaml`.

#### Example 3: read nested field definitions

```bash
astrabox schema agent --output json
```

JSON output includes field descriptions and item schemas that do not fit in the table.

#### Example 4: inspect a remote deployment

```bash
astrabox schema agent \
  --endpoint https://astrabox.example.com
```

#### Example 5: use a bearer token

```bash
astrabox schema runtime_profile \
  --endpoint https://astrabox.example.com \
  --token <access-token>
```

#### Example 6: use environment variables

```bash
export ASTRABOX_ENDPOINT=https://astrabox.example.com
export ASTRABOX_TOKEN=<access-token>
astrabox schema agent
```

#### Example 7: CI/CD integration

```bash
astrabox schema agent --output json > agent-schema.json
astrabox schema runtime_profile --output json > runtime-profile-schema.json
```

### Configuration validation

`astrabox schema` does not validate a local file. `astrabox diff -f astrabox.yaml` parses the document, checks its top-level structure, reads these schemas, and validates every declared field before it sends any write.

### Best practices

1. **Read the schema before authoring**: Start with the deployment you plan to configure.
2. **Use JSON for automation**: The JSON form preserves the complete field descriptors.
3. **Keep candidate values out of scripts**: Read fixed sets from the target deployment instead of assuming every deployment has the same Agent programs or model connections.
4. **Preview the file**: Run `astrabox diff` after changing `astrabox.yaml`.
5. **Keep secrets out of source control**: Prefer the web console or deployment secret management for credentials; exported secret values are masked.

---

## `astrabox get`

`astrabox get` lists the resources held by a deployment. It can return a collection or one member matched by name and then by ID.

### Usage

```bash
astrabox get <kind> [name] [options]
```

### Parameter description

| Parameter/Option | Description | Required |
| :--- | :--- | :--- |
| `kind` | Collection to read. | Yes |
| `name` | Return one member, matched by name and then by ID. | No |
| `--endpoint` | Deployment base URL. | No |
| `--token` | Bearer token. | No |
| `--output`, `-o` | Output format: `table` or `json`. | No |

### Resource collections

#### Supported kinds

| Kind | What it returns |
| :--- | :--- |
| `agents` | Agents that can start conversations and perform tasks. |
| `agent-categories` | Agent catalog categories and their IDs. |
| `runtime_profiles` | Reusable Agent-program and model-service settings. |
| `assistants` | Assistants exposed by the deployment. |
| `sessions` | Conversations and their current state. |
| `mcp-servers` | Remote MCP Server configurations stored by the deployment. |
| `vaults` | Credential Vault metadata and IDs. Requires platform administration access. |

#### Complete example

```bash
# List every Agent
astrabox get agents

# Read one Agent by name
astrabox get agents researcher

# Read one Session by ID
astrabox get sessions <session-id>

# Return complete RuntimeProfile documents
astrabox get runtime_profiles --output json
```

#### Use cases

- **Inspect before editing**: Read the current resource before changing it in the web console or `astrabox.yaml`.
- **Find IDs for automation**: JSON output includes the complete stored documents.
- **Monitor conversations**: List Sessions to see their IDs and current states.
- **Discover model settings**: Read RuntimeProfiles before choosing one for an Agent.

### Output

The default table displays the identifying and commonly used fields for the selected collection. `--output json` returns the complete documents.

```text
NAME        MODEL         RUNTIME_PROFILE_NAME  ENABLED  AGENT_ID
researcher  <model-name>  default               true     <agent-id>
```

### Examples

```bash
# Example 1: list Agents
astrabox get agents

# Example 2: list RuntimeProfiles
astrabox get runtime_profiles

# Example 3: list Assistants
astrabox get assistants

# Example 4: list Sessions
astrabox get sessions

# Example 5: list remote MCP Server configurations
astrabox get mcp-servers

# Example 6: read one member by name
astrabox get agents researcher

# Example 7: read one member by ID
astrabox get sessions <session-id>

# Example 8: query a remote deployment
astrabox get agents --endpoint https://astrabox.example.com

# Example 9: machine-readable output
astrabox get agents --output json
```

### Notes

- A missing named member exits with code 1.
- If several members match the supplied name, JSON output returns the matching list instead of guessing which one was intended.
- Table output is intentionally compact; use JSON when a script needs nested settings or server-managed fields.
- `get` only reads resources and sends no writes.

---

## `astrabox diff`

`astrabox diff` previews what applying an `astrabox.yaml` file would change. It performs the same reads as `astrabox apply` and sends no writes.

### Usage

```bash
astrabox diff --file <path> [options]
```

### Parameter Description

| Parameter/Option | Description | Required |
| :--- | :--- | :--- |
| `--file`, `-f` | Path to `astrabox.yaml`. | Yes |
| `--endpoint` | Deployment base URL. | No |
| `--token` | Bearer token. | No |
| `--output`, `-o` | Output format: `table` or `json`. | No |

### Comparison Process

1. **Load configuration**: Read and parse the YAML document.
2. **Validate structure**: Require `version: 1`, known top-level keys, and correctly shaped resource lists.
3. **Read field schemas**: Validate each Agent and RuntimeProfile against the target deployment.
4. **Match resources**: Match declared resources to stored resources by name.
5. **Report actions**: Show whether each resource would be created, updated, or left unchanged.

`diff` stops on an ambiguous Agent name instead of selecting one. This is the same conflict behavior used by `apply`.

### Usage Examples

```bash
# Example 1: preview the default file
astrabox diff --file astrabox.yaml

# Example 2: shorthand
astrabox diff -f astrabox.yaml

# Example 3: preview against a remote deployment
astrabox diff -f astrabox.yaml \
  --endpoint https://astrabox.example.com

# Example 4: return machine-readable results
astrabox diff -f astrabox.yaml --output json
```

### After Comparison

The default table contains one row per declared resource:

```text
KIND             NAME        ACTION     FIELDS
runtime_profile  default     unchanged
agent            researcher  update     model, system
```

- `create`: The resource does not exist and `apply` would create it.
- `update`: The resource exists and the listed fields differ.
- `unchanged`: The resource already matches the declaration.

Review the result, then run `astrabox apply -f astrabox.yaml` to send the writes.

---

## `astrabox apply`

`astrabox apply` creates or updates every RuntimeProfile and Agent declared in an `astrabox.yaml` file.

### Usage

```bash
astrabox apply --file <path> [options]
```

### Parameter Description

| Parameter/Option | Description | Required |
| :--- | :--- | :--- |
| `--file`, `-f` | Path to `astrabox.yaml`. | Yes |
| `--dry-run` | Report what would change without sending a write. | No |
| `--endpoint` | Deployment base URL. | No |
| `--token` | Bearer token. | No |
| `--output`, `-o` | Output format: `table` or `json`. | No |

### Execution Flow

```
Load and validate astrabox.yaml
        ↓
Read resource schemas and current resources
        ↓
Apply RuntimeProfiles before Agents
        ↓
Create or update each declared resource
        ↓
Return one action for every declaration
```

- **RuntimeProfile writes are complete replacements**: Declare all required RuntimeProfile fields. Starting from `astrabox init --from-deployment` avoids accidentally omitting existing settings.
- **Existing Agents accept partial declarations.** The command carries forward stored values required by the authoring API and uses the stored version to refuse a concurrent edit. Only declared changes appear in the plan.
- **No implicit deletion**: A resource omitted from the file remains on the deployment. Use `astrabox destroy` to remove declared Agents.

### Usage Examples

```bash
# Example 1: apply the default file
astrabox apply --file astrabox.yaml

# Example 2: shorthand
astrabox apply -f astrabox.yaml

# Example 3: preview through the apply command
astrabox apply -f astrabox.yaml --dry-run

# Example 4: apply to a remote deployment
astrabox apply -f astrabox.yaml \
  --endpoint https://astrabox.example.com

# Example 5: machine-readable result for CI/CD
astrabox apply -f astrabox.yaml --output json
```

### Why Use apply

- ✅ **One declaration**: Keep related RuntimeProfiles and Agents in the same file.
- ✅ **Dependency order**: RuntimeProfiles are created or updated before Agents refer to them.
- ✅ **Conflict protection**: A stale Agent version or ambiguous name fails instead of overwriting or guessing.
- ✅ **Repeatable result**: A second apply reports unchanged resources when the declaration already matches.
- ✅ **Automation support**: JSON output and stable exit codes work in scripts and CI/CD pipelines.

---

## `astrabox agent`

### Delegate from a local Agent {#agent-task}

Give your local Agent access to the `astrabox` executable. Configure
`ASTRABOX_ENDPOINT` and provide `ASTRABOX_TOKEN` through its secret manager.
Keep tokens out of prompts, command arguments and transcripts. Grant
`astrabox:read` to discover Agents and check tasks. Add `astrabox:write` to
delegate work, answer requests or cancel tasks. Target access and conversation
ownership still apply. Agents running in AstraBox use the signed
[agents MCP tools](../a2a.md#message-an-existing-conversation).

Have the local Agent find a target with `astrabox agent list -o json`. Use its
`agent_id` in place of `$AGENT_ID`. Send the user's instruction through stdin.
Save `task.id` as `$TASK_ID` and keep `session_id` and `context_id` for tracing.

```bash
printf '%s\n' 'How many applications arrived yesterday?' | astrabox agent task start "$AGENT_ID" --message-id daily-01 --message-file - -o json
astrabox agent task get "$AGENT_ID" "$TASK_ID" --history-length 0 -o json
astrabox agent task follow-up "$AGENT_ID" "$TASK_ID" --message-id daily-02 --message "Group them by channel." -o json
```

`start` returns as soon as the server accepts the work. Check the exit code,
then `task.status.state`. Read `task.artifacts` on `TASK_STATE_COMPLETED`.
For `TASK_STATE_SUBMITTED` or `TASK_STATE_WORKING`, keep the ID and check later.
Surface failures, cancellations and rejections to the user. Pause for the
user on `TASK_STATE_INPUT_REQUIRED` or `TASK_STATE_AUTH_REQUIRED`.

Choose a fresh message ID for each new instruction. If a response is lost,
retry with the same ID and arguments. `follow-up` reads the specified task
before sending to its context. `get` returns the latest status, results and
any pending interaction. For long messages use `--message-file PATH` or
`--message-file -` to read from stdin.

Only after the user explicitly answers or authorizes a pending interaction,
use the exact interaction ID from `get` and an answer matching its contract.

```bash
astrabox agent task answer <agent-id> <task-id> --interaction-id <id> --answer-file answer.json --message-id daily-03
```

For a task that needs context, use `--reference-task-id` for each relevant
earlier task, `--data-file` for a JSON part, `--url` for a link, or `--attach`
for each file. Use `--wait` to block until completion or an interaction, or
`--stream` to print one JSON event per line. A disconnect leaves work running.
With `-o json`, a stream failure produces one final line with `ok: false`
and a nonzero exit code. Read the task or subscribe again using its ID.
`--outcome` requests the
[task outcome extension](../a2a.md#task-outcome-v1).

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

The default binding is JSON-RPC. For TLS gRPC use `--binding grpc` with an
explicit trusted `--grpc-target HOST:PORT`, a scoped API token and optionally
`--grpc-ca FILE`. `--timeout` sets the read timeout in seconds. For
[notifications](../a2a.md#a2a-push), supply a private configuration file or
read it from stdin with `-`. A minimal file contains
`{"id":"daily","url":"https://alerts.example.org/tasks"}`.
Use `--push-config callback.json` to register when sending the message.
The server validates URLs against its deployment settings.

### Prewarm webhooks {#agent-prewarm}

Use a new [webhook](../authoring-agents.md#prewarm-webhooks) per sender.
Copy the one-time `secret` value from `create` into a private file or use
`--secret-file -` to read from stdin. `trigger` submits a real rebuild.
Use a new delivery key for each new build. An optional `--payload-file`
supplies the raw body for signing.

```bash
astrabox agent prewarm webhook create <agent-id> --name build -o json
astrabox agent prewarm webhook list <agent-id>
astrabox agent prewarm webhook trigger <webhook-id> --secret-file ./webhook.secret --idempotency-key build-42
astrabox agent prewarm status <agent-id>
astrabox agent prewarm webhook rotate <agent-id> <webhook-id> --yes
astrabox agent prewarm webhook delete <agent-id> <webhook-id> --yes
```

`rotate` prints a new secret once. Update the sender immediately. `delete`
revokes the URL. For a manual rebuild run `astrabox agent prewarm refresh <agent-id>`.

### Create and assign a category

Use the category ID in the Agent's `categories` field. That field declares the complete list, so include the existing IDs you want to keep. Apply the updated document with `astrabox apply -f astrabox.yaml`.

```bash
astrabox get agent-categories "Sandbox use" -o json
astrabox agent category create "Sandbox use" -o json
```

Platform administrators can create categories. Creating a duplicate name returns a conflict. Use `get agent-categories` with the stored name or ID to reuse a category.

### Rename, reorder and delete categories

Renaming keeps the category ID and its Agent assignments. Reordering takes every category ID exactly once. Deleting also removes the category from each Agent that uses it and reports how many assignments were removed.

```bash
astrabox agent category rename <category-id> "New name" -o json
astrabox agent category reorder <first-category-id> <second-category-id> -o json
astrabox agent category delete <category-id> --yes -o json
```

### Show and set Agent access

Use the Agent ID from `astrabox get agents`. Agent managers and platform administrators can read or replace its access policy. `set` takes all three fields. Carry over the existing manager and allowlist IDs when you want to keep them. A list flag with no IDs clears that list.

```bash
astrabox agent access show <agent-id> -o json
astrabox agent access set <agent-id> --visibility public \
  --admins <manager-user-id> --allowed-user-ids <allowed-user-id> -o json
```

### Show and set Credential Vault bindings

Platform administrators select existing Vaults by ID. `set` replaces the ordered binding list. Supply `--vault-ids` with no IDs to clear it. The commands take Vault IDs and return binding metadata.

```bash
astrabox get vaults -o json
astrabox agent vaults show <agent-id> -o json
astrabox agent vaults set <agent-id> --vault-ids <vault-id> -o json
```

---

## `astrabox run`

`astrabox run` starts a conversation with an Agent, sends one task, and streams the reply until it ends or asks a question. It can also continue an existing Session.

### Usage

```bash
astrabox run <agent> <task> [options]
```

### Parameter Description

| Parameter/Option | Description | Required | Default |
| :--- | :--- | :--- | :--- |
| `agent` | Agent name or Agent ID. The positional value remains required when `--session` is used. | Yes | — |
| `task` | Task to send to the Agent. | Yes | — |
| `--session` | Continue an existing Session instead of starting a conversation. | No | Starts a conversation |
| `--timeout` | Time budget in seconds for the conversation and streamed reply. | No | `900` |
| `--endpoint` | Deployment base URL. | No | Local maintained address |
| `--token` | Bearer token. | No | RuntimeProfile or OAuth credentials |
| `--output`, `-o` | Output format: `table` or `json`. | No | `table` |

### Usage Examples

#### Example 1: Send a task directly (simplest)

```bash
astrabox run researcher "Summarize this week's repository changes"
```

The command resolves `researcher` by name or ID, creates a conversation, sends the task, and streams the reply. The task is held until the conversation's sandbox has started.

#### Example 2: Send a longer task

```bash
astrabox run researcher \
  "Compare the two proposals in docs/ and list the evidence for each conclusion"
```

#### Example 3: Use a remote deployment

```bash
astrabox run researcher "Review the open pull requests" \
  --endpoint https://astrabox.example.com
```

#### Example 4: Use a bearer token

```bash
astrabox run researcher "Prepare the release notes" \
  --endpoint https://astrabox.example.com \
  --token <access-token>
```

#### Example 5: Continue an existing Session

```bash
astrabox run researcher "Continue from the previous result" \
  --session <session-id>
```

The `agent` positional value is still required by the command syntax, but the existing Session selects the conversation that receives the task. If the Agent is still answering an earlier message, the task queues behind it and the command prints only the reply to this task.

#### Example 6: Return one JSON result

```bash
astrabox run researcher "Return the latest status" --output json
```

In JSON mode, the reply is accumulated into the result object so stdout remains one valid JSON document.

#### Example 7: Set a shorter deadline

```bash
astrabox run researcher "Run the smoke check" --timeout 120
```

### Execution Output

With the default table output, response text is printed as it arrives. When the reply ends or asks a question, the command reports the Session ID and whether the Agent is waiting for an answer.

```text
Reviewing the repository now...
The release checklist has three remaining items.
session <session-id>
```

With `--output json`, the result contains the accumulated `text`, the number of reply `parts` read, `errors`, `session_id`, `response_id`, `after_seq`, and `pending_interaction` fields. `after_seq` is the server's cursor after the reply segment returned by the command.
When the Session stream reports that the input failed, the result also includes the error `code` and any `user_action` from that event.
If a request fails after the command has a Session ID, the error includes that `session_id`. HTTP errors keep the deployment's registered `code` when the response provides one.

### Notes

1. **No readiness wait**: A new conversation exists before its sandbox is ready. The deployment holds the task until the sandbox has started, so the command sends it at once.
2. **The stream uses the remaining deadline**. `--timeout` includes time spent starting the sandbox and waiting for output, including while the stream is quiet.
3. A question or approval pauses the reply. The command returns it as `pending_interaction` so the caller can use [`astrabox answer`](#astrabox-answer).
4. If an unanswered interaction is already pending, `run --session` exits with code 5 and reports `INTERACTION_PENDING` with the interaction and its IDs. The command checks before sending a message.
5. **Streaming differs by output format**: Table output prints response text live; JSON output buffers it so the JSON document remains parseable.
6. **Agent errors affect the exit code**: If the reply contains errors, or the deployment could not hand the task to the Agent, the command exits with code 1.

---

## `astrabox answer`

Submit an answer for the Session's pending interaction and read the same response through its next question or end. Use the Session ID and `pending_interaction.interaction_id` from `run` or the previous continuation.

```bash
astrabox answer <session-id> <interaction-id> --file answer.json --after-seq <cursor> -o json
```

The file contains the answer object. Use `--file -` to read it from standard input. Use the question IDs and option labels from the pending interaction. Answers can contain multiple questions and multiple selections, as described in [Permission Modes](../permission-modes.md).

```json
{
  "answers": [
    {"question_id": "colors", "option_labels": ["RED", "BLUE"]},
    {"question_id": "shape", "option_label": "SQUARE"}
  ]
}
```

Use the previous result's `after_seq`. If omitted, the command reads the Session's cursor before submitting. A confirmed answer returns `answered: true`. An interaction that is already answered or closed is refused with `INTERACTION_NOT_OPEN`. The deployment checks that the caller owns the Session.

## `astrabox follow`

Read an existing response using the Session ID, response ID and cursor from an earlier result. A stream that exceeds the deadline returns `SESSION_STREAM_TIMEOUT` with exit code 4 and a recovery cursor. The same cursor is available if the stream disconnected after an answer was confirmed. It starts before the output that the failed command had buffered.

```bash
astrabox follow <session-id> <response-id> --after-seq <cursor> -o json
```

If `run` timed out before receiving a response ID, read `GET /api/v1/sessions/{session_id}/messages` once the reply appears. Match the error's `input_id` against the assistant message's `metadata.input_ids`. Use that message's ID as the response ID and the error's `after_seq` as the cursor.

If the connection dropped before the answer receipt, read the Session to see whether the same interaction is still pending. Continue with `follow` when it was already answered. The deployment accepts at most one answer for the interaction.

---

## `astrabox status`

`astrabox status` probes a deployment's health and readiness endpoints. It works with local and remote deployments and does not require a source checkout.

### Usage

```bash
astrabox status [options]
```

### Parameter Description

| Option | Description | Default |
| :--- | :--- | :--- |
| `--endpoint` | Deployment base URL. | `ASTRABOX_ENDPOINT`, then `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT` |
| `--token` | Bearer token. | `ASTRABOX_TOKEN`, then OAuth client credentials |
| `--output`, `-o` | Output format: `table` or `json`. | `table` |

### Output Example

#### 🏠 Local Deployment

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

#### ☁️ Remote Deployment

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

### Status Description

| Field | Description |
| :--- | :--- |
| `endpoint` | Deployment address that was probed. |
| `healthy` | Whether `/healthz` answered successfully. |
| `ready` | Whether `/readyz` reported that the deployment can serve traffic. |
| `detail` | Health detail when unhealthy; otherwise readiness detail. |

If no deployment answers, the command exits with code 4 and includes the endpoint and probe details in JSON output.

### Usage Examples

```bash
# Example 1: view the default local deployment
astrabox status

# Example 2: view a remote deployment
astrabox status --endpoint https://astrabox.example.com

# Example 3: use environment configuration
ASTRABOX_ENDPOINT=https://astrabox.example.com astrabox status

# Example 4: return machine-readable output
astrabox status --output json
```

---

## `astrabox destroy`

`astrabox destroy` deletes every Agent declared in an `astrabox.yaml` file. It requires explicit acknowledgement and reports declared RuntimeProfiles as retained.

### Usage

```bash
astrabox destroy --file <path> --yes [options]
```

### Parameter Description

| Parameter/Option | Description | Required |
| :--- | :--- | :--- |
| `--file`, `-f` | Path to `astrabox.yaml`. | Yes |
| `--yes` | Acknowledge that the command deletes live Agents. | Yes |
| `--endpoint` | Deployment base URL. | No |
| `--token` | Bearer token. | No |
| `--output`, `-o` | Output format: `table` or `json`. | No |

### Safety Confirmation

The command has no interactive prompt. It refuses to run unless `--yes` is present:

```bash
astrabox destroy -f astrabox.yaml --yes
```

Review the file and run `astrabox diff` or `astrabox get agents` before acknowledging deletion.

### What Will Be Deleted

#### Agents

Every item under `agents:` is matched by name and deleted when present. A declared Agent that is already absent is reported as `absent`.

#### RuntimeProfiles

Items under `runtime_profiles:` are reported as `retained`. Delete an unused RuntimeProfile in the console.

Resources omitted from the file are not touched.

### Execution Output

```text
KIND             NAME        ACTION    FIELDS
agent            researcher  delete
runtime_profile  default     retained
```

### Usage Examples

```bash
# Example 1: delete declared Agents
astrabox destroy --file astrabox.yaml --yes

# Example 2: shorthand
astrabox destroy -f astrabox.yaml --yes

# Example 3: delete declared Agents from a remote deployment
astrabox destroy -f astrabox.yaml --yes \
  --endpoint https://astrabox.example.com

# Example 4: return machine-readable results
astrabox destroy -f astrabox.yaml --yes --output json
```

### Important Notes

1. **Deletion cannot be inferred from apply**: Removing an Agent from `astrabox.yaml` does not delete it. Use `destroy` with a file that declares the Agent.
2. **The whole Agent declaration is not required for matching**: The command matches declared Agents by `name`; the file must still satisfy the document and resource schemas.
3. **Ambiguous names fail**: If several stored Agents share the declared name, the command exits with a conflict instead of choosing one.
4. **RuntimeProfile deletion is not supported**: RuntimeProfiles remain on the deployment.
5. **Keep a recoverable declaration**: Store the reviewed file in version control if you may need to recreate the Agent later.

---

## `astrabox model-account`

`astrabox model-account` keeps the model accounts that pay for your model requests on your AstraBox user: ChatGPT accounts, linked through OpenAI's Sign in with ChatGPT, and Anthropic API keys. The deployment keeps each account's tokens or key; `list` never shows them. See [Use a ChatGPT plan](../models.md#use-a-chatgpt-plan) and [Use your own Anthropic API key](../models.md#anthropic-api-key).

### Usage

```bash
astrabox model-account login chatgpt [--account <account_id>] [--timeout <seconds>] [options]
astrabox model-account add anthropic [--label <label>] [--account <account_id>] [options]
astrabox model-account list [options]
astrabox model-account share <account_id> [options]
astrabox model-account unshare <account_id> [options]
```

### Parameter Description

| Option | Description | Default |
| :--- | :--- | :--- |
| `chatgpt` | The account's vendor (`login` only). | Required |
| `anthropic` | The account's vendor (`add` only). | Required |
| `--account` | `login`: sign in to this linked account again instead of linking another. `add`: replace this account's key instead of adding an account. | None |
| `--label` | How the added account is named (`add` only). | `Anthropic API key …` and the key's last four characters |
| `<account_id>` | The ChatGPT account to share with your team's pool, or to stop sharing (`share` and `unshare`). | Required |
| `--timeout` | Seconds to wait for the browser to return (`login` only). | `600` |
| `--endpoint` | Deployment base URL. | `ASTRABOX_ENDPOINT`, then `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT` |
| `--token` | Bearer token. | `ASTRABOX_TOKEN`, then OAuth client credentials |
| `--output`, `-o` | Output format: `table` or `json`. | `table` |

### How `login` works

OpenAI returns the browser to `http://127.0.0.1:<port>/auth/callback`, which reaches the computer running the browser. Run `login` on that computer, against your deployment's address:

1. The command listens on a free port of `127.0.0.1`.
2. It asks the deployment to start a sign-in for that address and opens the returned OpenAI page in your browser. It also prints the address, for a browser that does not open by itself.
3. You approve the account and its plan usage at OpenAI. The browser returns to the listener and shows a page you can close.
4. The command hands the browser's return to the deployment, which exchanges the code, validates the sign-in, and stores the account. The command prints the linked account.

A started sign-in can be completed once, within ten minutes. Your first linked ChatGPT account becomes your default ChatGPT account.

### How `add` works

`add anthropic` prompts for the key without echoing it, or reads the first line of standard input when that is not a terminal, so the key never appears on the command line or in your shell history. The deployment checks the key by reading Anthropic's model list with it, and keeps it only when Anthropic accepts it; otherwise the command fails with `MODEL_ACCOUNT_API_KEY_REJECTED`. Your first key becomes your default Anthropic API key.

### Share an account with your team

`share` lets other members' conversations spend the account's ChatGPT plan once their own accounts reach their plan usage limit; `unshare` takes it back from their next response. The deployment's team pool must be on (`ASTRABOX_MODEL_ACCOUNT_POOL_ENABLED`); otherwise `share` fails with `MODEL_ACCOUNT_POOL_DISABLED`. Only a ChatGPT account can be shared: sharing an Anthropic API key fails with `MODEL_ACCOUNT_NOT_SHAREABLE`. `list` shows `shared`, when the pool last gave the account to a teammate (`pool_last_used_at`), and until when a reported usage limit holds it back (`usage_limited_until`). See [Share accounts with the team](../models.md#share-accounts-with-the-team).

### Usage Examples

```bash
# Example 1: link a ChatGPT account to your user on a remote deployment
astrabox model-account login chatgpt --endpoint https://astrabox.example.com

# Example 2: sign in again to an account whose status is sign_in_required
astrabox model-account login chatgpt --account mact_0123456789abcdef0123456789abcdef

# Example 3: add an Anthropic API key, typed at the prompt
astrabox model-account add anthropic --label "Personal key"

# Example 4: replace an account's key from a password manager's output
op read "op://Private/Anthropic/credential" | astrabox model-account add anthropic --account mact_0123456789abcdef0123456789abcdef

# Example 5: list your accounts
astrabox model-account list

# Example 6: machine-readable list
astrabox model-account list --output json

# Example 7: share a ChatGPT account with your team's pool, then stop sharing it
astrabox model-account share mact_0123456789abcdef0123456789abcdef
astrabox model-account unshare mact_0123456789abcdef0123456789abcdef
```

### Output

`login` prints the linked account and `list` prints every linked account, with the columns `LABEL`, `VENDOR`, `EMAIL`, `STATUS`, `IS_DEFAULT`, `SHARED`, `USAGE_LIMITED_UNTIL`, `POOL_LAST_USED_AT` and `ACCOUNT_ID`. `STATUS` is `active`, or `sign_in_required` once OpenAI refused to renew the account's access token for good. A declined sign-in exits with code 5 and the deployment's `MODEL_ACCOUNT_AUTHORIZATION_DECLINED`.

---

## `astrabox assistant`

`astrabox assistant` reads and changes one of your [Assistants](../assistants.md): its model, its Agent program's configuration, the credentials its runtime asks you for, and its workspace. Each command sends the request the Assistant's management page sends for the same action, so the console shows what the command changed. Only the Assistant's owner can use them.

`astrabox.yaml` does not declare Assistants: an Assistant belongs to its owner and holds write-only credentials. `diff`, `apply` and `destroy` refuse an `assistants` key and name this command.

### Usage

```bash
astrabox assistant show <assistant> [options]
astrabox assistant set <assistant> [--model <model> | --inherit-model] [--engine-option <key>=<json>]... [options]
astrabox assistant secret list <assistant> [options]
astrabox assistant secret set <assistant> <key> [--from-file <path>] [options]
astrabox assistant hibernate <assistant> [options]
astrabox assistant wake <assistant> [options]
```

### Parameter Description

| Option | Description | Default |
| :--- | :--- | :--- |
| `<assistant>` | The Assistant's ID, or its display name. `astrabox get assistants` lists yours. A display name that several of your Assistants share exits with code 5 and lists their IDs. | Required |
| `--model` | The model the Assistant uses, a model name its RuntimeProfile's model connection offers (`set` only). It is stored as `model_config_override.model_name`. | Unchanged |
| `--inherit-model` | Remove the Assistant's own model, so that it uses the model the [Assistant defaults](../assistants.md#defaults) name (`set` only). | Unchanged |
| `--engine-option` | `KEY=JSON`: replace the Agent program's configuration block `KEY` in `engine_options` with the JSON value, keeping the other blocks; `null` removes the block (`set` only). Repeatable. The keys and fields are the program's own, those its **Skills, plugins and configuration** card on the management page shows. | Unchanged |
| `<key>` | The credential's key, as `secret list` shows it (`secret set` only). | Required |
| `--from-file` | Read the credential from this file (`secret set` only). | Terminal or standard input |
| `--endpoint` | Deployment base URL. | `ASTRABOX_ENDPOINT`, then `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT` |
| `--token` | Bearer token. | `ASTRABOX_TOKEN`, then OAuth client credentials |
| `--output`, `-o` | Output format: `table` or `json`. | `table` |

### Change the model and reasoning effort

`set` sends only the fields you name. The deployment checks every value against the Assistant's Agent program before it stores it. A dsh-superagent Assistant takes its reasoning effort in the native `reasoningEffort` field of its `default_model` block ([dsh-superagent](../assistants.md#dsh-superagent)):

```bash
astrabox assistant set <assistant> --model <model-name> \
  --engine-option 'default_model={"reasoningEffort": "xhigh"}'
astrabox assistant show <assistant>
```

Saving a change starts a refresh of a `READY` workspace in its current sandbox, which keeps its files and the runtime's history; a dsh-superagent runtime restarts its harness there to read a changed model or configuration. A workspace that is not running reads the change when it next starts. See [When a change takes effect](../assistants.md#when-a-change-takes-effect) for Hermes.

### Set a credential

`secret list` shows the credentials the Assistant's runtime declares, such as dsh-superagent's `github_token`, and whether each is set. `secret set` reads the value from a prompt that does not echo it, from standard input when that is not a terminal, or from `--from-file`, and stores it without surrounding whitespace. The value never appears on the command line or in any output: the deployment keeps it in its secret store and reports only `configured`, when it was last set (`updated_at`), whether the deployment provides a shared value (`deployment_default`) and whether the runtime needs one to start (`required`). Setting it again replaces it, and a `READY` workspace is prepared again with it.

The model connection's own credential is not an Assistant setting. It belongs to the Assistant's RuntimeProfile, which an administrator configures, or, for a model connection that spends your own model account, to [`astrabox model-account`](#astrabox-model-account).

### Bind an existing Credential Vault

Platform administrators can read and replace the ordered Vault list for an Assistant ID, including an Assistant owned by another user. Find Vault IDs with `astrabox get vaults`. Supply `--vault-ids` with no IDs to clear the list.

```bash
astrabox assistant vaults show <assistant-id> -o json
astrabox assistant vaults set <assistant-id> --vault-ids <vault-id> -o json
```

### Pause and resume the workspace

`hibernate` is the management page's **Pause workspace**: the deployment saves the Agent program's native state in its database and releases the sandbox. It exits with code 1, and prints the deployment's answer, when it could not confirm both; run it again. `wake` is **Resume workspace**: the deployment restores the saved state into a new sandbox. `wake` returns once the deployment accepts the request; follow `workspace_state` with `show` until it is `READY`. An answer with `retryable: true` means an earlier sandbox is not yet confirmed gone; run `wake` again. See [Pause and resume the workspace](../assistants.md#pause-and-resume-the-workspace) for what is restored.

| `workspace_state` | Meaning |
| :--- | :--- |
| `NOT_MATERIALIZED` | The Assistant has no workspace yet. |
| `MATERIALIZING` | A sandbox is being prepared for the workspace. |
| `READY` | The workspace runs in `current_sandbox_id`. |
| `HIBERNATING` | With a `current_sandbox_id`, the state is being saved before that sandbox is released; without one, the workspace is paused. |
| `RECOVERY_REQUIRED` | The workspace needs attention: the deployment has not confirmed that `current_sandbox_id` was destroyed, or the workspace was destroyed. `wake` destroys that sandbox first, then builds a new one. |

A start that failed is reported by `show` as `workspace_action`, an action only the owner can take, such as setting a credential, or as `workspace_error`.

### Usage Examples

```bash
# Example 1: read the Assistant's configuration and workspace state
astrabox assistant show "Model evaluation"

# Example 2: switch the model and the reasoning effort
astrabox assistant set asst_0123 --model deepseek-v4-pro \
  --engine-option 'default_model={"reasoningEffort": "high"}'

# Example 3: go back to the model the Assistant defaults name, and DSH's own default effort
astrabox assistant set asst_0123 --inherit-model --engine-option default_model=null

# Example 4: list the credentials the runtime asks for
astrabox assistant secret list asst_0123

# Example 5: set the GitHub agent account token from a password manager
op read "op://Private/GitHub bot/token" | astrabox assistant secret set asst_0123 github_token

# Example 6: pause the workspace, resume it, and check its state
astrabox assistant hibernate asst_0123
astrabox assistant wake asst_0123
astrabox assistant show asst_0123 --output json
```

### Output

`show` and `set` print one `FIELD`/`VALUE` row for each of the Assistant's ID, name, Agent program, RuntimeProfile, `model_config_override`, each `engine_options` block, and, for `show`, the workspace's state and sandbox; nested values print as JSON. `--output json` prints the whole record. `secret list` and `secret set` print `KEY`, `CONFIGURED`, `DEPLOYMENT_DEFAULT`, `REQUIRED`, `UPDATED_AT` and `LABEL`. `hibernate` and `wake` print the deployment's answer.

---

## `astrabox vault`

`astrabox vault` administers organization Credential Vaults and their write-only credentials. All routes live under `/api/v1/admin/vaults` and require platform administration access.

Secret payloads for `vault credential create` and `vault credential update` are read only from `-f <path>` or `-f -` (stdin), never from positional arguments or flags; CLI output and error messages report only metadata and never echo secrets.

### Usage

```bash
astrabox vault list [options]
astrabox vault get <vault_id> [options]
astrabox vault create <display_name> [--metadata-file <path>] [options]
astrabox vault archive <vault_id> [options]
astrabox vault delete <vault_id> --yes [options]
astrabox vault bindings <vault_id> [options]

astrabox vault credential list <vault_id> [options]
astrabox vault credential create <vault_id> -f <path|-> [--display-name <name>] [options]
astrabox vault credential update <vault_id> <credential_id> [-f <path|->] [--display-name <name>] [options]
astrabox vault credential archive <vault_id> <credential_id> [options]
astrabox vault credential delete <vault_id> <credential_id> --yes [options]
```

### Usage Examples

```bash
# Create a Vault and add a write-only credential from stdin
astrabox vault create "GitHub automation" -o json
astrabox vault credential create <vault-id> -f - --display-name "GitHub PAT" <<'EOF'
type: http_basic
url: https://github.com/owner/repo.git
username: x-access-token
password: ghp_example_secret_token
EOF

# Bind the Vault to an Agent or Assistant
astrabox agent vaults set <agent-id> --vault-ids <vault-id>
astrabox vault bindings <vault-id>
```

---

## Group prompts and message attachments

`astrabox deployment preview-prompt` renders an `agent_decided` prompt locally.
With no arguments it shows the default. A deployment ID reads the saved
configuration. Previewing never contacts the group or updates a binding.

```bash
astrabox schema deployment -o json
astrabox deployment get "$DEPLOYMENT" --agent "$AGENT" -o json
astrabox deployment preview-prompt --mentioned --with-history
astrabox deployment preview-prompt "$DEPLOYMENT" --agent "$AGENT" --message "Resolved, no reply needed."
astrabox deployment preview-prompt --channel-prompt-template-file prompt.txt --validate-only
astrabox deployment preview-prompt --from-file group.json --participant Sam --mentioned -o json
astrabox deployment update "$DEPLOYMENT" --agent "$AGENT" --from-file group.json
astrabox deployment update "$DEPLOYMENT" --agent "$AGENT" --reset-channel-prompt
astrabox deployment deliveries "$DEPLOYMENT" --agent "$AGENT" -o json
```

For a [one-time configuration update](../channels.md#group-message-template),
use the same JSON file for preview and update. For a new binding, use
`deployment create --attention-policy agent_decided` with the usual Agent and
scene options. Both create and update accept `--channel-prompt-template` for
inline text or `--channel-prompt-template-file` for UTF-8 text. A file path
of `-` reads stdin. The `channel_prompt_template` key also works with
`astrabox diff` and `astrabox apply`.

Use `--timestamp` to change the example time. `--history-file` reads a JSON
array of messages containing `participant`, `timestamp` and `content`.
`--validate-only` omits the message and template from the output and exits
with code 2 for an invalid template. Delivery logs show `recall_timestamp`
for messages the channel reported as withdrawn.

```bash
astrabox session send "$SESSION" "Compare these" --attach chart.png --attach report.pdf --client-message-id "$MESSAGE_ID"
astrabox run "$AGENT" "Check these figures" --attach metrics.csv
```

Repeat `--attach` in the order the Agent should receive files. Text is optional
when files are present. The CLI uploads each file, up to 10 of 25 MiB each,
then sends the message. Only base names leave your machine. The Agent finds
every file in its workspace under `uploads/<input-id>/`. A file the engine
reads natively, such as an image for Claude Code, also arrives inside the
message. See [Attach files](../sessions.md#attach-files).
Reuse the same client message ID when retrying the same
`session send` input. `astrabox session attachment <session_id> <attachment_id>`
downloads a file a message sent; the IDs are in the message's
`metadata.attachments`.

## Common Options

### --help View Help

All commands support the `--help` option:

```bash
# View help for a specific command
astrabox apply --help
astrabox run --help

# View the list of all commands
astrabox --help
```

### Connection options

Commands that talk to a deployment accept the same connection options:

| Option | Description |
| :--- | :--- |
| `--endpoint` | Deployment base URL. |
| `--token` | Bearer token for this invocation. |
| `--output`, `-o` | `table` for people or `json` for scripts. |

The endpoint is resolved in this order:

1. `--endpoint`
2. `ASTRABOX_ENDPOINT`
3. `http://127.0.0.1:$ASTRABOX_SERVER_HOST_PORT`, with port `8088` when the variable is unset

A server started directly with `astrabox serve` uses port `8000` by default, so set `--endpoint http://127.0.0.1:8000` for that process.

### Authentication {#authentication}

A deployment in the default local identity mode accepts requests without a credential. When authentication is enabled, the CLI resolves credentials in this order:

1. `--token`
2. `ASTRABOX_TOKEN`
3. OAuth client credentials

For OAuth client credentials, set all three required variables:

```bash
export ASTRABOX_CLIENT_ID=<client-id>
export ASTRABOX_CLIENT_SECRET=<client-secret>
export ASTRABOX_TOKEN_URL=https://identity.example.com/oauth/token
export ASTRABOX_SCOPE=astrabox:admin  # Optional
astrabox get agents
```

A partial OAuth configuration fails with exit code 2 and names the missing variables. `ASTRABOX_SCOPE` is sent only when set.

`apply`, `diff`, and `destroy` use administration APIs, so an OAuth client for those commands needs the `astrabox:admin` scope. See [API authentication](../api-authentication.md) for the scope and token rules.

### Output formats and exit codes

Resource, Agent, and status commands accept human-readable default output and machine-readable JSON output; the default rendering depends on the command. Under `--output json`, failures are JSON as well as successes.

`astrabox logs` is the exception: logs are the payload, so it prints raw Compose logs in either output mode. `astrabox mcp serve` writes MCP protocol messages to stdout.

| Code | Meaning |
| :--- | :--- |
| `0` | Success. |
| `1` | The deployment rejected the request, a resource is absent, or an Agent run reported an error. |
| `2` | Invalid command usage or an unreadable/invalid document. |
| `3` | Authentication or authorization failed. |
| `4` | The endpoint, token endpoint, Session stream, or readiness deadline could not be reached. |
| `5` | The command cannot proceed without guessing, such as an ambiguous name or stale Agent version. |

When an API request fails, JSON output retains the deployment's registered error code in the `code` field.

---

## Platform Service Commands

In addition to resource commands, AstraBox CLI provides local deployment, MCP integration, and operator commands.

### `astrabox up`

Starts the maintained Compose deployment from an AstraBox source checkout and, by default, waits until it is ready.

```bash
# Start the deployment
astrabox up

# Rebuild service images before starting
astrabox up --build

# Change the readiness deadline
astrabox up --wait-seconds 600

# Return after Compose starts the services
astrabox up --no-wait

# Return machine-readable startup information
astrabox up --output json
```

The preflight requires an AstraBox checkout, a working Docker CLI and daemon, and the maintained Compose files. The result reports the repository, Docker server version, endpoint, readiness result, and Agent sandbox image status. If the default Agent sandbox image is missing, build it with `make build-agent-image`. Set `ASTRABOX_AGENT_IMAGE` when the deployment uses a different Agent sandbox image.

### `astrabox down`

Stops the maintained Compose deployment from an AstraBox source checkout.

```bash
# Stop services and keep their volumes
astrabox down

# Stop services and delete the database and all named-volume state
astrabox down --volumes
```

`--volumes` is destructive. Without it, the named volumes remain for the next startup.

### `astrabox logs`

Reads logs from the maintained Compose deployment.

```bash
# Show the last 200 lines per service
astrabox logs

# Show one service
astrabox logs server

# Change the line count
astrabox logs server --tail 100

# Follow all services
astrabox logs --follow
```

The optional service names a Compose service, such as `server`, `postgres`, `redis`, `sandbox-edge`, or `sandbox-dns-edge`. Logs remain raw text even when `--output json` is present.

### `astrabox mcp serve`

Serves AstraBox administration operations as MCP tools over stdio.

```bash
astrabox mcp serve

astrabox mcp serve \
  --endpoint https://astrabox.example.com
```

The server uses line-delimited JSON-RPC on stdin/stdout and exposes these tools:

| Tool | Operation |
| :--- | :--- |
| `astrabox_schema` | Read an Agent or RuntimeProfile authoring schema. |
| `astrabox_get` | List one resource collection. |
| `astrabox_export` | Export RuntimeProfiles and Agents as an `astrabox.yaml` document body. |
| `astrabox_diff` | Preview a document without writing. |
| `astrabox_apply` | Create or update resources declared by a document. |
| `astrabox_status` | Probe deployment health and readiness. |
| `astrabox_run` | Start or continue a conversation and send one task. |
| `astrabox_answer` | Submit the pending interaction's structured `answer` and read the same response. |
| `astrabox_follow` | Read a response using its `session_id`, `response_id` and `after_seq`. |

Register it as a stdio MCP Server in the client. This command administers an AstraBox deployment; the deployment's own `/api/v1/mcp` endpoint lets clients [use the Agents already exposed through MCP](../agent-mcp.md).

### Operator commands

#### `astrabox serve`

Starts the AstraBox FastAPI application with Uvicorn. This is a direct server process, not the maintained Compose deployment.

```bash
astrabox serve
astrabox serve --host 0.0.0.0 --port 8000
astrabox serve --channel-file-max-bytes 52428800
astrabox serve --reload --log-level debug
```

| Option | Description | Default |
| :--- | :--- | :--- |
| `--host` | Bind address. | `ASTRABOX_HOST`, then `127.0.0.1` |
| `--port` | Bind port. | `ASTRABOX_PORT`, then `8000` |
| `--a2a-push-url` | Repeat for each approved HTTPS [callback URL](../a2a.md#a2a-push). | `ASTRABOX_A2A_PUSH_URLS`, then disabled |
| `--a2a-grpc-config` | TOML file for the TLS [gRPC listener](../a2a.md#a2a-grpc). | `ASTRABOX_A2A_GRPC_CONFIG`, then disabled |
| `--channel-file-max-bytes` | Bytes per ordinary [channel file](../channels.md#images-and-files), including history. Range 1–262144000. | `ASTRABOX_CHANNEL_FILE_MAX_BYTES`, then `26214400` |
| `--reload` | Reload on code changes; development only. | Disabled |
| `--log-level` | Uvicorn log level. | `ASTRABOX_LOG_LEVEL`, then `info` |

When the bind address is not loopback and `ASTRABOX_WEB_IDENTITY` is `none`, the command refuses to start without authentication. Configure a supported identity mode, or explicitly set `ASTRABOX_ALLOW_UNAUTHENTICATED_BIND=1` only when the surrounding network already prevents unauthorized access to the deployment.

#### `astrabox verify-opensandbox-snapshots`

Creates a real sandbox, writes a marker, pauses it, resumes the same sandbox, reads the marker, and removes the test sandbox.

```bash
astrabox verify-opensandbox-snapshots

astrabox verify-opensandbox-snapshots \
  --image <agent-image> \
  --lifecycle-base-url http://127.0.0.1:8080 \
  --timeout-seconds 720 \
  --json-out snapshot-evidence.json
```

This operator command contacts a real OpenSandbox lifecycle service. `--image` uses `ASTRABOX_AGENT_IMAGE` when omitted, the timeout must be between 1 and 720 seconds, and `--json-out` writes non-secret evidence atomically.

---

## Common Workflows

### 📝 Complete Local Deployment Workflow

Suitable for starting AstraBox from a source checkout and then managing it through a file:

```bash
# 1️⃣ Install the package
make install

# 2️⃣ Build the Agent sandbox image
make build-agent-image

# 3️⃣ Start the maintained deployment
.venv/bin/astrabox up

# 4️⃣ Check readiness
.venv/bin/astrabox status

# 5️⃣ Create or export configuration
.venv/bin/astrabox init --from-deployment

# 6️⃣ Preview and apply changes
.venv/bin/astrabox diff -f astrabox.yaml
.venv/bin/astrabox apply -f astrabox.yaml

# 7️⃣ Send an Agent a task
.venv/bin/astrabox run <agent-name> "Check the deployment"
```

Connect a model service and create an Agent through the web console or `astrabox.yaml` before the final command.

### 🔄 Administer an Existing Remote Deployment

Suitable when AstraBox is already running on another host:

```bash
# 1️⃣ Set the deployment address and credential
export ASTRABOX_ENDPOINT=https://astrabox.example.com
export ASTRABOX_TOKEN=<access-token>

# 2️⃣ Check the deployment
astrabox status

# 3️⃣ Export its current configuration
astrabox init --from-deployment --file remote.astrabox.yaml

# 4️⃣ Review an edit
astrabox diff -f remote.astrabox.yaml

# 5️⃣ Apply it
astrabox apply -f remote.astrabox.yaml

# 6️⃣ Use an Agent
astrabox run <agent-name> "Report current repository status"
```

### 🔄 Quick Iteration Workflow

After editing `astrabox.yaml`:

```bash
# Method 1: preview, then apply
astrabox diff -f astrabox.yaml
astrabox apply -f astrabox.yaml

# Method 2: use apply's dry-run mode, then apply
astrabox apply -f astrabox.yaml --dry-run
astrabox apply -f astrabox.yaml
```

When another user has edited the same Agent, a stale-version conflict stops the update. Re-run `diff`, review the current state, and apply again.

### 🌍 Multiple Deployment Management

Use a separate file and endpoint for each deployment:

```bash
# Development deployment
astrabox diff -f development.astrabox.yaml \
  --endpoint https://dev.astrabox.example.com
astrabox apply -f development.astrabox.yaml \
  --endpoint https://dev.astrabox.example.com

# Production deployment
astrabox diff -f production.astrabox.yaml \
  --endpoint https://astrabox.example.com
astrabox apply -f production.astrabox.yaml \
  --endpoint https://astrabox.example.com
```

The file contains no target address, so the same declaration can also be checked against more than one deployment when that is the intended workflow.

---

## FAQ

### ❌ Configuration file not found

**Error message:**

```
astrabox.yaml: file does not exist
```

**Solution:**

```bash
# For new configuration
astrabox init

# For a deployment that already has RuntimeProfiles and Agents
astrabox init --from-deployment

# Or specify the existing file
astrabox diff --file path/to/astrabox.yaml
```

### ❌ Docker not running (Local Deployment)

**Error message:**

```
astrabox: Docker is installed but its daemon is not answering
```

**Solution:**

1. Start Docker Desktop or the Docker Engine service.
2. Confirm that `docker info` succeeds.
3. Run `astrabox up` again from an AstraBox source checkout.

The `up`, `down`, and `logs` commands require the source checkout because the maintained Compose definition lives there.

### ❌ Authentication not configured (Remote Deployment)

**Error message:**

```
astrabox: deployment refused the request with HTTP 401
```

**Solution:**

```bash
# Use a bearer token
export ASTRABOX_TOKEN=<access-token>

# Or configure OAuth client credentials
export ASTRABOX_CLIENT_ID=<client-id>
export ASTRABOX_CLIENT_SECRET=<client-secret>
export ASTRABOX_TOKEN_URL=https://identity.example.com/oauth/token
export ASTRABOX_SCOPE=astrabox:admin  # Optional
```

A partially configured OAuth client credential exits with code 2 and names every missing variable.

### ❌ Apply failed

Use the exit code and JSON error instead of matching message text:

```bash
astrabox apply -f astrabox.yaml --output json
```

Common causes:

1. The file is invalid YAML or has an unsupported document version.
2. A resource contains a key the deployment's authoring schema does not accept.
3. A RuntimeProfile omits a field required for its complete replacement.
4. Several Agents share one declared name, so matching is ambiguous.
5. An Agent changed after the CLI read it, so optimistic concurrency refused the stale update.

Run `astrabox diff -f astrabox.yaml` again after correcting the file or reviewing the latest resource state.

### 💡 Debugging Tips

```bash
# Check command syntax
astrabox apply --help

# Check whether the deployment is reachable and ready
astrabox status --output json

# Inspect the accepted resource fields
astrabox schema agent --output json
astrabox schema runtime_profile --output json

# Inspect complete stored documents
astrabox get agents --output json
astrabox get runtime_profiles --output json

# Read local service logs
astrabox logs server --tail 200
```

For local startup failures, `astrabox up` reports missing checkout files, Docker availability, readiness failure, and Agent sandbox image status separately.

### Complete Web-UI Parity & Operational Reference

Every user and admin resource exposed by the console is manageable directly through native CLI groups (`astrabox --help` or `astrabox <group> --help` lists all subcommands and options):

```bash
# Identity & health
astrabox whoami
astrabox system health
astrabox system logs --lines 100 --level ERROR

# Deployments, webhooks, channels & schedules
astrabox schema deployment --output json
astrabox get deployments
astrabox deployment providers
astrabox deployment create --agent <agent_id> --scene hmac --name github-hook --secret-file ./secret.txt
astrabox deployment create --agent <agent_id> --scene channel:generic_json --name custom-json --signed-requests --secret-file ./secret.txt
astrabox deployment fire-webhook <deployment_id> --payload-file ./event.json --secret-file ./secret.txt
astrabox deployment deliveries <deployment_id> --agent <agent_id>
astrabox deployment runs <deployment_id> --agent <agent_id>
astrabox schedule list

# Sessions, workspace files, terminal & sharing
astrabox session list
astrabox session send <session_id> "Check test failures"
astrabox session files list <session_id>
astrabox session exec <session_id> "pytest -q"
astrabox session share create <session_id> --allow-download

# Agents, Assistants, Connectors, Artifacts, MCP & Environments
astrabox agent list
astrabox assistant list
astrabox runtime-profile list
astrabox environment list
astrabox mcp-server list
astrabox mcp-token create --name automation --scope converse
astrabox connector list
astrabox artifact list
astrabox sandbox list

# Universal authenticated HTTP escape hatch
astrabox api GET /api/v1/admin/system/overview
```

* **Non-Compose deployment lifecycle**: `up`, `down`, and `logs` operate the maintained Compose deployment. Follow [Deploy AstraBox](../deploy.md) for Kubernetes or an existing OpenSandbox installation; all client commands (`status`, `get`, `apply`, `deployment`, `session`, etc.) work against any running deployment.

---

## Next Steps

- 📖 [Configuration Guide](./configuration.md) - Deep dive into the file structure and resource fields
- 🚀 [Quick Start](../quickstart.md) - Start AstraBox and create your first Agent
- 🛠️ [Deploy AstraBox](../deploy.md) - Configure and operate a self-hosted deployment
