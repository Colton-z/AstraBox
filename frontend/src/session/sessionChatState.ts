import type { UIMessage } from 'ai';
import type { PendingInteraction, SentAttachmentRef, SessionRecord, UserAction } from '../types';
import type { HistoryWindow } from './historyPages';
import type { ConversationItem } from './conversationTimeline';
import { hasRuntimeProtocolError } from './sessionAuthority';
import { inputFailure } from './sessionMessages';

/** A message this page sent that the session has not accepted (yet). */
export interface UnsentMessage {
  status: 'sending' | 'failed';
  error?: string;
  /** The session refused this message for good: sending it again is a new message. */
  resendAsNew?: boolean;
  userAction?: UserAction | null;
  text: string;
  /** The files the message carries, held so a message sent again can upload them again. */
  files: File[];
  /**
   * How the message names its files once an attempt has uploaded them.
   * Sending the same message again names the same files rather than
   * uploading them twice; absent until an upload succeeds.
   */
  attachments?: SentAttachmentRef[];
}

export interface PendingStop {
  requestId: number;
  responseIds: readonly string[];
}

export interface PagingState {
  firstItemIndex: number;
  hasMore: boolean;
  nextCursor: string | null;
  loadingMore: boolean;
  loadMoreError: string | null;
}

export interface SessionChatState {
  followFrom: { seq: number };
  writing: string | null;
  endedAhead: boolean;
  unsent: ReadonlyMap<string, UnsentMessage>;
  resentFrom: ReadonlyMap<string, string>;
  sendsInFlight: number;
  liveInteraction: PendingInteraction | null;
  closedInteractions: ReadonlySet<string>;
  interactionSubmitting: boolean;
  stopping: PendingStop | null;
  streamTrouble: boolean;
  childRunRevision: number;
  paging: PagingState;
}

export type SessionChatAction =
  | {
      type: 'HISTORY_MERGE_APPLIED';
      addedBeforeFirst: number;
      windowHasMore: boolean;
      windowNextCursor: string | null;
    }
  | {
      type: 'HISTORY_RESTARTED';
      outputSeq: number;
      pendingInteraction: PendingInteraction | null;
    }
  | { type: 'HISTORY_OLDER_START' }
  | {
      type: 'HISTORY_OLDER_SUCCESS';
      added: number;
      hasMore: boolean;
      nextCursor: string | null;
    }
  | { type: 'HISTORY_OLDER_ERROR'; error: string }
  | { type: 'RESPONSE_STARTED'; messageId: string }
  | { type: 'RESPONSE_PAUSED' }
  | { type: 'RESPONSE_ENDED'; messageId: string }
  | { type: 'ENDED_AHEAD_CLEARED' }
  | {
      type: 'SEND_START';
      clientMessageId: string;
      text: string;
      files: File[];
      attachments?: SentAttachmentRef[];
    }
  | { type: 'SEND_ACCEPTED'; clientMessageId: string }
  | { type: 'SEND_FAILED'; clientMessageId: string; entry: UnsentMessage }
  | { type: 'SEND_SETTLED' }
  | { type: 'UNSENT_REMOVED'; clientMessageId: string }
  | { type: 'MESSAGE_RESENT'; sourceMessageId: string; resentClientMessageId: string }
  | { type: 'INTERACTION_OPENED'; interaction: PendingInteraction }
  | { type: 'INTERACTION_CLOSED'; interactionIds: readonly string[] }
  | { type: 'INTERACTION_SUBMIT_START' }
  | { type: 'INTERACTION_SUBMIT_END' }
  | { type: 'STOP_REQUESTED'; request: PendingStop }
  | { type: 'STOP_CLEARED'; requestId: number }
  | { type: 'STOP_RESPONSE_ENDED'; responseId: string }
  | { type: 'STREAM_CONNECTED' }
  | { type: 'STREAM_TROUBLE' }
  | { type: 'CHILD_RUNS_CHANGED' };

export function createInitialSessionChatState(
  history: Pick<HistoryWindow, 'hasMore' | 'nextCursor' | 'pendingInteraction'> & { outputSeq: number },
  firstItemIndex: number,
): SessionChatState {
  return {
    followFrom: { seq: history.outputSeq },
    writing: null,
    endedAhead: false,
    unsent: new Map(),
    resentFrom: new Map(),
    sendsInFlight: 0,
    liveInteraction: history.pendingInteraction,
    closedInteractions: new Set(),
    interactionSubmitting: false,
    stopping: null,
    streamTrouble: false,
    childRunRevision: 0,
    paging: {
      firstItemIndex,
      hasMore: history.hasMore,
      nextCursor: history.nextCursor,
      loadingMore: false,
      loadMoreError: null,
    },
  };
}

