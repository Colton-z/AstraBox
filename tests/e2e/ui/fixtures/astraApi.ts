/**
 * Typed API helper for the AstraBox backend. The spec-facing surface is four
 * entry points — create, wait, turn, oracle — over the `/api/v1` contract
 * (agents → conversations → sessions → inputs, and the session's stream).
 *
 * Envelope: responses wrap payloads as `{ data: ... }`; `data()` unwraps and
 * fails loud on non-2xx with the body text in the error.
 */
import { randomUUID } from 'node:crypto';

import type { APIRequestContext } from '@playwright/test';

import { apiPath, parseTimeoutEnv } from './env';

export interface AgentRecord {
  agent_id: string;
  name: string;
  state?: string;
  [key: string]: unknown;
}

interface AgentAuthoringSchema {
  fields: Array<{ key: string; path?: string }>;
}

export interface AgentAccessPolicy {
  visibility: 'public' | 'private' | 'allowlist';
  admins: string[];
  allowed_user_ids: string[];
}

function agentAccessPolicy(config: Record<string, unknown>): AgentAccessPolicy {
  const rawVisibility = config.visibility == null ? 'private' : String(config.visibility);
  if (!['public', 'private', 'allowlist'].includes(rawVisibility)) {
    throw new Error(`invalid Agent visibility ${JSON.stringify(rawVisibility)}`);
  }
  const ids = (key: 'admins' | 'allowed_user_ids'): string[] => {
    const value = config[key];
    if (value == null) return [];
    if (
      !Array.isArray(value)
      || value.some((item) => typeof item !== 'string' || item.trim() === '')
    ) {
      throw new Error(`invalid Agent ${key}: expected non-empty user IDs`);
    }
    return value as string[];
  };
  return {
    visibility: rawVisibility as AgentAccessPolicy['visibility'],
    admins: ids('admins'),
    allowed_user_ids: ids('allowed_user_ids'),
  };
}

export interface AssistantRecord {
  assistant_id: string;
  display_name?: string;
  runtime_profile_name?: string;
  engine_kind?: string;
  [key: string]: unknown;
}

/**
 * What the workspace lifecycle endpoints answer with. Wake is asynchronous —
 * it returns MATERIALIZING with the bootstrap session that is driving it, and
 * the caller polls by waking again. Hibernate persists the workspace through
 * the storage seam and releases its old sandbox; wake materializes a new one.
 */
export interface WorkspaceState {
  assistant_id: string;
  state?: string;
  current_sandbox_id?: string | null;
  provisioning_session_id?: string | null;
  engine_kind?: string | null;
  hibernated?: boolean;
  released?: boolean;
  previous_sandbox_id?: string | null;
  sandbox_id?: string | null;
  hibernated_at?: string | null;
  recovery_pending_sandbox_id?: string | null;
  retryable?: boolean;
  [key: string]: unknown;
}

/** A response the runtime produced, as the session's reader recorded it. */
export interface ResponseRecord {
  response_id: string;
  /** `input`, or `engine` for one the runtime started itself. */
  origin?: string | null;
  /** `running`, `waiting` (paused at an interaction) or `ended`. */
  status?: string | null;
  /** `completed`, `failed` or `cancelled` once ended. */
  outcome?: string | null;
  native_reason?: string | null;
  error?: Record<string, unknown> | null;
  started_at?: string | null;
  ended_at?: string | null;
}

/** An input the platform still holds: accepted, not yet taken by the runtime. */
export interface HeldInput {
  input_id: string;
  client_message_id?: string | null;
  content?: string | null;
  state?: string | null;
  created_at?: string | null;
}

/**
 * One session as `GET /sessions` and `GET /sessions/{id}` answer
 * (`SessionRecord` in `astrabox/api/routes/sessions.py`). No index signature:
 * a field the platform does not record fails to compile instead of reading as
 * `undefined` at run time.
 *
 * On the detail, `state` folds in what the runtime is doing: `READY` means the
 * session is up with nothing running, nothing waiting on its owner and no
 * input the platform still holds; `PROCESSING` and `WAITING_INPUT` say which
 * of those it is.
 */
export interface SessionRecord {
  session_id: string;
  agent_state?: string | null;
  agent_name?: string | null;
  user_id?: string | null;
  /** CREATING / READY / PROCESSING / WAITING_INPUT / TERMINATED / DELETED. */
  state?: string | null;
  /** `idle`, `working`, `waiting` or `background`, as the runtime last reported. */
  runtime_status?: string | null;
  // Permission mode the conversation runs under. Community conversations are
  // created with `bypassPermissions` (POST /conversations hardcodes it) — switch
  // with setPermissionMode(), or pass permission_mode per input via streamPrompt.
  permission_mode?: string | null;
  model_name?: string | null;
  sandbox_id?: string | null;
  terminal_cwd?: string | null;
  title?: string | null;
  source_type?: string | null;
  // Agent-conversation fields: the session IS an agent's conversation.
  agent_id?: string | null;
  assistant_id?: string | null;
  deployment_name?: string | null;
  session_kind?: string | null;
  engine_kind?: string | null;
  expires_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  /** When the conversation last gained a reply, and when its owner last read it. */
  last_output_at?: string | null;
  read_at?: string | null;
  runtime_unavailable?: boolean | null;
  engine_available?: boolean | null;
  last_error?: string | null;
  startup_progress?: string | null;
  recovery_reason?: string | null;
  workspace_panels?: Record<string, boolean> | null;
  engine_capabilities?: {
    permission_modes?: string[];
    [key: string]: unknown;
  } | null;
  pending_interaction?: PendingInteraction | null;
  slash_commands?: unknown[] | null;
  slash_command_details?: Array<Record<string, unknown>> | null;
  /** Detail only: the responses still running or paused. */
  current_responses?: ResponseRecord[] | null;
  /** Detail only: the last response that ended. */
  last_response?: ResponseRecord | null;
  /** Detail only: inputs the platform still holds. */
  held_inputs?: HeldInput[] | null;
  /** Work the runtime keeps running in its box, each stoppable on its own. */
  background_tasks?: Array<{ task_id: string; kind: string; description: string; child_run_id?: string | null }> | null;
  /** Detail only: the output position to follow the session's stream from. */
  output_seq?: number | null;
}

