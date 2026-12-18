import type { UIMessage } from 'ai';
import type { AttachmentKind, SentAttachmentMeta, UserAction } from '../types';
import { attachmentKind } from './composerAttachments';
import { readUserAction } from './userAction';

/**
 * The session runtime's conversation as AI SDK UI messages.
 *
 * History and the session's stream deliver the same messages. A user message
 * is one accepted input: its id is the input's `client_message_id` and its
 * metadata the input's facts. An assistant message is one response: its id is
 * the response id and its metadata what the runtime reported about it. Both
 * ids are stable from the first moment the console sees a message, so every
 * merge below matches messages by id.
 */

/**
 * Where an imported message came from: the source's own id for it, the reply's
 * parent there, and whether the source recorded how a reply ended.
 */
export interface HistoryImport {
  source_id?: string;
  completion?: 'complete' | 'unknown';
  parent_source_id?: string;
}

/** What the runtime reported about one response (`session_runtime/ui_message.py`). */
export interface ResponseMetadata {
  response_id?: string;
  /** First native content position in the session's ordered output log. */
  conversation_order?: number | null;
  /** Open text/reasoning prefixes in a history snapshot, addressed by their output chunk ids. */
  continuation_parts?: Array<{ index: number; id: string }>;
  /** Preview chunks the adapter withdrew, addressed by providerMetadata.astrabox.part_id. */
  retracted_part_ids?: string[];
  /** The inputs this response answers; empty for one the runtime started itself. */
  input_ids?: string[];
  /** `input`, or `engine` for a response nobody's message asked for. */
  origin?: string;
  /** `running`, `waiting` (paused at an interaction) or `ended`. */
  status?: string;
  /** `completed`, `failed` or `cancelled` once ended. */
  outcome?: string | null;
  /** The engine's own word for how it ended, carried verbatim. */
  native_reason?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  /** The runtime's report of a failure. */
  error?: { code?: string; message?: string } | null;
  /** A reply imported with the conversation's history rather than produced here. */
  history_import?: HistoryImport | null;
}

/** Why the runtime or the deployment refused an input. */
export interface InputFailure {
  code?: string;
  message?: string;
  status_code?: number;
  user_action?: UserAction | null;
}

/** What the session recorded about one input. */
export interface InputMetadata {
  input_id?: string;
  /** Native conversation position; an input still held in a queue has none. */
  conversation_order?: number | null;
  created_at?: string | null;
  /** `pending`, `delivered`, `admitted`, `completed` or `failed`. */
  state?: string | null;
  author_user_id?: string | null;
  source?: string | null;
  failure?: InputFailure | null;
  /** A message imported with the conversation's history rather than sent here. */
  history_import?: HistoryImport | null;
}

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' ? value as Record<string, unknown> : {};
}

export interface MessageOrder {
  kind: 'input' | 'response';
  id: string;
  order: number;
}

interface OrderKey {
  phase: number;
  position: number;
  ts: number | null;
}

function isTerminalUserMessage(metadata: Record<string, unknown>, message: UIMessage): boolean {
  if (message.role !== 'user') return false;
  return metadata.state === 'failed' || metadata.state === 'cancelled' || Boolean(metadata.failure);
}

function messageTimestamp(metadata: Record<string, unknown>, role: UIMessage['role']): number | null {
  const raw = role === 'user' ? metadata.created_at : metadata.started_at;
  if (typeof raw !== 'string' || !raw) return null;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : null;
}

