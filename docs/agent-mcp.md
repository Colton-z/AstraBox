# Use AstraBox Agents from an MCP client

AstraBox exposes the Agents an identity is authorized to use through one remote
MCP server. Connect it once, and an MCP client can start Agent work, continue
any of your conversations with an Agent, follow the result, respond when the
Agent asks for input, and stop active work. Its tools are A2A's task operations,
the same ones an Assistant uses to delegate to Agents.

| Item | Value |
|---|---|
| Transport | Streamable HTTP |
| Server URL | `<your AstraBox URL>/api/v1/mcp` |
| Authentication | An AstraBox MCP client key, an accepted identity-provider token, or local single-user mode |

Every compatible client connects to the same remote MCP server. Only the
client's configuration syntax and where it stores that configuration differ.

![How an MCP client reaches an AstraBox Agent](./img/agent-mcp.svg#inline)

## Connect a client

1. Open **Management console → MCP clients**.
2. Select **Issue key**, name the machine or client, and set the key scope.
3. Copy the generated MCP configuration before leaving the page. It already
   contains this deployment's server URL and the issued key.
4. Paste the block into the client's remote HTTP MCP configuration and check the
   connection in that client.

The secret is shown only once. Keep a configuration containing it in user scope
and outside version control. If the key is lost, revoke it and issue another.

## Key scope

| Scope | What it allows |
|---|---|
| **Read only** | Discover authorized Agents, list conversations and tasks, and read a task's status and result. |
| **Read and converse** | Read, start tasks, continue conversations, answer interactions, and cancel active work. |

An MCP client key carries the issuing user's identity and this additional scope.
AstraBox also runs the current Agent authorization check on every tool call, so
revoking a key or changing Agent access takes effect on the next request.

OIDC deployments can instead accept an access token from the configured
identity provider. JWT deployments accept a token that passes their configured
issuer, signature, audience, and expiry checks. Local single-user mode accepts a
local connection without an `Authorization` header.

## Run a task

The MCP client discovers the available operations and their inputs directly
from the server. A task normally follows this sequence:

1. `list_agent_peers` finds an Agent the current identity is authorized to use.
2. `start_agent_task` sends the first message in a new conversation and
   returns the task, its `context_id` and the conversation's `session_id`.
3. `get_agent_task` reads the task's state and result. Its `wait_seconds`
   waits up to 30 seconds for the task to finish or need a response.
4. At `TASK_STATE_INPUT_REQUIRED` or `TASK_STATE_AUTH_REQUIRED`, the client
   reads the pending interaction from the task and, once the user decides,
   sends it with `answer_agent_task`.
5. `send_agent_message` continues the conversation with a new message.

Every conversation you have with an Agent is available here, including one
started in the console: `list_agent_conversations` finds it by title, and
`list_agent_tasks` lists its messages as tasks. `cancel_agent_task` stops a
task's work. Each tool takes a stable `message_id` where it sends something,
so a retried call never sends twice. The `session_id` is AstraBox's
conversation ID, not an MCP transport session ID.

## Understand the connection

The endpoint is a stateless Streamable HTTP MCP server. The client handles MCP
initialization, protocol-version negotiation, tool discovery, and JSON-RPC
messages. `start_agent_task` and `send_agent_message` return after AstraBox
accepts the work so that a task can continue in the cloud independently of one
long-lived tool call.

Putting the server URL in a configuration file on a laptop does not make it a
local MCP server. The server remains remote; only its configuration is stored
locally.

## Related guides

- [Run a Session](sessions.md)
- [Agent-to-Agent communication](a2a.md)
- [Set up team login](team-login.md)
- [Configure MCP servers, Plugins, and Skills for an Agent](adding-tools.md)