/** Operator-only session detail. Native runtime coordinates never belong to getSession(). */
export interface AdminSessionRecord extends SessionRecord {
  engine_session_key?: string | null;
  runtime_identity?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export interface SessionCreated {
  session_id: string;
  agent_id?: string;
  deployment_name?: string;
  [key: string]: unknown;
}

/**
 * What history records about one message (`session_runtime/ui_message.py`).
 * A user message carries its input's facts; an assistant message its
 * response's facts, folded from the metadata of the response's `start` and
 * `finish` parts.
 */
export interface MessageMetadata {
  // An input's facts.
  input_id?: string | null;
  created_at?: string | null;
  /** `pending`, `delivered`, `admitted` or `failed`. */
  state?: string | null;
  author_user_id?: string | null;
  source?: string | null;
  failure?: {
    code?: string;
    message?: string;
    status_code?: number;
    user_action?: Record<string, unknown> | null;
  } | null;
  /** The files the message carried; `sent_inline` when the store keeps the bytes too. */
  attachments?: Array<{
    attachment_id: string;
    kind: 'image' | 'file';
    name: string;
    media_type: string;
    size: number;
    path: string;
    sent_inline: boolean;
  }>;
  // A response's facts.
  response_id?: string | null;
  /** The inputs the response answers; empty for one the runtime started itself. */
  input_ids?: string[] | null;
  /** `input`, or `engine` for a response nobody's message asked for. */
  origin?: string | null;
  /** `running`, `waiting` (paused at an interaction) or `ended`. */
  status?: string | null;
  /** `completed`, `failed` or `cancelled` once ended. */
  outcome?: string | null;
  native_reason?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  error?: Record<string, unknown> | null;
  /** A history-block detail read: the header it reopens. */
  history_block_id?: string | null;
  [key: string]: unknown;
}

/**
 * One message of a session's history: an AI SDK UI message. A user message is
 * one accepted input — its id is the input's `client_message_id`. An assistant
 * message is one response — its id is the response id. No index signature: a
 * field history does not carry (`blocks`, `content`, `message_id`, `turn_id`)
 * fails to compile instead of reading as `undefined`.
 */
export interface MessageRecord {
  id: string;
  role: 'user' | 'assistant' | 'system' | string;
  parts: Array<Record<string, unknown>>;
  metadata?: MessageMetadata;
}

/**
 * One page of history, oldest first. The first page also carries `output_seq`
 * (the position its parts were read through, which the stream continues from)
 * and the interaction waiting on the owner.
 */
export interface MessagePage {
  messages: MessageRecord[];
  has_more?: boolean;
  before?: string | null;
  output_seq?: number | null;
  pending_interaction?: PendingInteraction | null;
  [key: string]: unknown;
}

/**
 * The page the console reads, with each ended response's work folded behind
 * `data-process-block` parts.
 *
 * `next_cursor` is the opaque token the next page is asked for with, and it
 * pins that page to the output position this one was read at.
 */
export interface HistoryBlockPage extends MessagePage {
  next_cursor?: string | null;
  block_count?: number;
  paging_mode?: string;
}

export interface ChildRunRecord {
  child_run_id: string;
  parent_child_run_id?: string | null;
  engine_kind: string;
  depth: number;
  engine_event: string;
  engine_status?: string | null;
  engine_reason?: string | null;
  closed: boolean;
  active: boolean;
  operations: string[];
  description?: string | null;
  task_type?: string | null;
  last_tool_name?: string | null;
  summary?: string | null;
  usage?: Record<string, unknown> | null;
}

export interface ChildRunPage {
  session_id: string;
  child_runs: ChildRunRecord[];
}

export interface ChildRunMessagePage {
  session_id: string;
  child_run_id: string;
  messages: Array<{
    role: string;
    content: Array<Record<string, unknown>>;
    message_id?: string;
  }>;
}

/** Permission modes are engine-owned names carried verbatim by the platform. */
export type PermissionMode = string;

/** The session's pending tool/permission interaction (session.pending_interaction). */
export interface PendingInteraction {
  interaction_id: string;
  kind?: string;
  /** The response the interaction pauses. */
  response_id?: string;
  tool_name?: string;
  tool_call_id?: string;
  permission_suggestions?: Array<Record<string, unknown>>;
  [key: string]: unknown;
}

/** Result of POST /sessions/{id}/interactions/{interaction_id}/answer. */
export interface InteractionAnswerResult {
  session_id: string;
  interaction_id: string;
  answered: boolean;
  [key: string]: unknown;
}

/** Result of POST /sessions/{id}/inputs: the session accepted the message. */
export interface InputReceipt {
  session_id: string;
  input_id: string;
  client_message_id: string;
  accepted_at: string;
  state: string;
  /** The same `client_message_id` was accepted before; this receipt describes that input. */
  duplicate: boolean;
}

/** Result of reclaiming a conversation's compute without ending the conversation. */
export interface SandboxReclaimResult {
  session_id: string;
  sandbox_id?: string | null;
  status: string;
  killed?: boolean;
  [key: string]: unknown;
}

/** Result of POST /sessions/{id}/permission-mode. */
export interface PermissionModeResult {
  session_id: string;
  permission_mode: string;
  applied: boolean;
  [key: string]: unknown;
}

/** Outcome of GET /sessions/{id}/stream?after_seq= (the output after a position, through one response's end). */
export interface ResumeStreamResult {
  status: number;
  replayed: boolean;
  /** Frame `type` values in arrival order. */
  frameTypes: string[];
  /** Concatenated text-delta payloads. */
  text: string;
  /** errorText of the first `error` frame, if any. */
  errorText: string | null;
  /** Raw SSE body (empty on 204). */
  raw: string;
}

/** One response read off the session's stream: the one answering the input sent. */
export interface TurnResult {
  /** The input the response answers. */
  inputId: string;
  /** Concatenated text-delta payloads. */
  text: string;
  /** Frame `type` values in arrival order (for shape assertions). */
  frameTypes: string[];
  /** errorText of the first `error` frame, if any. */
  errorText: string | null;
  /** `toolName` of each `tool-input-start` frame, in arrival order. */
  toolNames: string[];
  /**
   * Wall-clock ms from the send to the response's end. NOTE:
   * APIRequestContext buffers the SSE body, so per-frame timing is not
   * observable here — latency-shape assertions belong in UI specs, on the
   * status-pill `data-pulse` transition.
   */
  totalMs: number;
  /** The response's frames as the SSE the stream carried them in. */
  raw: string;
}

/** A message's prose: its text parts, excluding tool results and reasoning. */
export function messageText(message: MessageRecord): string {
  return (message.parts || [])
    .filter((part) => part.type === 'text' && typeof part.text === 'string')
    .map((part) => String(part.text))
    .join('');
}

/** A tool call a message carries: one AI SDK tool part. */
export interface ToolCallPart {
  toolCallId: string;
  /** The engine's own name for the tool. */
  toolName: string;
  /** The AI SDK tool state: `input-available`, `approval-requested`, `output-available`, `output-error`, … */
  state: string;
  input?: unknown;
  output?: unknown;
  errorText?: string;
}

/** The tool calls a message carries, in order. */
export function messageToolCalls(message: MessageRecord): ToolCallPart[] {
  return (message.parts || [])
    .filter((part) => part.type === 'dynamic-tool' || String(part.type || '').startsWith('tool-'))
    .map((part) => ({
      toolCallId: String(part.toolCallId ?? ''),
      toolName: part.type === 'dynamic-tool' ? String(part.toolName ?? '') : String(part.type).slice('tool-'.length),
      state: String(part.state ?? ''),
      input: part.input,
      output: part.output,
      ...(typeof part.errorText === 'string' ? { errorText: part.errorText } : {}),
    }));
}

/** Whether a tool call ran to a result, successful or not. */
export function toolCallSettled(call: ToolCallPart): boolean {
  return call.state === 'output-available' || call.state === 'output-error' || call.state === 'output-denied';
}

/** A message's parts of one type, e.g. `reasoning`, `file` or `data-process-block`. */
export function messageParts(message: MessageRecord, type: string): Array<Record<string, unknown>> {
  return (message.parts || []).filter((part) => part.type === type);
}

/** Whether an assistant message is the response to the input `inputId`. */
export function answersInput(message: MessageRecord, inputId: string): boolean {
  return message.role === 'assistant'
    && Array.isArray(message.metadata?.input_ids)
    && message.metadata.input_ids.map(String).includes(inputId);
}

/** The messages a history page shows, as the console renders them. */
export function visibleMessages(page: MessagePage): MessageRecord[] {
  return [...(page.messages || [])];
}

/** Every `data:` frame of an SSE body, parsed; `[DONE]` and comments are skipped. */
export function sseFrames(raw: string): Record<string, unknown>[] {
  const frames: Record<string, unknown>[] = [];
  for (const rawLine of raw.split('\n')) {
    const line = rawLine.trim();
    if (!line.startsWith('data:')) continue;
    const payload = line.slice(5).trim();
    if (!payload || payload === '[DONE]') continue;
    try {
      frames.push(JSON.parse(payload) as Record<string, unknown>);
    } catch {
      continue;
    }
  }
  return frames;
}

export class AstraApi {
  private agentAuthoringKeysPromise?: Promise<ReadonlySet<string>>;

