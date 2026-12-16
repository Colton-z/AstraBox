# Defining an Agent

> Create a reusable Agent configuration for a self-hosted runtime.

An Agent runs an installed Agent program with a model, system prompt, extensions, and RuntimeProfile. Multiple Sessions can share one Agent. Saving an Agent does not interrupt work already in progress; AstraBox resolves the latest saved Agent and RuntimeProfile when it first prepares or rebuilds a Session runtime.

## Share an Agent

Click an Agent's name in the home catalog to open its detail page, then choose
**Copy link**. The stable `/agents/{agent_id}` link shows the Agent's introduction,
tags and model. A recipient signs in when required and returns to that Agent;
**Start conversation** creates their own new conversation with it. Opening or
reloading the link does not create a conversation. The link grants no additional
access, and disabled or inaccessible Agents show an unavailable page.

## Archive an Agent

Open the Agent in management and choose **Archive agent**. Archiving uses the
Agent deletion operation: it removes the Agent from business and management
lists, stops its triggers, and retires prepared capacity. Its definition stays
in the database as `DELETED`; conversation history remains readable. There
is no restore operation. Disabling an Agent is reversible and keeps it in
management.

## View and export Agent conversations

Open **Console > Sessions** to see the conversations for every Agent you manage
as creator or assigned administrator. Managing three Agents includes all three
in this page. Select an Agent or date range to narrow the list, then choose
**Export transcripts** to download the matching native transcripts together.
The server applies the same Agent permissions to the list, conversation detail,
and export; public use access alone does not grant access to other users' logs.
Instance-wide administration remains restricted to platform administrators.

## Core elements

You can think of an Agent as a "job description":

| Element | Description |
| --- | --- |
| **model** | The Agent's intelligence level |
| **system prompt** | The Agent's behavioral guidelines |
| **MCP servers** | External services the Agent can call |
| **Skills and Plugins** | Reusable procedures and packaged extensions the Agent can use |

The Agent executes tasks inside a Session. AstraBox keeps the Agent available, starts or reuses its sandbox, streams progress, and stores the Session outside the sandbox.

## Field reference