/** Native messages in recorded order, followed by inputs not yet observed there. */
export function orderConversationMessages(
  messages: readonly UIMessage[],
  observed: ReadonlyMap<string, number>,
): UIMessage[] {
  let updated = messages as UIMessage[];
  for (let index = 0; index < messages.length; index += 1) {
    const message = messages[index];
    const metadata = record(message.metadata);
    const key = message.role === 'user' ? `input:${String(metadata.input_id || '')}` : `response:${message.id}`;
    const known = observed.get(key);
    const retained = metadata.conversation_order;
    if (known === undefined || (typeof retained === 'number' && retained <= known)) continue;
    if (updated === messages) updated = [...messages];
    updated[index] = withMetadata(message, { conversation_order: known });
  }

  const phase1Entries: Array<{ index: number; order: number; ts: number | null }> = [];
  for (let index = 0; index < updated.length; index += 1) {
    const message = updated[index];
    const metadata = record(message.metadata);
    if (metadata.history_import) continue;
    const value = metadata.conversation_order;
    if (typeof value === 'number' && Number.isSafeInteger(value)) {
      phase1Entries.push({
        index,
        order: value,
        ts: messageTimestamp(metadata, message.role),
      });
    }
  }

  const anchorForTerminalUser = (index: number, ts: number | null): number => {
    if (ts !== null) {
      let prevOrder: number | undefined;
      let nextOrder: number | undefined;
      for (const entry of phase1Entries) {
        if (entry.ts === null) continue;
        if (entry.ts <= ts) {
          if (prevOrder === undefined || entry.order > prevOrder) prevOrder = entry.order;
        } else if (nextOrder === undefined || entry.order < nextOrder) {
          nextOrder = entry.order;
        }
      }
      if (prevOrder !== undefined || nextOrder !== undefined) {
        return nextOrder !== undefined
          ? Math.max((prevOrder ?? -1) + 0.5, nextOrder - 0.5)
          : prevOrder! + 0.5;
      }
    }
    let prevOrder: number | undefined;
    let nextOrder: number | undefined;
    for (let i = index - 1; i >= 0; i -= 1) {
      const match = phase1Entries.find((entry) => entry.index === i);
      if (match) {
        prevOrder = match.order;
        break;
      }
    }
    for (let i = index + 1; i < updated.length; i += 1) {
      const match = phase1Entries.find((entry) => entry.index === i);
      if (match) {
        nextOrder = match.order;
        break;
      }
    }
    if (nextOrder !== undefined) {
      return Math.max((prevOrder ?? -1) + 0.5, nextOrder - 0.5);
    }
    return prevOrder !== undefined ? prevOrder + 0.5 : 0;
  };

  const keys = updated.map((message, index): OrderKey => {
    const metadata = record(message.metadata);
    const value = metadata.conversation_order;
    const known = typeof value === 'number' && Number.isSafeInteger(value);
    const ts = messageTimestamp(metadata, message.role);
    if (metadata.history_import) {
      return { phase: 0, position: known ? value : 0, ts };
    }
    if (known) {
      return { phase: 1, position: value, ts };
    }
    if (isTerminalUserMessage(metadata, message)) {
      return { phase: 1, position: anchorForTerminalUser(index, ts), ts };
    }
    return { phase: 2, position: 0, ts };
  });

  const indexed = updated.map((message, index) => ({ message, key: keys[index] }));
  const compare = (
    left: { message: UIMessage; key: OrderKey },
    right: { message: UIMessage; key: OrderKey },
  ): number => {
    const a = left.key;
    const b = right.key;
    const phaseDiff = a.phase - b.phase;
    if (phaseDiff !== 0) return phaseDiff;
    const posDiff = a.position - b.position;
    if (posDiff !== 0) return posDiff;
    if (a.phase === 1 && a.ts !== null && b.ts !== null && a.ts !== b.ts) {
      return a.ts - b.ts;
    }
    return 0;
  };
  // Most writes only append text to a message whose position is unchanged.
  // Sort only when an observed native position actually changes the order.
  for (let index = 1; index < indexed.length; index += 1) {
    if (compare(indexed[index - 1], indexed[index]) > 0) {
      return [...indexed].sort(compare).map((item) => item.message);
    }
  }
  return updated;
}

export function responseMetadata(message: UIMessage): ResponseMetadata {
  return record(message.metadata) as ResponseMetadata;
}