  constructor(private readonly request: APIRequestContext) {}

  async data<T>(method: string, route: string, body?: unknown, timeoutMs?: number): Promise<T> {
    const response = await this.request.fetch(apiPath(route), {
      method,
      data: body === undefined ? undefined : body,
      timeout: timeoutMs ?? parseTimeoutEnv('ASTRABOX_E2E_API_TIMEOUT_MS', 60_000),
    });
    const text = await response.text();
    if (!response.ok()) {
      throw new Error(`${method} ${route} -> ${response.status()}: ${text.slice(0, 500)}`);
    }
    const parsed = JSON.parse(text) as { data?: T } & T;
    return (parsed.data ?? parsed) as T;
  }

  listAgents(): Promise<AgentRecord[]> {
    return this.data<AgentRecord[]>('GET', '/agents');
  }

  private agentAuthoringKeys(): Promise<ReadonlySet<string>> {
    if (!this.agentAuthoringKeysPromise) {
      this.agentAuthoringKeysPromise = this.data<AgentAuthoringSchema>(
        'GET',
        '/agent-configuration/schema',
      ).then((schema) => {
        const keys = new Set(
          schema.fields.map((field) => String(field.path || field.key).split('.', 1)[0]),
        );
        if (keys.size === 0) throw new Error('Agent authoring schema has no fields');
        return keys;
      });
    }
    return this.agentAuthoringKeysPromise;
  }

  private async projectAgentAuthoringConfig(
    config: Record<string, unknown>,
    includeVersion: boolean,
  ): Promise<Record<string, unknown>> {
    const keys = new Set(await this.agentAuthoringKeys());
    if (includeVersion) keys.add('version');
    return Object.fromEntries(Object.entries(config).filter(([key]) => keys.has(key)));
  }

  /** The deployment-proven Agent selected by the runner, or the local seed. */
  async defaultAgent(name = process.env.ASTRABOX_E2E_AGENT_NAME || 'Claude Code'): Promise<AgentRecord> {
    const agents = await this.listAgents();
    const match = agents.find((a) => a.name === name);
    if (!match) {
      throw new Error(`agent ${JSON.stringify(name)} not found; have: ${agents.map((a) => a.name).join(', ')}`);
    }
    return match;
  }

  /**
   * Create a temporary Agent whose conversations own cold, isolated sandboxes.
   *
   * The campaign Agent uses an Agent-tenancy RuntimeProfile backed exclusively by
   * the shared Pool. Tests that require conversation tenancy must not inherit
   * that placement policy. The deployment's cold RuntimeProfile is explicitly
   * conversation-tenancy with prewarming disabled, so node capacity is the
   * admission authority and every conversation owns its sandbox.
   */
  async createColdTestAgent(name: string): Promise<AgentRecord> {
    const resolvedName = String(name || '').trim();
    if (!resolvedName) throw new Error('test Agent name must not be empty');

    const base = await this.defaultAgent();
    const model = String(base.model || '').trim();
    const runtimeProfileName = String(
      process.env.ASTRABOX_E2E_CREDENTIAL_COLD_ENVIRONMENT || '',
    ).trim();
    if (!model || !runtimeProfileName) {
      throw new Error(
        'cold test Agent requires the deployment-proven default model and ' +
          'ASTRABOX_E2E_CREDENTIAL_COLD_ENVIRONMENT',
      );
    }
    const models = await this.listEnvironmentModels(runtimeProfileName);
    if (!models.includes(model)) {
      throw new Error(
        `cold test RuntimeProfile ${JSON.stringify(runtimeProfileName)} does not expose ` +
          `the deployment-proven model ${JSON.stringify(model)}; have: ${models.join(', ')}`,
      );
    }
    return this.createAgent({
      name: resolvedName,
      model,
      runtime_profile_name: runtimeProfileName,
      prepared_capacity: 0,
    });
  }

  /** Reuse a deployed Agent's proven route when a test creates another Agent. */
  async configuredAgentModel(agentName: string, runtimeProfileName: string): Promise<string> {
    const name = String(agentName || '').trim();
    const environment = String(runtimeProfileName || '').trim();
    if (!name || !environment) {
      throw new Error('configured Agent model requires an Agent and RuntimeProfile name');
    }
    const agent = await this.defaultAgent(name);
    const model = String(agent.model || '').trim();
    if (!model) throw new Error(`agent ${JSON.stringify(name)} has no model route`);
    const models = await this.listEnvironmentModels(environment);
    if (!models.includes(model)) {
      throw new Error(
        `agent ${JSON.stringify(name)} model ${JSON.stringify(model)} is not exposed by `
        + `RuntimeProfile ${JSON.stringify(environment)}; have: ${models.join(', ')}`,
      );
    }
    return model;
  }

  startConversation(agentId: string): Promise<SessionCreated> {
    return this.data<SessionCreated>('POST', `/agents/${agentId}/conversations`);
  }

  getSession(sessionId: string): Promise<SessionRecord> {
    return this.data<SessionRecord>('GET', `/sessions/${sessionId}`);
  }

  // ── assistants ─────────────────────────────────────────────────────────────

  createAssistant(payload: {
    display_name: string;
    runtime_profile_name: string;
    [key: string]: unknown;
  }): Promise<AssistantRecord> {
    return this.data<AssistantRecord>('POST', '/assistants', payload);
  }

  getAssistant(assistantId: string): Promise<AssistantRecord> {
    return this.data<AssistantRecord>('GET', `/assistants/${assistantId}`);
  }

