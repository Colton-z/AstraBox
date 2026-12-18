import { describe, expect, it } from 'vitest';
import type { UIMessage } from 'ai';
import type { PendingInteraction, SessionRecord } from '../types';
import {
  createInitialSessionChatState,
  selectIsWorking,
  selectPendingInteraction,
  selectResentMessageIds,
  selectSupersededFailureIds,
  selectWritingMessageId,
  sessionChatReducer,
} from './sessionChatState';

function makeSession(overrides: Partial<SessionRecord> = {}): SessionRecord {
  return {
    session_id: 'sess-1',
    user_id: 'u-1',
    title: 'Test',
    state: 'READY',
    model_name: 'claude-opus-5',
    created_at: '2026-12-08T10:00:00Z',
    updated_at: '2026-12-08T10:00:00Z',
    ...overrides,
  } as SessionRecord;
}

describe('sessionChatReducer and selectors', () => {
  it('tracks response lifecycle transitions alongside stopping reconciliation', () => {
    let state = createInitialSessionChatState(
      { hasMore: false, nextCursor: null, pendingInteraction: null, outputSeq: 4 },
      100_000,
    );

    state = sessionChatReducer(state, {
      type: 'STOP_REQUESTED',
      request: { requestId: 1, responseIds: [] },
    });
    expect(state.stopping?.responseIds).toEqual([]);

    state = sessionChatReducer(state, { type: 'RESPONSE_STARTED', messageId: 'resp-1' });
    expect(state.writing).toBe('resp-1');
    expect(state.endedAhead).toBe(false);
    expect(state.stopping?.responseIds).toEqual(['resp-1']);

    const processing = makeSession({
      state: 'PROCESSING',
      current_responses: [{ response_id: 'resp-1', status: 'running' }] as never,
    });
    expect(selectWritingMessageId(state, processing)).toBe('resp-1');
    expect(selectIsWorking(state, processing, new Set())).toBe(true);

    state = sessionChatReducer(state, { type: 'RESPONSE_PAUSED' });
    expect(state.writing).toBeNull();

    state = sessionChatReducer(state, { type: 'RESPONSE_STARTED', messageId: 'resp-1' });
    state = sessionChatReducer(state, { type: 'RESPONSE_ENDED', messageId: 'resp-1' });
    expect(state.writing).toBeNull();
    expect(state.endedAhead).toBe(true);
    expect(selectWritingMessageId(state, processing)).toBeNull();
    expect(selectIsWorking(state, processing, new Set())).toBe(false);
    expect(selectIsWorking(state, processing, new Set(['in-queued']))).toBe(true);

    state = sessionChatReducer(state, { type: 'STOP_RESPONSE_ENDED', responseId: 'resp-1' });
    expect(state.stopping).toBeNull();

    state = sessionChatReducer(state, { type: 'ENDED_AHEAD_CLEARED' });
    expect(state.endedAhead).toBe(false);
  });

  it('keeps send/resend/removal state atomic and rolls back resentFrom on UNSENT_REMOVED', () => {
    let state = createInitialSessionChatState(
      { hasMore: true, nextCursor: 'cur-1', pendingInteraction: null, outputSeq: 1 },
      100_000,
    );

    state = sessionChatReducer(state, {
      type: 'MESSAGE_RESENT',
      sourceMessageId: 'cm-failed-old',
      resentClientMessageId: 'cm-new-1',
    });
    expect(selectResentMessageIds(state)).toEqual(new Set(['cm-failed-old']));

    const file = new File(['a,b'], 'table.csv', { type: 'text/csv' });
    state = sessionChatReducer(state, {
      type: 'SEND_START',
      clientMessageId: 'cm-new-1',
      text: 'retry',
      files: [file],
    });
    expect(state.sendsInFlight).toBe(1);
    expect(state.unsent.get('cm-new-1')).toEqual({ status: 'sending', text: 'retry', files: [file] });

    const attachments = [{ attachment_id: 'att-1', kind: 'file' as const }];
    state = sessionChatReducer(state, {
      type: 'SEND_FAILED',
      clientMessageId: 'cm-new-1',
      entry: { status: 'failed', error: 'Network error', text: 'retry', files: [file], attachments },
    });
    expect(state.unsent.get('cm-new-1')?.attachments).toBe(attachments);
    // A retry of the same message names the files the failed attempt uploaded.
    state = sessionChatReducer(state, {
      type: 'SEND_START',
      clientMessageId: 'cm-new-1',
      text: 'retry',
      files: [file],
      attachments,
    });
    expect(state.unsent.get('cm-new-1')).toEqual({ status: 'sending', text: 'retry', files: [file], attachments });
    state = sessionChatReducer(state, { type: 'SEND_SETTLED' });
    state = sessionChatReducer(state, {
      type: 'SEND_FAILED',
      clientMessageId: 'cm-new-1',
      entry: { status: 'failed', error: 'Network error', text: 'retry', files: [file], attachments },
    });
    state = sessionChatReducer(state, { type: 'SEND_SETTLED' });
    expect(state.sendsInFlight).toBe(0);

    state = sessionChatReducer(state, { type: 'UNSENT_REMOVED', clientMessageId: 'cm-new-1' });
    expect(state.unsent.has('cm-new-1')).toBe(false);
    expect(selectResentMessageIds(state).size).toBe(0);
  });

  it('handles paging restarts, older-page indexing, and pending interaction closure', () => {
    const opened = {
      interaction_id: 'int-1',
      response_id: 'resp-1',
      presentation: 'questionnaire',
    } as unknown as PendingInteraction;

    let state = createInitialSessionChatState(
      { hasMore: true, nextCursor: 'cur-1', pendingInteraction: opened, outputSeq: 10 },
      100_000,
    );
    expect(selectPendingInteraction(state, makeSession())).toEqual(opened);

    state = sessionChatReducer(state, { type: 'HISTORY_OLDER_START' });
    expect(state.paging.loadingMore).toBe(true);
    state = sessionChatReducer(state, {
      type: 'HISTORY_OLDER_SUCCESS',
      added: 4,
      hasMore: false,
      nextCursor: null,
    });
    expect(state.paging.firstItemIndex).toBe(99_996);
    expect(state.paging.hasMore).toBe(false);

    state = sessionChatReducer(state, { type: 'INTERACTION_CLOSED', interactionIds: ['int-1'] });
    expect(selectPendingInteraction(state, makeSession({ pending_interaction: opened }))).toBeNull();

    state = sessionChatReducer(state, {
      type: 'HISTORY_RESTARTED',
      outputSeq: 22,
      pendingInteraction: null,
    });
    expect(state.followFrom).toEqual({ seq: 22 });
    expect(state.liveInteraction).toBeNull();
  });

  it('marks earlier failed user messages as superseded only when later progress exists', () => {
    const failed = {
      id: 'cm-1',
      role: 'user',
      parts: [{ type: 'text', text: 'first' }],
      metadata: { state: 'failed', failure: { code: 'AUTH', message: 'Authorize' } },
    } as unknown as UIMessage;
    const ok = {
      id: 'cm-2',
      role: 'user',
      parts: [{ type: 'text', text: 'second' }],
      metadata: { state: 'admitted' },
    } as unknown as UIMessage;

    expect(selectSupersededFailureIds([{ message: failed }])).toEqual(new Set());
    expect(selectSupersededFailureIds([{ message: failed }, { message: ok }])).toEqual(new Set(['cm-1']));
  });
});