function reconcileStoppingOnStart(stopping: PendingStop | null, messageId: string): PendingStop | null {
  if (!stopping) return stopping;
  if (stopping.responseIds.length === 0) return { ...stopping, responseIds: [messageId] };
  return stopping.responseIds.includes(messageId) ? stopping : null;
}

function reconcileStoppingOnEnd(stopping: PendingStop | null, responseId: string): PendingStop | null {
  if (!stopping) return stopping;
  const remaining = stopping.responseIds.filter((id) => id !== responseId);
  if (remaining.length === 0) return null;
  return remaining.length === stopping.responseIds.length ? stopping : { ...stopping, responseIds: remaining };
}

/** Pure transition function for all non-transcript session chat runtime state. */
export function sessionChatReducer(
  state: SessionChatState,
  action: SessionChatAction,
): SessionChatState {
  switch (action.type) {
    case 'HISTORY_MERGE_APPLIED': {
      let nextPaging = state.paging;
      if (action.addedBeforeFirst > 0) {
        nextPaging = { ...nextPaging, firstItemIndex: nextPaging.firstItemIndex - action.addedBeforeFirst };
      }
      if (nextPaging.nextCursor === null && !nextPaging.hasMore) {
        nextPaging = {
          ...nextPaging,
          hasMore: action.windowHasMore,
          nextCursor: action.windowNextCursor,
        };
      }
      return nextPaging === state.paging ? state : { ...state, paging: nextPaging };
    }
    case 'HISTORY_RESTARTED':
      return {
        ...state,
        liveInteraction: action.pendingInteraction,
        writing: null,
        followFrom: { seq: action.outputSeq },
      };
    case 'HISTORY_OLDER_START':
      return {
        ...state,
        paging: { ...state.paging, loadingMore: true, loadMoreError: null },
      };
    case 'HISTORY_OLDER_SUCCESS':
      return {
        ...state,
        paging: {
          ...state.paging,
          firstItemIndex: state.paging.firstItemIndex - action.added,
          hasMore: action.hasMore,
          nextCursor: action.nextCursor,
          loadingMore: false,
        },
      };
    case 'HISTORY_OLDER_ERROR':
      return {
        ...state,
        paging: { ...state.paging, loadingMore: false, loadMoreError: action.error },
      };
    case 'RESPONSE_STARTED':
      return {
        ...state,
        writing: action.messageId,
        endedAhead: false,
        stopping: reconcileStoppingOnStart(state.stopping, action.messageId),
      };
    case 'RESPONSE_PAUSED':
      return state.writing === null ? state : { ...state, writing: null };
    case 'RESPONSE_ENDED':
      return {
        ...state,
        writing: state.writing === action.messageId ? null : state.writing,
        endedAhead: true,
      };
    case 'ENDED_AHEAD_CLEARED':
      return state.endedAhead ? { ...state, endedAhead: false } : state;
    case 'SEND_START': {
      const nextUnsent = new Map(state.unsent);
      nextUnsent.set(action.clientMessageId, {
        status: 'sending',
        text: action.text,
        files: action.files,
        ...(action.attachments ? { attachments: action.attachments } : {}),
      });
      return {
        ...state,
        sendsInFlight: state.sendsInFlight + 1,
        unsent: nextUnsent,
      };
    }
    case 'SEND_ACCEPTED': {
      if (!state.unsent.has(action.clientMessageId)) return state;
      const nextUnsent = new Map(state.unsent);
      nextUnsent.delete(action.clientMessageId);
      return { ...state, unsent: nextUnsent };
    }
    case 'SEND_FAILED': {
      const nextUnsent = new Map(state.unsent);
      nextUnsent.set(action.clientMessageId, action.entry);
      return { ...state, unsent: nextUnsent };
    }
    case 'SEND_SETTLED':
      return { ...state, sendsInFlight: Math.max(0, state.sendsInFlight - 1) };
    case 'UNSENT_REMOVED': {
      let nextUnsent = state.unsent;
      if (state.unsent.get(action.clientMessageId)?.status === 'failed') {
        const copy = new Map(state.unsent);
        copy.delete(action.clientMessageId);
        nextUnsent = copy;
      }
      let nextResent = state.resentFrom;
      for (const [sourceId, resentId] of state.resentFrom) {
        if (resentId === action.clientMessageId) {
          if (nextResent === state.resentFrom) nextResent = new Map(state.resentFrom);
          (nextResent as Map<string, string>).delete(sourceId);
        }
      }
      if (nextUnsent === state.unsent && nextResent === state.resentFrom) return state;
      return { ...state, unsent: nextUnsent, resentFrom: nextResent };
    }
    case 'MESSAGE_RESENT': {
      const nextResent = new Map(state.resentFrom);
      nextResent.set(action.sourceMessageId, action.resentClientMessageId);
      return { ...state, resentFrom: nextResent };
    }
    case 'INTERACTION_OPENED':
      return { ...state, liveInteraction: action.interaction };
    case 'INTERACTION_CLOSED': {
      let nextClosed: Set<string> | null = null;
      for (const id of action.interactionIds) {
        if (!state.closedInteractions.has(id)) {
          if (!nextClosed) nextClosed = new Set(state.closedInteractions);
          nextClosed.add(id);
        }
      }
      return nextClosed ? { ...state, closedInteractions: nextClosed } : state;
    }
    case 'INTERACTION_SUBMIT_START':
      return state.interactionSubmitting ? state : { ...state, interactionSubmitting: true };
    case 'INTERACTION_SUBMIT_END':
      return state.interactionSubmitting ? { ...state, interactionSubmitting: false } : state;
    case 'STOP_REQUESTED':
      return { ...state, stopping: action.request };
    case 'STOP_CLEARED':
      return state.stopping?.requestId === action.requestId ? { ...state, stopping: null } : state;
    case 'STOP_RESPONSE_ENDED': {
      const nextStopping = reconcileStoppingOnEnd(state.stopping, action.responseId);
      return nextStopping === state.stopping ? state : { ...state, stopping: nextStopping };
    }
    case 'STREAM_CONNECTED':
      return state.streamTrouble ? { ...state, streamTrouble: false } : state;
    case 'STREAM_TROUBLE':
      return state.streamTrouble ? state : { ...state, streamTrouble: true };
    case 'CHILD_RUNS_CHANGED':
      return { ...state, childRunRevision: state.childRunRevision + 1 };
    default:
      return state;
  }
}