/** Apply the adapter's withdrawals before a live message reaches any display. */
export function retractMessageParts(message: UIMessage): UIMessage {
  const retracted = new Set(responseMetadata(message).retracted_part_ids ?? []);
  if (retracted.size === 0) return message;
  return { ...message, parts: message.parts.filter((part) => {
    if (part.type !== 'text' && part.type !== 'reasoning') return true;
    const identity = record(part.providerMetadata?.astrabox).part_id;
    return typeof identity !== 'string' || !retracted.has(identity);
  }) };
}

export function inputMetadata(message: UIMessage): InputMetadata {
  return record(message.metadata) as InputMetadata;
}

/** A response that has not ended: still running, or paused at an interaction. */
export function isOpenResponse(message: UIMessage): boolean {
  if (message.role !== 'assistant') return false;
  const status = responseMetadata(message).status;
  return status === 'running' || status === 'waiting';
}

/** The newest response that has not ended, which a stream followed from history continues. */
export function lastOpenResponse(messages: readonly UIMessage[]): UIMessage | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (isOpenResponse(messages[index])) return messages[index];
  }
  return null;
}

/** The refusal recorded for an input, with its user action checked. */
export function inputFailure(message: UIMessage): InputFailure | null {
  if (message.role !== 'user') return null;
  const failure = inputMetadata(message).failure;
  if (!failure || typeof failure !== 'object') return null;
  return { ...failure, user_action: readUserAction(failure.user_action) };
}

export function withMetadata(message: UIMessage, metadata: Record<string, unknown>): UIMessage {
  return { ...message, metadata: { ...record(message.metadata), ...metadata } };
}

/** `message` in place of the one with its id, or after everything when there is none. */
export function upsertMessage(messages: readonly UIMessage[], message: UIMessage): UIMessage[] {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].id === message.id) {
      if (messages[index] === message) return messages as UIMessage[];
      const next = [...messages];
      next[index] = message;
      return next;
    }
  }
  return [...messages, message];
}

/** The messages with one of them changed; the same array when nothing matched or changed. */
export function updateMessages(
  messages: readonly UIMessage[],
  matches: (message: UIMessage) => boolean,
  update: (message: UIMessage) => UIMessage,
): UIMessage[] {
  let changed = false;
  const next = messages.map((message) => {
    if (!matches(message)) return message;
    const updated = update(message);
    if (updated !== message) changed = true;
    return updated;
  });
  return changed ? next : messages as UIMessage[];
}

/**
 * An older history page in front of the messages already shown.
 *
 * Pages are cut by the server's own cursor, so the older page ends where the
 * shown window begins; a message both carry is kept once, as shown.
 */
export function prependOlderMessages(
  existing: readonly UIMessage[],
  older: readonly UIMessage[],
): UIMessage[] {
  const shown = new Set(existing.map((message) => message.id));
  const added = older.filter((message) => !shown.has(message.id));
  return added.length === 0 ? existing as UIMessage[] : [...added, ...existing];
}

/**
 * The newest history window merged into the messages already shown.
 *
 * Messages older than the window stay as they are, and the window's own
 * messages older than the first one shown are left to paging while older
 * pages remain unloaded. Otherwise that prefix is retained: it can contain
 * an external input preceding the first response the stream showed.
 * Inside the window the history's version
 * wins, except for a message `keepShown` claims — one the stream is still
 * writing, which catches up on its own. Messages the window does not carry —
 * a reply that started after it was read, or a message this page could not
 * send — stay after it, in order.
 */
