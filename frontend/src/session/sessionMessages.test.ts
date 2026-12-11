import { describe, expect, it } from 'vitest';
import type { UIMessage } from 'ai';
import { orderConversationMessages } from './sessionMessages';

function userMsg(
  id: string,
  {
    inputId = id,
    order,
    state = 'admitted',
    createdAt,
    failure,
  }: {
    inputId?: string;
    order?: number | null;
    state?: string;
    createdAt?: string;
    failure?: { code?: string; message?: string } | null;
  } = {},
): UIMessage {
  return {
    id,
    role: 'user',
    parts: [{ type: 'text', text: id }],
    metadata: {
      input_id: inputId,
      conversation_order: order ?? null,
      state,
      ...(createdAt !== undefined ? { created_at: createdAt } : {}),
      ...(failure !== undefined ? { failure } : {}),
    },
  } as unknown as UIMessage;
}

function assistantMsg(
  id: string,
  { order, startedAt }: { order?: number | null; startedAt?: string } = {},
): UIMessage {
  return {
    id,
    role: 'assistant',
    parts: [{ type: 'text', text: id }],
    metadata: {
      response_id: id,
      conversation_order: order ?? null,
      ...(startedAt !== undefined ? { started_at: startedAt } : {}),
    },
  } as unknown as UIMessage;
}

describe('orderConversationMessages', () => {
  it('keeps an earlier failed input without conversation_order ahead of later turns when timestamps exist', () => {
    const failedEarlier = userMsg('cm-failed', {
      inputId: 'in-failed',
      order: null,
      state: 'failed',
      createdAt: '2026-12-08T15:17:45.328Z',
      failure: { code: 'TURN_PREPARATION_USER_ACTION_REQUIRED', message: 'Authorize' },
    });
    const admittedLater = userMsg('cm-later', {
      inputId: 'in-later',
      order: 4,
      state: 'admitted',
      createdAt: '2026-12-08T15:23:19.378Z',
    });
    const reply = assistantMsg('resp-1', {
      order: 6,
      startedAt: '2026-12-08T15:23:20.000Z',
    });

    const ordered = orderConversationMessages([admittedLater, reply, failedEarlier], new Map());
    expect(ordered.map((m) => m.id)).toEqual(['cm-failed', 'cm-later', 'resp-1']);
  });

  it('anchors a failed input without timestamps relative to neighboring phase-1 messages', () => {
    const first = userMsg('cm-1', { inputId: 'in-1', order: 2, state: 'admitted' });
    const failedMid = userMsg('cm-failed-mid', {
      inputId: 'in-failed-mid',
      order: null,
      state: 'failed',
      failure: { code: 'INPUT_REFUSED', message: 'refused' },
    });
    const third = userMsg('cm-3', { inputId: 'in-3', order: 6, state: 'admitted' });
    const pendingTail = userMsg('cm-pending', { inputId: 'in-pending', order: null, state: 'pending' });

    const ordered = orderConversationMessages([first, failedMid, third, pendingTail], new Map());
    expect(ordered.map((m) => m.id)).toEqual(['cm-1', 'cm-failed-mid', 'cm-3', 'cm-pending']);
  });

  it('still places non-terminal pending inputs after observed messages', () => {
    const pendingEarlier = userMsg('cm-pending', { inputId: 'in-pending', order: null, state: 'pending' });
    const observedLater = userMsg('cm-ok', { inputId: 'in-ok', order: 2, state: 'admitted' });

    const ordered = orderConversationMessages([pendingEarlier, observedLater], new Map());
    expect(ordered.map((m) => m.id)).toEqual(['cm-ok', 'cm-pending']);
  });
});