export function selectPendingInteraction(
  state: Pick<SessionChatState, 'liveInteraction' | 'closedInteractions'>,
  session: Pick<SessionRecord, 'pending_interaction'>,
): PendingInteraction | null {
  for (const candidate of [state.liveInteraction, session.pending_interaction ?? null]) {
    if (candidate && !state.closedInteractions.has(candidate.interaction_id)) return candidate;
  }
  return null;
}

export function selectWritingMessageId(
  state: Pick<SessionChatState, 'writing' | 'endedAhead'>,
  session: SessionRecord,
): string | null {
  if (hasRuntimeProtocolError(session)) return null;
  const runningByAccount = session.state === 'PROCESSING' && !state.endedAhead
    ? session.current_responses?.find((response) => response.status === 'running')?.response_id ?? null
    : null;
  return state.writing ?? runningByAccount;
}

export function selectIsWorking(
  state: Pick<SessionChatState, 'writing' | 'endedAhead'>,
  session: SessionRecord,
  heldInputIds: ReadonlySet<string>,
): boolean {
  return !hasRuntimeProtocolError(session) && (
    state.writing !== null
    || (session.state === 'PROCESSING' && !(state.endedAhead && heldInputIds.size === 0))
  );
}

export function selectResentMessageIds(
  state: Pick<SessionChatState, 'resentFrom'>,
): ReadonlySet<string> {
  return new Set(state.resentFrom.keys());
}

/** Identify failed user messages superseded by later non-failed conversation progress. */
export function selectSupersededFailureIds(
  timeline: readonly Pick<ConversationItem, 'message'>[],
  unsent?: ReadonlyMap<string, Pick<UnsentMessage, 'status'>>,
): ReadonlySet<string> {
  const superseded = new Set<string>();
  let seenLaterProgress = false;
  for (let index = timeline.length - 1; index >= 0; index -= 1) {
    const message: UIMessage = timeline[index].message;
    const isFailedUser = message.role === 'user'
      && (Boolean(inputFailure(message)) || unsent?.get(message.id)?.status === 'failed');
    if (isFailedUser) {
      if (seenLaterProgress) superseded.add(message.id);
    } else {
      seenLaterProgress = true;
    }
  }
  return superseded;
}