  deleteAssistant(assistantId: string): Promise<unknown> {
    return this.data<unknown>('DELETE', `/assistants/${assistantId}`, undefined, 60_000);
  }

  /** The configured Assistant fixture; temporary RuntimeProfiles can name unavailable images. */
  async assistantEnvironmentName(): Promise<string> {
    const expectedName = (process.env.ASTRABOX_E2E_ASSISTANT_ENVIRONMENT || '').trim();
    if (!expectedName) {
      throw new Error('ASTRABOX_E2E_ASSISTANT_ENVIRONMENT is required');
    }
    const runtime_profiles = await this.data<Array<Record<string, unknown>>>(
      'GET',
      '/admin/runtime-profiles',
    );
    const match = (runtime_profiles || []).find(
      (e) => e.name === expectedName
        && String(e.engine_kind || '').trim() === 'assistant' && e.enabled !== false,
    );
    if (!match) {
      throw new Error(
        `configured Assistant RuntimeProfile ${JSON.stringify(expectedName)} must be enabled ` +
          `and run the assistant engine. Have: ${(runtime_profiles || [])
            .map((e) => `${e.name}(engine=${e.engine_kind}, enabled=${e.enabled})`)
            .join(', ')}`,
      );
    }
    return String(match.name || '');
  }

  /** The OpenAI Chat model proven against the dedicated Assistant environment. */
  async assistantModelName(runtimeProfileName: string): Promise<string> {
    const environment = String(runtimeProfileName || '').trim();
    const model = String(process.env.ASTRABOX_E2E_ASSISTANT_MODEL || '').trim();
    if (!environment || !model) {
      throw new Error(
        'Assistant fixture requires a RuntimeProfile and ASTRABOX_E2E_ASSISTANT_MODEL',
      );
    }
    const models = await this.listEnvironmentModels(environment);
    if (!models.includes(model)) {
      throw new Error(
        `Assistant RuntimeProfile ${JSON.stringify(environment)} does not expose the `
        + `configured model ${JSON.stringify(model)}; have: ${models.join(', ')}`,
      );
    }
    return model;
  }

  /** Materialize the workspace's box. Asynchronous — see waitForWorkspaceReady. */
  wakeWorkspace(assistantId: string): Promise<WorkspaceState> {
    return this.data<WorkspaceState>(
      'POST',
      `/assistants/${assistantId}/workspace/wake`,
      undefined,
      120_000,
    );
  }

  /** Commit the workspace to storage and release its box. */
  hibernateWorkspace(assistantId: string): Promise<WorkspaceState> {
    // The commit is synchronous in this call and takes tens of seconds on a
    // real backend, so this needs a lifecycle-sized budget rather than the
    // ordinary API one.
    return this.data<WorkspaceState>(
      'POST',
      `/assistants/${assistantId}/workspace/hibernate`,
      undefined,
      parseTimeoutEnv('ASTRABOX_E2E_WORKSPACE_HIBERNATE_TIMEOUT_MS', 240_000),
    );
  }

  startAssistantConversation(assistantId: string): Promise<SessionCreated> {
    return this.data<SessionCreated>('POST', `/assistants/${assistantId}/conversations`);
  }

  /** The conversation opening the Assistant lands in, started when it has none. */
  openMainConversation(assistantId: string): Promise<SessionCreated> {
    return this.data<SessionCreated>('POST', `/assistants/${assistantId}/main-conversation`);
  }

  /**
   * Poll wake until the workspace is READY, and return the state that said so.
   *
   * Waking again IS the poll: there is no workspace GET, and wake is written to
   * be re-entrant — it reports READY when the box is up, re-drives a
   * materialization whose bootstrap died, and releases a committed old box
   * whose destruction was interrupted. A wake that
   * keeps answering MATERIALIZING is a bootstrap still running, not a stall.
   *
   * RECOVERY_REQUIRED is not a terminal answer for the same reason: wake IS the
   * destruction retry, so it is polled through rather than failed on. What ends
   * the wait unsuccessfully is the deadline, and the message carries the last
   * state and the sandbox id so a failure names something diagnosable.
   */
  async waitForWorkspaceReady(
    assistantId: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_WORKSPACE_READY_TIMEOUT_MS', 300_000),
  ): Promise<WorkspaceState> {
    const deadline = Date.now() + timeoutMs;
    let last: WorkspaceState | null = null;
    let lastError: unknown = null;
    while (Date.now() < deadline) {
      try {
        last = await this.wakeWorkspace(assistantId);
        lastError = null;
        if (String(last.state || '') === 'READY' && last.current_sandbox_id) {
          return last;
        }
      } catch (error) {
        // A poll that fails to reach the API is not an answer about the
        // workspace. Waking a parked box takes tens of seconds, and a hop in
        // front of the server answered one of these polls 502 while the server
        // itself answered every wake it saw 200 and the box came up four
        // seconds later — one lost poll ended a wait that was about to
        // succeed. The deadline is what fails this wait, as above; a failed
        // poll is carried into its message so the failure still names what
        // went wrong.
        lastError = error;
      }
      await new Promise((r) => setTimeout(r, 3_000));
    }
    throw new Error(
      `assistant ${assistantId} workspace not READY after ${timeoutMs}ms ` +
        `(state=${last?.state} sandbox=${last?.current_sandbox_id ?? null} ` +
        `provisioning_session=${last?.provisioning_session_id ?? null}` +
        (lastError ? `; last poll failed: ${String(lastError).slice(0, 200)}` : '') +
        ')',
    );
  }

  getMessages(sessionId: string, limit = 50): Promise<MessagePage> {
    return this.data<MessagePage>('GET', `/sessions/${sessionId}/messages?limit=${limit}`);
  }

  /** The folded read the console pages through. `before` is a `next_cursor`. */
  getHistoryBlocks(
    sessionId: string,
    limit = 50,
    before?: string | null,
  ): Promise<HistoryBlockPage> {
    const cursor = before ? `&before=${encodeURIComponent(before)}` : '';
    return this.data<HistoryBlockPage>(
      'GET',
      `/sessions/${sessionId}/history-blocks?limit=${limit}${cursor}`,
    );
  }

  listChildRuns(sessionId: string): Promise<ChildRunPage> {
    return this.data<ChildRunPage>('GET', `/sessions/${sessionId}/child-runs`);
  }

  getChildRunMessages(sessionId: string, childRunId: string): Promise<ChildRunMessagePage> {
    return this.data<ChildRunMessagePage>(
      'GET',
      `/sessions/${sessionId}/child-runs/${encodeURIComponent(childRunId)}/messages`,
    );
  }

