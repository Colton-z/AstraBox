# AstraBox CLI Overview

**AstraBox CLI** is a command-line tool designed for developers to simplify the deployment and management of **Agents**. Whether you are working with the maintained local deployment or a remote self-hosted deployment, the `astrabox` command provides the same developer experience.

## Key Advantages

- **Declarative configuration**: Manage RuntimeProfiles and Agents through a single `astrabox.yaml` file—clear, portable, and easy to version-control.
- **Local and remote access**: Use the same resource and Agent commands with the maintained local deployment or a remote self-hosted deployment.
- **One-command startup**: `astrabox up` checks the local prerequisites, starts the maintained Compose deployment, and waits until it is ready.
- **Scriptable output**: Resource, status, and Agent commands provide JSON output and stable exit codes for scripts and CI/CD pipelines.
- **MCP integration**: `astrabox mcp serve` makes the administration operations available as tools to an MCP client.

## Main Commands

The `astrabox` CLI provides commands to manage a deployment and its **Agents**:

### Resource and Agent Commands

| Command | Description |
| :--- | :--- |
| `astrabox init` | Create an `astrabox.yaml` file or export one from a deployment. |
| `astrabox schema` | Show the fields accepted for a RuntimeProfile, Agent, or Deployment trigger binding. |
| `astrabox get` | List deployment resources (`agents`, `assistants`, `deployments`, `schedules`, `sessions`, `artifacts`, `connectors`, `environments`, `mcp-servers`, `mcp-tokens`, `model-accounts`, `runtime_profiles`, `sandboxes`, `vaults`, `channel-providers`, `agent-categories`, `agent-tags`). |
| `astrabox diff` | Preview the changes declared in `astrabox.yaml`. |
| `astrabox apply` | Create or update the RuntimeProfiles, Agents, and Deployments declared in `astrabox.yaml`. |
| `astrabox destroy` | Delete the Deployments and Agents declared in `astrabox.yaml`. |
| `astrabox agent` | Manage Agents, revisions, prewarming, categories, access policies, extensions, connectors, and Vault bindings. `astrabox agent task` delegates work to an Agent and continues any of your conversations with it over A2A. |
| `astrabox deployment` | Manage webhooks, channel bindings, schedules, runs, inbound deliveries, and participant account links. |
| `astrabox schedule` | Manage your personal scheduled tasks (`/api/v1/me/schedules`). |
| `astrabox session` | Manage Sessions, workspace files, terminal commands, share links, and admin diagnostics. |
| `astrabox status` | View the deployment's health, readiness, and endpoint. |
| `astrabox whoami` | Inspect the signed-in user and auth session details. |
| `astrabox model-account` | Link a ChatGPT account or add an Anthropic API key, update/delete accounts, inspect models, or manage team-pool sharing. |
| `astrabox assistant` | Create and manage Assistants, workspaces, extensions, connectors, secrets, and organization defaults. |
| `astrabox runtime-profile` | Manage RuntimeProfile presets and inspect provider models (admin). |
| `astrabox environment` | Inspect or update AstraBox Environments. |
| `astrabox mcp-server` | Manage global MCP server entries (admin). |
| `astrabox mcp-token` | Manage personal `/api/v1/mcp` bearer tokens. |
| `astrabox connector` | Configure, verify, publish, and authorize OAuth connectors. |
| `astrabox artifact` | Inspect, update, delete, version-restore, and share Artifacts. |
| `astrabox sandbox` | Inspect sandboxes, security posture, diagnostics, quotas, and idle policies (admin). |
| `astrabox system` | Inspect system overview, process health, errors, server logs, and integrations. |
| `astrabox api` | Send an authenticated HTTP request to any AstraBox endpoint. |
| `astrabox vault` | Manage Credential Vaults and write-only credentials. |

### Deployment and Integration Commands

| Command | Description |
| :--- | :--- |
| `astrabox up` | Start the maintained local deployment and wait until it is ready. |
| `astrabox down` | Stop the maintained local deployment. |
| `astrabox logs` | Read logs from the maintained local deployment. |
| `astrabox mcp serve` | Serve the administration operations as MCP tools over stdio. |

> Want detailed usage for each command? See [Command Reference](./commands.md).

## Three Ways to Use the CLI

**AstraBox CLI** works from a source checkout, as a client of a remote deployment, or as an MCP server for another application.

### 1. Local Deployment

Start and manage the maintained Compose deployment from an AstraBox source checkout.