export function mergeLatestMessages(
  existing: readonly UIMessage[],
  latest: readonly UIMessage[],
  keepShown: (message: UIMessage) => boolean,
  hasOlderHistory: boolean,
): UIMessage[] {
  if (latest.length === 0) return existing as UIMessage[];
  if (existing.length === 0) return [...latest];
  const shownAt = new Map(existing.map((message, index) => [message.id, index]));
  const firstShown = hasOlderHistory ? latest.findIndex((message) => message.id === existing[0].id) : -1;
  const window = firstShown > 0 ? latest.slice(firstShown) : latest;
  const shared = window.findIndex((message) => shownAt.has(message.id));
  if (shared < 0) {
    // Nothing shown is history yet: the window goes before it.
    const ids = new Set(window.map((message) => message.id));
    return [...window, ...existing.filter((message) => !ids.has(message.id))];
  }
  const anchor = shownAt.get(window[shared].id) ?? 0;
  const windowIds = new Set(window.map((message) => message.id));
  return [
    ...existing.slice(0, anchor),
    ...window.map((message) => {
      const index = shownAt.get(message.id);
      const current = index === undefined ? undefined : existing[index];
      return current && keepShown(current) ? current : message;
    }),
    ...existing.slice(anchor).filter((message) => !windowIds.has(message.id)),
  ];
}

/**
 * Whether the newest window reaches the messages already shown, so merging it
 * leaves no gap: it carries one of them, or nothing is shown.
 */
export function latestPageJoins(existing: readonly UIMessage[], latest: readonly UIMessage[]): boolean {
  if (existing.length === 0 || latest.length === 0) return true;
  const shown = new Set(existing.map((message) => message.id));
  return latest.some((message) => shown.has(message.id));
}

/**
 * A file of a message this page is sending, shown from the bytes the page
 * holds: the session's history names the file once it has accepted the
 * message, and a reload shows that record instead.
 */
export interface LocalAttachment {
  kind: AttachmentKind;
  name: string;
  media_type: string;
  size: number;
  file: File;
}

/** A file a user message shows: one the session recorded, or one this page is still sending. */
export type MessageAttachment = SentAttachmentMeta | LocalAttachment;

export function isLocalAttachment(attachment: MessageAttachment): attachment is LocalAttachment {
  return 'file' in attachment && attachment.file instanceof Blob;
}

function readAttachment(value: unknown): MessageAttachment | null {
  const item = record(value);
  if (typeof item.name !== 'string') return null;
  const kind: AttachmentKind = item.kind === 'image' ? 'image' : 'file';
  const mediaType = typeof item.media_type === 'string' ? item.media_type : 'application/octet-stream';
  const size = typeof item.size === 'number' ? item.size : 0;
  if (item.file instanceof Blob) {
    return { kind, name: item.name, media_type: mediaType, size, file: item.file as File };
  }
  if (typeof item.attachment_id !== 'string' || !item.attachment_id) return null;
  return {
    attachment_id: item.attachment_id,
    kind,
    name: item.name,
    media_type: mediaType,
    size,
    path: typeof item.path === 'string' ? item.path : '',
    sent_inline: item.sent_inline === true,
  };
}

/** The files a user message carries (`metadata.attachments`), in the order sent. */
export function messageAttachments(message: UIMessage): MessageAttachment[] {
  if (message.role !== 'user') return [];
  const raw = record(message.metadata).attachments;
  if (!Array.isArray(raw)) return [];
  return raw.map(readAttachment).filter((item): item is MessageAttachment => item !== null);
}

/** The person's own message, as it is shown from the moment it is sent. */
export function userMessage(
  clientMessageId: string,
  text: string,
  files: readonly File[],
): UIMessage {
  const attachments: LocalAttachment[] = files.map((file) => ({
    kind: attachmentKind(file.type),
    name: file.name,
    media_type: file.type || 'application/octet-stream',
    size: file.size,
    file,
  }));
  return {
    id: clientMessageId,
    role: 'user',
    parts: text ? [{ type: 'text', text }] : [],
    metadata: attachments.length > 0 ? { attachments } : {},
  };
}

/** The text a user message carries. */
export function userMessageText(message: UIMessage): string {
  return message.parts
    .filter((part): part is { type: 'text'; text: string } => part.type === 'text')
    .map((part) => part.text)
    .join('');
}