  async waitForChildRuns(
    sessionId: string,
    matches: (childRuns: ChildRunRecord[]) => boolean,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 180_000),
  ): Promise<ChildRunRecord[]> {
    const deadline = Date.now() + timeoutMs;
    let last: ChildRunRecord[] = [];
    while (Date.now() < deadline) {
      last = (await this.listChildRuns(sessionId)).child_runs;
      if (matches(last)) return last;
      await new Promise((resolve) => setTimeout(resolve, 1_500));
    }
    throw new Error(
      `session ${sessionId} child-run projection did not match within ${timeoutMs}ms: ` +
        JSON.stringify(last.map((row) => ({
          child_run_id: row.child_run_id,
          parent_child_run_id: row.parent_child_run_id,
          engine_event: row.engine_event,
          engine_status: row.engine_status,
          engine_reason: row.engine_reason,
          closed: row.closed,
          operations: row.operations,
        }))),
    );
  }

  deleteSession(sessionId: string): Promise<unknown> {
    return this.data<unknown>('DELETE', `/sessions/${sessionId}`, undefined, 30_000);
  }

  interruptSession(sessionId: string): Promise<unknown> {
    return this.data<unknown>('POST', `/sessions/${sessionId}/interrupt`, undefined, 20_000);
  }

  terminateSandbox(sessionId: string): Promise<SandboxReclaimResult> {
    return this.data<SandboxReclaimResult>(
      'POST',
      `/sessions/${sessionId}/sandbox/terminate`,
      undefined,
      60_000,
    );
  }

  /**
   * Wait until the session is up with a box and at rest: the detail's
   * `READY` means nothing is running, nothing waits on the owner and the
   * platform holds no input (`runtime_view_state` in
   * `session_runtime/service.py`).
   */
  async waitForSessionReady(
    sessionId: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_READY_TIMEOUT_MS', 180_000),
  ): Promise<SessionRecord> {
    const deadline = Date.now() + timeoutMs;
    let last: SessionRecord | null = null;
    while (Date.now() < deadline) {
      last = await this.getSession(sessionId);
      const state = String(last.state || '');
      if (state === 'READY' && last.sandbox_id) {
        return last;
      }
      if (state === 'FAILED' || state === 'TERMINATED' || state === 'DELETED') {
        throw new Error(
          `session ${sessionId} reached terminal state ${state} while waiting for READY` +
            (last.last_error ? `: ${last.last_error}` : ''),
        );
      }
      await new Promise((r) => setTimeout(r, 2_000));
    }
    throw new Error(
      `session ${sessionId} not READY after ${timeoutMs}ms (state=${last?.state} sandbox=${last?.sandbox_id})`,
    );
  }

  /**
   * Wait until the READY session carries the engine's command metadata.
   *
   * `READY` does not wait for the engine's optional init snapshot; the
   * connection serving the session records it afterwards
   * (`record_runtime_observation` in `session_lifecycle/startup.py`).
   */
  async waitForCommandMetadata(
    sessionId: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_READY_TIMEOUT_MS', 180_000),
  ): Promise<SessionRecord> {
    const deadline = Date.now() + timeoutMs;
    let last = await this.waitForSessionReady(sessionId, timeoutMs);
    while (Date.now() < deadline) {
      if (Array.isArray(last.slash_command_details) && last.slash_command_details.length > 0) {
        return last;
      }
      await new Promise((r) => setTimeout(r, 500));
      last = await this.getSession(sessionId);
    }
    throw new Error(`session ${sessionId} carried no command metadata after ${timeoutMs}ms (state=${last.state})`);
  }

  /**
   * Send a message and return its receipt, without reading the stream.
   *
   * `sendTurn` reads the response to its end, so a response that pauses on a
   * tool permission blocks the caller until somebody answers it — which makes
   * it useless for nudging a model that did NOT reach for a tool. This is the
   * product's own separation: `inputs` answers with a receipt and nothing
   * about the response's lifetime, so the caller can go on to watch for the
   * state it actually wants.
   */
  async postTurnInput(
    sessionId: string,
    content: string,
    options: { clientMessageId?: string } = {},
  ): Promise<InputReceipt> {
    return this.data<InputReceipt>(
      'POST',
      `/sessions/${sessionId}/inputs`,
      { content, client_message_id: options.clientMessageId ?? randomUUID() },
      30_000,
    );
  }