- **Workflow**: `Source checkout` → `Build Agent sandbox image` → `Start Compose deployment` → `Configure and run Agents`
- **Requirements**: Docker, the source checkout, and the package installed by `make install`.

### 2. Remote Deployment

Point the client commands at any reachable AstraBox deployment.

- **Workflow**: `Installed AstraBox CLI` → `Remote HTTP or HTTPS endpoint` → `Configure and run Agents`
- **Requirements**: The deployment address and, when authentication is enabled, a bearer token or OAuth client credentials.

### 3. MCP Client

Run `astrabox mcp serve` as a stdio MCP server when another application needs to administer the deployment through tools instead of shell commands.

- **Workflow**: `MCP client` → `AstraBox administration tools` → `Local or remote deployment`
- **Benefits**: An AI assistant can inspect schemas, read resources, apply configuration, check status, and run an Agent without parsing terminal output.

## Configuration File (`astrabox.yaml`)

`astrabox.yaml` declares the RuntimeProfiles and Agents that should exist in an **AstraBox** deployment. Preview the changes with `astrabox diff`, then create or update the resources with `astrabox apply`.

```yaml
version: 1

runtime_profiles:
  - name: default
    engine_kind: <agent-program-id>
    endpoint_provider: <model-connection-id>
    enabled: true

agents:
  - name: researcher
    model: <model-name>
    runtime_profile_name: default
    system: |
      Research the requested topic and cite the sources you use.
    enabled: true
```

`engine_kind` is the configuration field that selects an installed Agent program. `endpoint_provider` selects the model-service connection. See [Configuration Reference](./configuration.md) for the file rules and use `astrabox schema runtime_profile` and `astrabox schema agent` for the fields available on a deployment.

## Quick Start

In just a few minutes, you can start AstraBox and use the CLI with your first **Agent**.

```bash
# 1. Install AstraBox and build the Agent sandbox image
make install
make build-agent-image

# 2. Start the maintained local deployment
.venv/bin/astrabox up

# 3. Check the deployment
.venv/bin/astrabox status

# 4. Export its current RuntimeProfiles and Agents
.venv/bin/astrabox init --from-deployment

# 5. Preview and apply edits to astrabox.yaml
.venv/bin/astrabox diff -f astrabox.yaml
.venv/bin/astrabox apply -f astrabox.yaml

# 6. Send a task to an Agent and wait for its result
.venv/bin/astrabox agent task start <agent-id> --message "Summarize this week's repository changes" --message-id first-task --wait
```

Connect a model service and create an Agent before the final command. Use the web console, or edit `astrabox.yaml` with fields shown by `astrabox schema`. `astrabox agent list` prints the Agent's ID.

### Explore More Features

```bash
# Read complete Agent documents as JSON
astrabox get agents --output json

# Continue a conversation, including one started in the console
astrabox agent task list <agent-id> --context-id <session-id> --page-size 1
astrabox agent task follow-up <agent-id> <task-id> --message "Continue the task" --message-id next-step

# Let an MCP client administer the deployment
astrabox mcp serve --endpoint https://astrabox.example.com
```

## RuntimeProfile Requirements

### ✅ Basic Requirements (All Modes)

- Python 3.12 or later
- The AstraBox package installed
- A reachable AstraBox deployment

### 🐍 Python Development RuntimeProfile

- From a source checkout, run `make install` to create `.venv` and install the CLI.
- From an installed package, run `astrabox` directly.

### 📜 Scripts and CI/CD

- Use `--output json` with resource, status, and Agent commands.
- Use the documented exit codes to distinguish usage, authentication, connection, and conflict failures.

### 🐳 Local Deployment

- Use an AstraBox source checkout with Docker running.
- Build the Agent sandbox image with `make build-agent-image` before an Agent starts for the first time.

### ☁️ Remote Deployment

- Set the deployment address and its authentication credentials:

  ```bash
  export ASTRABOX_ENDPOINT=https://astrabox.example.com
  export ASTRABOX_TOKEN=<access-token>
  astrabox status
  ```

- OAuth client credentials can be used instead of a bearer token. See [Command Reference](./commands.md#authentication).

## Next Steps

- 📖 [**Command Reference**](./commands.md): Dive into parameters and usage for each CLI command.
- ⚙️ [**Configuration Reference**](./configuration.md): Master the file rules and resource fields in `astrabox.yaml`.
- 🚀 [**Quick Start**](../quickstart.md): Follow the end-to-end tutorial to start AstraBox and create your first Agent.
