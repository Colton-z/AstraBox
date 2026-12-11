// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import type { UIMessage } from 'ai';

import i18n from '../../i18n';
import { SessionSendContext, UserMessageStatus, type SessionSendState } from './UserMessageStatus';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});

afterEach(cleanup);

function failedMessage(id = 'cm-failed'): UIMessage {
  return {
    id,
    role: 'user',
    parts: [{ type: 'text', text: 'hello' }],
    metadata: {
      input_id: 'in-failed',
      state: 'failed',
      failure: {
        code: 'TURN_PREPARATION_USER_ACTION_REQUIRED',
        message: 'Authorize this Agent before sending messages.',
      },
    },
  } as unknown as UIMessage;
}

function sendState(overrides: Partial<SessionSendState> = {}): SessionSendState {
  return {
    unsent: new Map(),
    heldInputIds: new Set(),
    resentMessageIds: new Set(),
    canSend: true,
    retryUnsent: vi.fn(),
    removeUnsent: vi.fn(),
    sendAgain: vi.fn(),
    ...overrides,
  };
}

describe('UserMessageStatus failure convergence', () => {
  it('shows the failure alert and Send again button when the failure is active at the tail', () => {
    render(
      <SessionSendContext.Provider value={sendState()}>
        <UserMessageStatus message={failedMessage()} />
      </SessionSendContext.Provider>,
    );

    const failure = screen.getByTestId('user-message-failure');
    expect(failure.textContent).toContain('Authorize this Agent before sending messages.');
    expect(screen.getByRole('button', { name: 'Send again' })).toBeTruthy();
  });

  it('collapses to a quiet resent status after Send again is triggered', () => {
    render(
      <SessionSendContext.Provider value={sendState({ resentMessageIds: new Set(['cm-failed']) })}>
        <UserMessageStatus message={failedMessage()} failureSuperseded />
      </SessionSendContext.Provider>,
    );

    expect(screen.getByTestId('user-message-resent').textContent).toBe('Resent');
    expect(screen.queryByTestId('user-message-failure')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Send again' })).toBeNull();
  });

  it('collapses a historical failed message to a quiet settled line once later turns exist', () => {
    render(
      <SessionSendContext.Provider value={sendState()}>
        <UserMessageStatus message={failedMessage()} failureSuperseded />
      </SessionSendContext.Provider>,
    );

    const settled = screen.getByTestId('user-message-failure-settled');
    expect(settled.textContent).toContain('Not delivered: Authorize this Agent before sending messages.');
    expect(screen.queryByTestId('user-message-failure')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Send again' })).toBeNull();
  });
});