  /**
   * Send a message and read its response off the session's stream.
   *
   * The stream is followed from the output position the session reported
   * before the send, so nothing the response writes is missed. Responses that
   * answer other inputs, or that the runtime started itself, are read past.
   * The read ends at the response's first `finish` or `error` — its end, or
   * the pause at an interaction (`finishReason: tool-calls`).
   *
   * A permission mode belongs to the session, not to one message: given one,
   * the session is switched to it through its own route before the send (and
   * left there), unless it already runs in it.
   */
  async sendTurn(
    sessionId: string,
    content: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 150_000),
    permissionMode?: string,
  ): Promise<TurnResult> {
    const started = Date.now();
    const detail = await this.getSession(sessionId);
    if (permissionMode && detail.permission_mode !== permissionMode) {
      await this.setPermissionMode(sessionId, permissionMode);
    }
    const afterSeq = Number(detail.output_seq ?? 0);
    const receipt = await this.postTurnInput(sessionId, content);
    const { frames, raw } = await this.readResponse(sessionId, afterSeq, receipt.input_id, started + timeoutMs);
    const result: TurnResult = {
      inputId: receipt.input_id,
      text: '',
      frameTypes: [],
      errorText: null,
      toolNames: [],
      totalMs: Date.now() - started,
      raw,
    };
    for (const frame of frames) {
      const type = String(frame.type || '');
      result.frameTypes.push(type);
      if (type === 'text-delta' && typeof frame.delta === 'string') {
        result.text += frame.delta;
      } else if (type === 'tool-input-start') {
        result.toolNames.push(String(frame.toolName ?? ''));
      } else if (type === 'error' && result.errorText === null) {
        result.errorText = String(frame.errorText ?? 'unknown error');
      }
    }
    return result;
  }

  /**
   * The frames of the response answering `inputId`, read off the session's
   * stream after `afterSeq` until that response finishes or pauses. Each
   * request to the stream ends after one response's end; the next one
   * continues from the `data-resume-cursor` the last carried.
   */
  async readResponse(
    sessionId: string,
    afterSeq: number,
    inputId: string,
    deadline: number,
  ): Promise<{ frames: Record<string, unknown>[]; raw: string }> {
    let cursor = afterSeq;
    const frames: Record<string, unknown>[] = [];
    // The response's own frames, as the SSE the stream carried them in.
    const raw = () => frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join('');
    let answering = false;
    // A start that names this input opens its response; a later start of the
    // same message (a reopen, or the parts closing a lost response) continues it.
    let responseId = '';
    while (Date.now() < deadline) {
      const read = await this.resumeStream(sessionId, cursor, Math.max(1_000, deadline - Date.now()));
      for (const frame of sseFrames(read.raw)) {
        const type = String(frame.type || '');
        if (type === 'data-resume-cursor') {
          cursor = Number((frame.data as { seq?: unknown } | undefined)?.seq ?? cursor);
          continue;
        }
        if (type === 'start' && frame.messageMetadata) {
          const inputIds = (frame.messageMetadata as { input_ids?: unknown }).input_ids;
          if (Array.isArray(inputIds) && inputIds.map(String).includes(inputId)) {
            responseId = String(frame.messageId || '');
            answering = true;
          } else {
            answering = Boolean(responseId) && frame.messageId === responseId;
          }
        }
        if (!answering) continue;
        frames.push(frame);
        if (type === 'finish') return { frames, raw: raw() };
      }
    }
    throw new Error(
      `session ${sessionId} did not finish the response to input ${inputId} before the deadline; ` +
        `frames=${JSON.stringify(frames.map((frame) => frame.type))}`,
    );
  }

  /** Parse an SSE body's `data:` frames into type list / text / first error. */
  private parseFrames(raw: string): { frameTypes: string[]; text: string; errorText: string | null } {
    const frameTypes: string[] = [];
    let text = '';
    let errorText: string | null = null;
    for (const frame of sseFrames(raw)) {
      const type = String(frame.type || '');
      frameTypes.push(type);
      if (type === 'text-delta' && typeof frame.delta === 'string') {
        text += frame.delta;
      } else if (type === 'error' && errorText === null) {
        errorText = String(frame.errorText ?? 'unknown error');
      }
    }
    return { frameTypes, text, errorText };
  }

  // ── Agents (get / create / delete + environment model catalog) ──────────

  getAgent(agentId: string): Promise<AgentRecord> {
    return this.data<AgentRecord>('GET', `/agents/${agentId}`);
  }

  /**
   * Create one Agent through POST /api/v1/agents. The community
   * validator (agent_schema.validate_agent_payload) requires non-blank `name`,
   * `model`, and `runtime_profile_name`, so a throwaway agent needs at least
   * `{ name, model, runtime_profile_name }` — source a valid `model` from
   * `listEnvironmentModels(runtime_profile_name)`. Returns the sanitized agent doc.
   */
  async createAgent(config: Record<string, unknown>): Promise<AgentRecord> {
    const requestedAccess = agentAccessPolicy(config);
    const created = await this.data<AgentRecord>(
      'POST',
      '/agents',
      await this.projectAgentAuthoringConfig(config, false),
      parseTimeoutEnv('ASTRABOX_E2E_AGENT_CREATE_API_TIMEOUT_MS', 120_000),
    );
    const access = await this.setAgentAccess(created.agent_id, requestedAccess);
    return { ...created, ...access };
  }

  /** Update one Agent with its optimistic-concurrency version. */
  async updateAgent(agentId: string, config: Record<string, unknown>): Promise<AgentRecord> {
    return this.data<AgentRecord>(
      'PUT',
      `/agents/${agentId}`,
      await this.projectAgentAuthoringConfig(config, true),
      parseTimeoutEnv('ASTRABOX_E2E_AGENT_CREATE_API_TIMEOUT_MS', 120_000),
    );
  }

  getAgentAccess(agentId: string): Promise<AgentAccessPolicy> {
    return this.data<AgentAccessPolicy>('GET', `/agents/${agentId}/access`);
  }

  setAgentAccess(agentId: string, access: AgentAccessPolicy): Promise<AgentAccessPolicy> {
    return this.data<AgentAccessPolicy>('PUT', `/agents/${agentId}/access`, access);
  }

  /** Soft-delete an agent (DELETE /api/v1/agents/{id}); returns the doc with state=DELETED. */
  deleteAgent(agentId: string): Promise<AgentRecord> {
    return this.data<AgentRecord>('DELETE', `/agents/${agentId}`, undefined, 60_000);
  }

  /** Hibernate an Agent. */
  hibernateAgent(agentId: string): Promise<AgentRecord> {
    return this.data<AgentRecord>('POST', `/agents/${agentId}/hibernate`);
  }

  /** Wake an Agent. */
  wakeAgent(agentId: string): Promise<AgentRecord> {
    return this.data<AgentRecord>('POST', `/agents/${agentId}/wake`);
  }

  /** Model ids the environment's gateway offers (GET /admin/runtime-profiles/{name}/models). */
  async listEnvironmentModels(runtimeProfileName: string): Promise<string[]> {
    const d = await this.data<{ models?: string[] }>(
      'GET',
      `/admin/runtime-profiles/${encodeURIComponent(runtimeProfileName)}/models`,
    );
    return d.models ?? [];
  }

  // ── Permission mode ─────────────────────────────────────────────────────

  /**
   * Change a conversation's permission mode (POST /sessions/{id}/permission-mode).
   * Community conversations are created with `bypassPermissions` (the create route
   * hardcodes it — there is NO permission_mode on POST /conversations), so a spec
   * that needs a tool-permission interaction to surface must switch to `default`
   * here BEFORE that message; a message carries no mode of its own.
   */
  setPermissionMode(sessionId: string, permissionMode: PermissionMode | string): Promise<PermissionModeResult> {
    return this.data<PermissionModeResult>(
      'POST',
      `/sessions/${sessionId}/permission-mode`,
      { permission_mode: permissionMode },
    );
  }

  // ── Pending interactions (list / answer / stop) ─────────────────────────

  /** The session's currently-pending interaction, or null (read from GET /sessions/{id}). */
  async getPendingInteraction(sessionId: string): Promise<PendingInteraction | null> {
    const session = await this.getSession(sessionId);
    const pending = session.pending_interaction;
    if (pending && String(pending.interaction_id || '').trim()) {
      return pending;
    }
    return null;
  }

  /** Poll until a pending interaction appears or fail at the fixed timeout. */
  async waitForPendingInteraction(
    sessionId: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_PENDING_TIMEOUT_MS', 180_000),
  ): Promise<PendingInteraction> {
    const deadline = Date.now() + timeoutMs;
    let last: PendingInteraction | null = null;
    while (Date.now() < deadline) {
      last = await this.getPendingInteraction(sessionId);
      if (last) return last;
      await new Promise((r) => setTimeout(r, 1_000));
    }
    throw new Error(`session ${sessionId} did not expose a pending interaction within ${timeoutMs}ms`);
  }

  /**
   * Wait for a pending interaction, or for the turn to end without one.
   *
   * `waitForPendingInteraction` can only time out, so a model that answered
   * without reaching for a gated tool costs the caller its whole probe budget
   * before it learns anything — long enough that asking again does not fit
   * inside the lane's per-test wall. A turn that has SETTLED with no
   * interaction is the answer already: the model is not going to gate a tool it
   * has stopped working on. Returning null there turns a several-minute silence
   * into a verdict in the seconds the turn actually took.
   */
  async waitForPendingInteractionOrSettledTurn(
    sessionId: string,
    timeoutMs: number,
  ): Promise<PendingInteraction | null> {
    const deadline = Date.now() + timeoutMs;
    let sawWork = false;
    while (Date.now() < deadline) {
      const session = await this.getSession(sessionId);
      const pending = session.pending_interaction;
      if (pending && String(pending.interaction_id || '').trim()) return pending;
      const working = (session.current_responses?.length ?? 0) > 0
        || (session.held_inputs?.length ?? 0) > 0
        || session.runtime_status === 'working';
      if (working) {
        sawWork = true;
      } else if (sawWork) {
        // It ran and it is over, and nothing was gated.
        return null;
      }
      await new Promise((r) => setTimeout(r, 1_000));
    }
    return null;
  }

  /**
   * Answer a pending interaction (POST /sessions/{id}/interactions/{interaction_id}/answer).
   * `answer` is the raw interaction response object — e.g. `{ decision: 'approve' }` /
   * `{ decision: 'reject' }` for a tool-permission prompt, `{ decline: true }` for
   * AskUserQuestion, `{ decision: 'approve'|'revise'|'reject' }` for ExitPlanMode.
   */
  answerPendingInteraction(
    sessionId: string,
    interactionId: string,
    answer: Record<string, unknown>,
  ): Promise<InteractionAnswerResult> {
    return this.data<InteractionAnswerResult>(
      'POST',
      `/sessions/${sessionId}/interactions/${encodeURIComponent(interactionId)}/answer`,
      { answer },
    );
  }

  /** Approve the pending tool-permission interaction (decision:'approve'). Resolves interaction_id from the session when not supplied. */
  async approvePendingInteraction(
    sessionId: string,
    opts: { interactionId?: string; comment?: string; suggestionId?: string } = {},
  ): Promise<InteractionAnswerResult> {
    const interactionId = opts.interactionId ?? (await this.waitForPendingInteraction(sessionId)).interaction_id;
    const answer: Record<string, unknown> = { decision: 'approve' };
    if (opts.comment) answer.comment = opts.comment;
    if (opts.suggestionId) answer.suggestion_id = opts.suggestionId;
    return this.answerPendingInteraction(sessionId, interactionId, answer);
  }

  /** Reject the pending tool-permission interaction (decision:'reject') — the "stop this tool use" answer. */
  async denyPendingInteraction(
    sessionId: string,
    opts: { interactionId?: string; comment?: string } = {},
  ): Promise<InteractionAnswerResult> {
    const interactionId = opts.interactionId ?? (await this.waitForPendingInteraction(sessionId)).interaction_id;
    const answer: Record<string, unknown> = { decision: 'reject' };
    if (opts.comment) answer.comment = opts.comment;
    return this.answerPendingInteraction(sessionId, interactionId, answer);
  }

  // ── Turns (raw stream / replay-resume / terminal) ───────────────────────

  /**
   * Send a message and return the RAW SSE of its response, read off the
   * session's stream to its first `finish`. `permissionMode` switches the
   * session to that mode first, as `sendTurn` does. Use `sendTurn` for a parsed
   * frame tail.
   */
  async streamPrompt(
    sessionId: string,
    content: string,
    permissionMode?: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 180_000),
  ): Promise<string> {
    return (await this.sendTurn(sessionId, content, timeoutMs, permissionMode)).raw;
  }

  /**
   * Read the session's stream after `afterSeq` (GET /sessions/{id}/stream?after_seq=N):
   * what was recorded after that position, then live, through the end of one
   * response. Each burst ends with a `data-resume-cursor` naming the position
   * to read from next; the history page's `output_seq` is where a reader
   * that loaded history starts.
   */
  async resumeStream(
    sessionId: string,
    afterSeq = 0,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 60_000),
  ): Promise<ResumeStreamResult> {
    const response = await this.request.fetch(
      apiPath(`/sessions/${sessionId}/stream?after_seq=${afterSeq}`),
      { method: 'GET', headers: { Accept: 'text/event-stream' }, timeout: timeoutMs },
    );
    const status = response.status();
    const raw = await response.text();
    if (!response.ok()) {
      throw new Error(`stream -> ${status}: ${raw.slice(0, 500)}`);
    }
    return { status, replayed: true, raw, ...this.parseFrames(raw) };
  }

  /** Run one terminal command (POST /sessions/{id}/terminal/stream); returns raw SSE. For filesystem probes/assertions inside the sandbox. */
  async runTerminalCommand(
    sessionId: string,
    command: string,
    cwd?: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TERMINAL_TIMEOUT_MS', 60_000),
  ): Promise<string> {
    const response = await this.request.fetch(apiPath(`/sessions/${sessionId}/terminal/stream`), {
      method: 'POST',
      data: { command, ...(cwd ? { working_directory: cwd } : {}) },
      headers: { Accept: 'text/event-stream' },
      timeout: timeoutMs,
    });
    const raw = await response.text();
    if (!response.ok()) {
      throw new Error(`terminal/stream -> ${response.status()}: ${raw.slice(0, 500)}`);
    }
    return raw;
  }

  // ── Conversation lifecycle ──────────────────────────────────────────────

  endConversation(sessionId: string): Promise<Record<string, unknown>> {
    return this.data<Record<string, unknown>>('POST', `/sessions/${sessionId}/conversation/end`, undefined, 30_000);
  }

  archiveSession(sessionId: string): Promise<Record<string, unknown>> {
    return this.data<Record<string, unknown>>('POST', `/sessions/${sessionId}/archive`, undefined, 30_000);
  }

  recoverSession(sessionId: string): Promise<Record<string, unknown>> {
    return this.data<Record<string, unknown>>('POST', `/sessions/${sessionId}/recover`, undefined, 30_000);
  }

  stopChildRun(sessionId: string, childRunId: string): Promise<Record<string, unknown>> {
    return this.data<Record<string, unknown>>(
      'POST',
      `/sessions/${sessionId}/child-runs/${encodeURIComponent(childRunId)}/stop`,
    );
  }

  // ── Messages ────────────────────────────────────────────────────────────

  /** Count assistant messages currently visible on the first messages page. */
  async assistantCount(sessionId: string): Promise<number> {
    const page = await this.getMessages(sessionId, 50);
    return visibleMessages(page).filter((m) => m.role === 'assistant').length;
  }

  /**
   * Wait until the assistant-message count EXCEEDS `minAssistantCount` (pass the
   * pre-turn count to wait for the next reply) and return the newest assistant
   * message.
   */
  async waitForAssistantMessageCount(
    sessionId: string,
    minAssistantCount: number,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 180_000),
  ): Promise<MessageRecord> {
    return this.waitForAssistantMessageMatching(
      sessionId,
      minAssistantCount,
      () => true,
      timeoutMs,
    );
  }

  /**
   * Wait until history holds the response to the input `inputId`, and return
   * it. By default the response must have ended (`metadata.status === 'ended'`);
   * `ended: false` returns it as soon as it starts. How it ended is the
   * caller's to judge, from `metadata.outcome`.
   */
  async waitForReplyTo(
    sessionId: string,
    inputId: string,
    options: { ended?: boolean; timeoutMs?: number } = {},
  ): Promise<MessageRecord> {
    const ended = options.ended ?? true;
    const timeoutMs = options.timeoutMs ?? parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 180_000);
    const deadline = Date.now() + timeoutMs;
    let last: MessageRecord | null = null;
    while (Date.now() < deadline) {
      const page = await this.getMessages(sessionId, 50);
      last = visibleMessages(page).find((message) => answersInput(message, inputId)) ?? null;
      if (last && (!ended || last.metadata?.status === 'ended')) return last;
      await new Promise((r) => setTimeout(r, 1_000));
    }
    throw new Error(
      `session ${sessionId} has no ${ended ? 'ended ' : ''}response to input ${inputId} after ${timeoutMs}ms; ` +
        `last=${JSON.stringify(last ? { id: last.id, metadata: last.metadata } : null)}`,
    );
  }

  /** Wait for a new assistant message whose current projection satisfies `matches`. */
  async waitForAssistantMessageMatching(
    sessionId: string,
    minAssistantCount: number,
    matches: (message: MessageRecord) => boolean,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_TURN_TIMEOUT_MS', 180_000),
  ): Promise<MessageRecord> {
    const deadline = Date.now() + timeoutMs;
    let lastMessages: MessageRecord[] = [];
    while (Date.now() < deadline) {
      const page = await this.getMessages(sessionId, 50);
      lastMessages = visibleMessages(page);
      const assistants = lastMessages.filter((m) => m.role === 'assistant');
      if (assistants.length > minAssistantCount) {
        for (let index = assistants.length - 1; index >= minAssistantCount; index -= 1) {
          const candidate = assistants[index];
          if (candidate && matches(candidate)) return candidate;
        }
      }
      await new Promise((r) => setTimeout(r, 1_500));
    }
    const assistants = lastMessages.filter((m) => m.role === 'assistant');
    throw new Error(
      `session ${sessionId} did not expose a matching assistant message after count ` +
        `${minAssistantCount} within ${timeoutMs}ms; have ${assistants.length}; ` +
        `new assistant text=${JSON.stringify(assistants.slice(minAssistantCount).map(messageText))}`,
    );
  }

  // ── Admin (session detail / runtime eviction / export / JSONL) ──────────

  /** Operator detail for runtime fault injection and private identity assertions. */
  adminSessionDetail(sessionId: string): Promise<AdminSessionRecord> {
    return this.data<AdminSessionRecord>('GET', `/admin/sessions/${sessionId}/detail`);
  }

  /** Evict the cached in-memory runtime for a session (POST /admin/sessions/{id}/evict-runtime) — simulates the next request landing on a cold process. */
  adminEvictRuntime(sessionId: string): Promise<{ evicted: string }> {
    return this.data<{ evicted: string }>('POST', `/admin/sessions/${sessionId}/evict-runtime`);
  }

  /** Provider-backed sandbox detail used for lifecycle truth assertions. */
  getSandbox(sandboxId: string): Promise<Record<string, unknown>> {
    return this.data<Record<string, unknown>>(
      'GET',
      `/admin/sandboxes/${encodeURIComponent(sandboxId)}`,
    );
  }

  /**
   * The session transcript in the SDK's own format (GET /admin/sessions/{id}/transcript).
   * A raw attachment, not the `{ data }` envelope: JSONL for a session with only
   * its main conversation, tar.gz when it also has subagent transcripts.
   */
  async adminSessionTranscript(sessionId: string, timeoutMs = 60_000): Promise<string> {
    const response = await this.request.fetch(apiPath(`/admin/sessions/${sessionId}/transcript`), {
      method: 'GET',
      timeout: timeoutMs,
    });
    const raw = await response.text();
    if (!response.ok()) {
      throw new Error(`session transcript -> ${response.status()}: ${raw.slice(0, 500)}`);
    }
    return raw;
  }

  /**
   * Batch-download all sessions' JSONL for a template/agent as one tar.gz
   * (GET /admin/batch-jsonl). `templateName` is the REQUIRED query param (the
   * community route still keys the export by the session's `template_name`, which
   * for an agent conversation is the agent's name).
   */
  /**
   * Write one text file into the sandbox (POST /sessions/{id}/files/upload).
   *
   * A deterministic way to place a marker a later assertion can look for. The
   * alternative — asking the model to write it — makes the artifact depend on
   * the model choosing to call a tool, so a durability assertion built on it
   * would fail for a reason that has nothing to do with durability.
   */
  async uploadFileText(
    sessionId: string,
    directory: string,
    fileName: string,
    content: string,
    timeoutMs = 60_000,
  ): Promise<void> {
    const response = await this.request.fetch(apiPath(`/sessions/${sessionId}/files/upload`), {
      method: 'POST',
      multipart: {
        path: directory,
        files: { name: fileName, mimeType: 'text/plain', buffer: Buffer.from(content, 'utf-8') },
      },
      timeout: timeoutMs,
    });
    if (!response.ok()) {
      throw new Error(
        `files/upload -> ${response.status()}: ${(await response.text()).slice(0, 500)}`,
      );
    }
  }

  /** Download a sandbox file as text (GET /sessions/{id}/files/download?path=). */
  async downloadFileText(sessionId: string, path: string, timeoutMs = 60_000): Promise<string> {
    const response = await this.request.fetch(
      apiPath(`/sessions/${sessionId}/files/download?path=${encodeURIComponent(path)}`),
      { method: 'GET', timeout: timeoutMs },
    );
    const raw = await response.text();
    if (!response.ok()) {
      throw new Error(`files/download -> ${response.status()}: ${raw.slice(0, 500)}`);
    }
    return raw;
  }

  // ── Session waiters (state / predicate) ─────────────────────────────────

  async waitForSessionState(
    sessionId: string,
    expected: string,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_SESSION_TIMEOUT_MS', 180_000),
  ): Promise<SessionRecord> {
    return this.waitForSession(sessionId, (s) => String(s.state || '') === expected, timeoutMs);
  }

  async waitForSession(
    sessionId: string,
    predicate: (s: SessionRecord) => boolean,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_SESSION_TIMEOUT_MS', 180_000),
  ): Promise<SessionRecord> {
    const deadline = Date.now() + timeoutMs;
    let last: SessionRecord | null = null;
    while (Date.now() < deadline) {
      last = await this.getSession(sessionId);
      if (predicate(last)) return last;
      await new Promise((r) => setTimeout(r, 1_500));
    }
    throw new Error(
      `session ${sessionId} did not satisfy predicate within ${timeoutMs}ms; last state=${last?.state}`,
    );
  }

  async waitForAdminSession(
    sessionId: string,
    predicate: (s: AdminSessionRecord) => boolean,
    timeoutMs = parseTimeoutEnv('ASTRABOX_E2E_SESSION_TIMEOUT_MS', 180_000),
  ): Promise<AdminSessionRecord> {
    const deadline = Date.now() + timeoutMs;
    let last: AdminSessionRecord | null = null;
    while (Date.now() < deadline) {
      last = await this.adminSessionDetail(sessionId);
      if (predicate(last)) return last;
      await new Promise((r) => setTimeout(r, 1_500));
    }
    throw new Error(
      `admin session ${sessionId} did not satisfy predicate within ${timeoutMs}ms; ` +
        `last state=${last?.state}`,
    );
  }
}