| Parameter | Type | Required | Description |
| --- | --- | --- | --- |
| `agent_id` | string | — | System-generated Agent ID. |
| `name` | string | Yes | The Agent name. |
| `description` | string | No | A description for the Agent. |
| `use_cases` | array | No | Short examples of work this Agent handles. |
| `display_meta` | object | No | `display_name`, `icon` and `tags`. Tags are searched and shown on the Agent's card on the home page, where clicking one filters by it: at most five, stored lower case with a leading `#` dropped and spaces turned into `-`. |
| `categories` | array | No | Ids of the categories the Agent is listed under on the home page, from those an administrator defines (`GET /api/v1/agent-categories`). An unknown id is refused. |
| `model` | string | Yes | The model identifier. See details below. |
| `system` | string | No | The system prompt. |
| `engine_options` | object | No | Advanced options defined by the Agent program selected through the RuntimeProfile. |
| `skills` | array | No | Skill sources loaded into the Session sandbox. |
| `mcp_servers` | object | No | MCP server configurations, keyed by server name. |
| `artifacts_enabled` | boolean | No | Whether the Agent's conversations receive the built-in `artifacts` tools. Omitted on create, it is `true`; see [Artifacts](artifacts.md#create-an-artifact). |
| `default_repo` | object | No | The source repository cloned for each new Session. |
| `packages` | array | No | Engine-native packages and the reviewed revisions to install. Each names a `kind` the RuntimeProfile's engine declares, such as `claude-plugin` for a Claude Code plugin repository. |
| `runtime_profile_name` | string | Yes | The RuntimeProfile that supplies the Agent program, sandbox, network policy, and model connection. |
| `exposure_mode` | string | No | Where the Agent is available: `chat_only`, `mcp_only`, or `both`. |
| `idle_hibernate_seconds` | integer | No | How long the Session runtime may remain idle before the RuntimeProfile's pause or removal behavior applies. |
| `prepared_capacity` | integer | No | How many new conversations can start at the same moment on a prepared runtime, from 0 to 1000; 0 turns prewarming off. Omitted on create, it is 1 where the deployment can prewarm and 0 where it cannot; see [Prewarming](#prewarming). |
| `enabled` | boolean | No | Whether the Agent can start new Sessions. Disabled Agents are hidden from the user-facing picker and retained in management. |
| `visibility` | string | — | Agent authorization mode: `public`, `private`, or `allowlist`. Managed through the Agent access endpoint. |
| `admins` | array | — | Accounts allowed to manage the Agent. Managed through the Agent access endpoint. |
| `allowed_user_ids` | array | — | Accounts allowed by `allowlist` authorization. Managed through the Agent access endpoint. |
| `version` | integer | — | The optimistic-concurrency revision. It starts at 1 and increments when a setting that affects the Agent runtime changes. |
| `state` | string | — | The Agent lifecycle state. |
| `created_at` | string | — | The creation timestamp in ISO 8601 format. |
| `updated_at` | string | — | When the Agent's settings, access or credential bindings last changed. Runtime state the platform keeps on the Agent does not move it, and saving unchanged settings does not either. |

### model

The `model` field specifies the model that the Agent uses. AstraBox passes this identifier to the model endpoint configured by the selected RuntimeProfile:

| Value | Description |
| --- | --- |
| The value configured by `ANTHROPIC_MODEL` | The model served by the bundled Anthropic-compatible route. |
| Any model ID served by the selected endpoint | A model exposed by an external LiteLLM gateway, OpenAI-compatible endpoint, or local model service. |

A self-hosted deployment is not limited to a fixed vendor catalog. See [Connect a model service](models.md) for endpoint and credential configuration.

### Native runtime JSON {#native-runtime-json}

Select the RuntimeProfile first: its engine declares which JSON blocks the Agent
can override. Each editor identifies the native target and its merge rules.
The platform validates block names, JSON object shape and platform-managed
keys, not a catalog of vendor options inside each block. The installed runtime
interprets those options; unknown fields follow that supplier's behavior.
The engine adapter passes configuration to that program's native files or API.
Assign credentials through the managed model connection and Credential Vault;
credential values are not runtime JSON overrides.

| Engine | `engine_options` block | Native target |
| --- | --- | --- |
| Claude Code | `sdk_options` | `ClaudeAgentOptions`; nested `settings` is serialized for CLI `--settings`. |
| Codex | `config` | `thread/start` and `thread/resume` configuration overrides. |
| Codex | `turn_start` | Each `turn/start` parameters object. |
| Pi | `settings` | The conversation's `~/.pi/agent/settings.json` root. |
| DeepSeek Harness | `session_create` | Native `session/create` request parameters, including `agentPreset`. |
| DeepSeek Harness | `select_model` | Native `session/selectModel` request parameters, such as `reasoningEffort`. |

Enter `{}` to supply an empty native object, or leave an editor blank to remove
that block. Runtime JSON and model-gateway
configuration serve different purposes; both remain available. The Model
field links to the configured LiteLLM management page when the deployment
provides one. Session identity, transport and assigned model credentials remain
platform-managed rather than arbitrary JSON overrides.

### Reasoning effort {#reasoning-effort}

Each Agent program chooses its reasoning effort in its own configuration. Set
it in the Agent's runtime JSON to keep one effort for every conversation, for
example while comparing models.

| Engine | Runtime JSON |
| --- | --- |
| Claude Code | `{"sdk_options": {"effort": "high"}}` |
| Codex | `{"config": {"model_reasoning_effort": "high"}}`, or `effort` in `turn_start` for each turn |
| Pi | `{"settings": {"defaultThinkingLevel": "high"}}` |
| DeepSeek Harness | `{"select_model": {"reasoningEffort": "high"}}` |

The levels a program offers for a gateway model come from the model connection
([Describe the model to the Agent programs](models.md#model-description)).
When the connection states no levels for a model, each program applies its own
default.

- **Pi** turns a level its model does not offer down to one it does.
- **DeepSeek Harness** refuses a `reasoningEffort` its model does not declare.
  The conversation fails with `AGENT_MODEL_SELECTION_REFUSED` and the harness's
  reason.

The effort applies to new conversations and to every reconnect of an existing
one.

### MCP servers, Skills, and Plugins

The selected Agent program supplies its own native tools, such as reading files, editing code, and running commands. AstraBox does not redefine those tools. Agent configuration adds MCP servers, Skills, and Plugins in the native formats supported by that program. In **Console > Agents**, open an Agent to select administrator-managed remote MCP servers and Skills, or add a Plugin repository directly to the Agent.

For more configurations, see [MCP servers, Skills, and Plugins](adding-tools.md).

### Connectors

The **Connectors** card on an Agent's management page offers work apps such as
Gmail or Notion to the Agent's callers. Each person who starts a conversation
with the Agent uses their own sign-in, which they connect on the
**Connections** page. When a person who has not connected the app asks for
it, the agent is told so and can show them a card to connect it. Conversations a channel, schedule or webhook
starts have no such person and are offered no connectors. A connector is an
MCP server named after the app, so it cannot share a name with one of the
Agent's own MCP servers. See [Connect work apps](assistants.md#connectors) for
how connectors work and how an administrator sets them up.

## Managing Agents

The web console covers the following common workflows. For programmatic management, see the [HTTP API](api.md).

### Create

Open **Console > Agents**, click **New agent**, then enter a name, RuntimeProfile, and model. The system prompt and every extension are optional. Click **Create** when the Agent has the capabilities it needs.

![Create an Agent in the AstraBox console](./img/agent-create-console-en.png)

#### Prewarming {#prewarming}

Prewarming prepares a runtime before the next Session needs it. The Agent
configuration, configured Skills and Plugins, and engine startup are completed
before the runtime is offered for use, so a new conversation claims a running
sandbox instead of starting one. The Agent's **Prewarm status** reports whether
prepared capacity is ready or preparation failed.

**Prepared capacity** (`prepared_capacity`) is how many new conversations can
start at the same moment without waiting, from 0 to 1000. A new Agent gets 1
wherever its sandbox service can run its pool of prepared sandboxes; for the
built-in OpenSandbox service that means `ASTRABOX_AGENT_PREWARM_REDIS_URL` is
set, which every bundled Compose deployment does. Elsewhere a new Agent gets 0,
and a capacity above 0 is refused when the Agent is saved, because nothing
could be prepared for it. The value is stored on the Agent when it is created
and the create form starts from it; changing the deployment later does not
change an existing Agent's value.

Each unit of capacity is one prepared runtime waiting for a conversation:
a whole idle sandbox when each conversation gets its own, or a seat (a started,
isolated engine) inside a sandbox when the Agent's conversations share one. A
shared sandbox is prepared with as many seats as its memory admits, and
AstraBox keeps enough idle sandboxes to hold the capacity in seats; the first
conversation that takes such a sandbox leaves its other seats to the next
conversations. When a conversation takes an idle sandbox, AstraBox prepares a
replacement within seconds. Once every unit is taken, further conversations
start their runtime first, which takes several seconds, until capacity
refills; the Agent's **Prepared capacity** card shows the last time that
happened. Set the value to the number of conversations you expect to start at
the same time. Changing it takes effect without discarding the units already
prepared.

Prepared capacity holds resources for as long as it is above 0 and the Agent
and its RuntimeProfile are enabled. What one unit costs on each deployment is in
[Plan capacity for prepared sandboxes](deploy.md#plan-capacity-for-prepared-sandboxes).
To turn prewarming off for one Agent, set **Prepared capacity** to 0 (in the
create form, or in **Runtime and availability** on its page), or send
`"prepared_capacity": 0` when creating or updating it.

#### Prewarm from Git or CI {#prewarm-webhooks}

A prewarm webhook does the same work as **Reprepare**. For example, configure
your sender to call it after a branch update or only after a build succeeds.
The sender chooses which events matter. The Agent can have a default repository,
Plugins, Skills, or none of these. Each request uses the saved configuration.
Pinned revisions stay pinned. Existing Sessions keep their sandboxes and files.

1. Enable the Agent, its RuntimeProfile and prewarming in this Environment. Set
   **Prepared capacity** above zero and save.
2. On the Agent's **Prepared capacity** card, select **Automatic prewarming**.
   Name the webhook for its sender and select **Create**. Save the URL and
   secret. Only Agent managers and platform administrators can manage webhooks.
3. Configure an HTTPS POST to that URL. Keep the secret in the sender's secret
   store. For a generic sender set the `X-Webhook-Secret` header or use
   `Authorization: Bearer <secret>`. You can also use the
   [timestamped AstraBox signature](webhooks.md#request-headers).
   [GitHub](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
   and [Gitea](https://docs.gitea.com/usage/repository/webhooks/) can send their
   native HMAC-SHA256 signatures when you fill in **Secret**.
   On [GitLab](https://docs.gitlab.com/user/project/integrations/webhooks/),
   use **Secret token** for `X-Gitlab-Token`.
4. Send a request and check **Automatic prewarming** for its receipt time.
   Check the Agent's prepared capacity for readiness or an error.

`POST /api/v1/prewarm-webhooks/{webhook_id}` accepts an empty body or up to
25 MiB. Only authentication uses the bytes. The endpoint never starts a
Session. Any valid delivery, including a sender's test or ping, can trigger
a real rebuild. Use a separate webhook for each sender so that you can
rotate or revoke credentials independently. Secrets are shown only at
creation and rotation. Rotation keeps the URL and invalidates the old secret.

HTTP 202 with `data.status` equal to `accepted` means the platform recorded a
rebuild request. Preparation runs asynchronously. Use the same
`Idempotency-Key` for a retry. Each webhook remembers the last 64 distinct
delivery IDs, returning `duplicate` for a repeat. Native Git delivery IDs
are recognized too. Without an ID each POST is a new request. A bad or
revoked credential returns 401. Disabled prewarming returns 409. A webhook
belongs to a single Agent and Environment. If you override
`ASTRABOX_AUTH_EXEMPT_PREFIXES`, include `/api/v1/prewarm-webhooks/` for
machine authentication and leave the Agent management paths protected.

If the callback URL starts with `http://` on an HTTPS site, check the reverse
proxy before sending a secret. Preserve the public `Host` and set
`X-Forwarded-Proto` at the trusted proxy. In the server container, set
[`FORWARDED_ALLOW_IPS`](https://uvicorn.dev/settings/#http) to the addresses
of trusted proxies as seen by the server. For a site under a subpath, set
[`ASTRABOX_PUBLIC_PATH_PREFIX`](deploy.md#publish-under-a-path) as well.

See [prewarm commands](cli/commands.md#agent-prewarm) for CLI setup and testing.

### Read

Open **Console > Agents** to list the Agents available to your account. Select an Agent to view its model, RuntimeProfile, and capabilities. If you are allowed to manage it, the page also shows editable configuration and authorization settings.

The list is in name order. Select a column header to order it by that column, and select it again to reverse the order; **Updated at** starts with the most recent change. Through the API, `GET /api/v1/agents?page=1` takes the same orders as `sort`: `name`, `model`, `runtime_profile_name` or `updated_at`, with a leading `-` for descending. A `next_cursor` continues only the order it was returned in.

### Update

Open the Agent, edit the relevant section, then click **Save** on that section. The console includes the current `version` so a concurrent edit produces a conflict instead of silently replacing another user's changes. Saving does not reconfigure a task already running; the latest settings are used when AstraBox first prepares or rebuilds a Session runtime.

To fetch Skills and Plugins again using the saved configuration, select
**Reprepare** in **Prewarm status**. Save or revert pending edits first. This
replaces prepared capacity that has not been claimed by a Session; existing
Sessions keep their running sandboxes. A repository pinned to a commit keeps
that commit until its configured revision changes.

When a preparation provider uses a Claude Plugin's installed MCP declarations
to defer connections that need the Session owner's credentials, AstraBox records
the exact checkout commit in the prepared sandbox, including for Plugins that
follow a branch. It verifies that checkout again at claim.

Local Plugins without a manifest take their name from the directory passed to
Claude Code. The prewarm check accepts text `_comment` and `_note` fields beside
`mcpServers`. It accepts `PreToolUse`, `PostToolUse`, and `PostToolUseFailure`
hooks during inventory inspection. `SessionStart` can run during SDK connection,
so the check retains the provider's Session-bound plan for Plugins that declare
it. The server log identifies the package, path, and reason when inspection is
unavailable.

### Delete

Delete is currently available through `DELETE /api/v1/agents/{agent_id}`. Deleting an Agent removes it from further use and starts releasing runtime resources it owns, including the box each of its conversations holds. Existing Session records and transcripts remain, but a Session cannot start or rebuild its runtime after the Agent it references has been deleted, and a new message to it is refused with `AGENT_DELETED`.

## Versioning

The Agent API uses optimistic concurrency control (OCC):

- The `version` starts from `1` upon creation.
- After a successful update to a runtime field, the `version` is automatically incremented by 1.
- An update may include the current `version`. If it does not match the server-side version, AstraBox returns **409** `AGENT_VERSION_CONFLICT`.
- An update without `version` is allowed, but a concurrent write detected while it is being applied still returns **409**.

This prevents concurrent modifications from overwriting each other.

### Handling 409

If your request fails because the version is outdated, you receive an error like this:

```json
{
  "code": "AGENT_VERSION_CONFLICT",
  "message": "agent version mismatch: supplied 1, stored 2",
  "data": null
}
```

To resolve the conflict:

1. `GET` the latest Agent to retrieve the current `version`
2. Re-apply your desired changes to the latest object data.
3. Use the new `version` to perform another `PUT`.

### Version history {#version-history}

AstraBox keeps the configuration of every version of an Agent. Each change that
moves `version` stores the resulting configuration with who made it, when, and
whether it was an edit or a restore, in the same database transaction as the
change itself. A save that changes nothing adds no version.

Anyone who can manage the Agent can read its history, in the console on the
Agent's page or through the API:

| Request | Answers |
|---|---|
| `GET /api/v1/agents/{agent_id}/versions` | The versions, newest first, each with the fields that differ from the version before it. `limit` sets the page size; pass a page's last version as `before` to read on. |
| `GET /api/v1/agents/{agent_id}/versions/{version}` | One version with the configuration it stored. |
| `GET /api/v1/agents/{agent_id}/versions/{version}/changes` | Each value that differs from the version before it, as `path`, `before` and `after`. `base` names another version to compare with instead. |
| `POST /api/v1/agents/{agent_id}/versions/{version}/restore` | Saves the Agent with that version's configuration. |

An Agent that existed before the server kept version history starts its history
at the configuration it had when the server was upgraded. That version's `operation` is `baseline`;
the versions before it were not kept.

A conversation keeps the version its sandbox was prepared from. When it
reconnects to that sandbox, after a server restart for example, AstraBox
launches the Agent program with that version's configuration, so the Plugins
and Skills it names are the ones the sandbox installed. A conversation that
gets a new sandbox, its first or one that replaces a lost sandbox, is prepared
from the current version.

#### Restore a version

Compare the version with the current one first: request its changes with `base`
set to the Agent's current `version`. Then restore it, naming the `version` you
compared against:

```bash
curl -X POST "$SERVICE_URL/api/v1/agents/$AGENT_ID/versions/4/restore" \
  -H "Authorization: Bearer $ASTRABOX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"version": 7}'
```

A restore is an ordinary update. It is validated like one, so a version that
names a RuntimeProfile or category that no longer exists is refused. It creates a
new version whose `restored_from_version` names the one it reapplied, and the
history keeps every version in between. If the Agent changed after you
compared, the request answers **409** `AGENT_VERSION_CONFLICT` and writes
nothing; compare again.

A restore writes the fields the Agent update endpoint accepts. Access settings,
Vault bindings, catalog selections and connectors are recorded in the history
and marked `"restorable": false` in a comparison, and a restore leaves them as
they are. Conversations, workspaces and sandbox files are separate data and are
not changed by a restore.

## Best practices

1. **Naming conventions** — Use the `team-purpose` format, such as `backend-code-review`, `frontend-test-gen`.
2. **Prompt refinement** — Specify the role, output format, and constraints in the `system` field.
3. **Apply the principle of least privilege** — Add only the MCP servers, Skills, Plugins, repositories, credentials, and network destinations required for the Agent's work.
4. **Help users find the Agent** — Give it a clear description, the categories it belongs under, and tags for the words people will search for.
5. **Use version checks for automated updates** — Include the version when a service edits an Agent so concurrent changes produce a conflict instead of replacing one another.

See [Multiagent orchestration](multi-agents.md) when the installed Agent
program should divide work among child runs.

## FAQ

**Q: How does an Agent's network policy interact with extensions and credentials?**

A: Use `networking.type: unrestricted` for open internet access. `limited` admits
the listed hosts plus destinations AstraBox can derive for the model, platform
callbacks, and Plugin repositories; remote Agent MCP servers are admitted only
when `allow_mcp_servers` is true. Hosts from the Agent's own Skills, Plugins
and MCP servers are admitted only when they are public or already listed; see
[What an Agent's own extensions may reach](adding-tools.md#what-extensions-may-reach).
Credential Vault assignments leave the RuntimeProfile record unchanged; their
binding hosts are added to the effective sandbox policy.

**Q: Does updating an Agent affect currently running Sessions?**

A: Saving does not interrupt work already executing. A Session keeps using its current runtime until AstraBox has to prepare or rebuild it; that preparation resolves the latest saved Agent and RuntimeProfile.

**Q: Can the MCP server, Skill, and Plugin lists be empty?**

A: Yes. The Agent program retains its native capabilities. Add extensions only when the Agent needs external services, reusable procedures, or packaged commands.

**Q: Is there a length limit for the `name` field?**

A: AstraBox does not impose a fixed length limit. Use a concise name that people can recognize in the console and integrations.

**Q: How do I restore an earlier Agent configuration?**

A: Open the Agent's version history, compare the version with the current one, and restore it. See [Version history](#version-history).

## Next steps

- [RuntimeProfile](runtime-profiles.md) — Configure where the Agent runs.
- [Start a Session](sessions.md) — Create a Session with an Agent.
- [MCP servers, Skills, and Plugins](adding-tools.md) — Configure extensions and credentials.
- [Multiagent orchestration](multi-agents.md) — Inspect and control delegated child runs.
