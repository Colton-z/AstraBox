import { describe, expect, it } from 'vitest';

import type { SessionRecord } from '../types';
import {
  canActivateSessionSandbox,
  shouldAutoActivateSessionOnEnter,
} from './sessionAuthority';

function makeAgentSession(overrides: Partial<SessionRecord> = {}): SessionRecord {
  return {
    session_id: 'session-1',
    user_id: 'user-1',
    state: 'READY',
    session_kind: 'agent_chat',
    agent_id: 'agent-1',
    runtime_unavailable: true,
    prewarm_enabled: false,
    ...overrides,
  };
}

describe('sessionAuthority activation helpers', () => {
  it('disables activation and auto-activation for a live agent_chat sandbox', () => {
    const session = makeAgentSession({
      sandbox_id: 'sb-1',
      runtime_unavailable: false,
      prewarm_enabled: true,
    });

    expect(canActivateSessionSandbox({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
    })).toBe(false);

    expect(shouldAutoActivateSessionOnEnter({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
      isStreaming: false,
      isSubmitted: false,
    })).toBe(false);
  });

  it('allows manual activation only when dormant without prewarm', () => {
    const session = makeAgentSession({
      runtime_unavailable: true,
      prewarm_enabled: false,
    });

    expect(canActivateSessionSandbox({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
    })).toBe(true);

    expect(shouldAutoActivateSessionOnEnter({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
      isStreaming: false,
      isSubmitted: false,
    })).toBe(false);
  });

  it('allows both manual and on-enter auto-activation when prewarm is enabled', () => {
    const session = makeAgentSession({
      runtime_unavailable: true,
      prewarm_enabled: true,
    });

    expect(canActivateSessionSandbox({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
    })).toBe(true);

    expect(shouldAutoActivateSessionOnEnter({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
      isStreaming: false,
      isSubmitted: false,
    })).toBe(true);
  });

  it('allows manual activation when SANDBOX_GONE was observed out of band', () => {
    const session = makeAgentSession({
      sandbox_id: 'sb-stale',
      runtime_unavailable: false,
      prewarm_enabled: false,
    });

    expect(canActivateSessionSandbox({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
      sandboxGoneDetected: true,
    })).toBe(true);
  });

  it('blocks activation for deleted agents, terminated sessions, busy/creating states, and pending interactions', () => {
    const session = makeAgentSession({
      runtime_unavailable: true,
      prewarm_enabled: true,
    });

    for (const overrides of [
      { isAgentRuntimeDeleted: true },
      { isTerminated: true },
      { hasPendingInteraction: true },
      { lifecycleState: 'creating' },
      { lifecycleState: 'busy' },
      { lifecycleState: 'recovery' },
    ]) {
      expect(canActivateSessionSandbox({
        session,
        lifecycleState: 'ready',
        isTerminated: false,
        isAgentRuntimeDeleted: false,
        hasPendingInteraction: false,
        ...overrides,
      })).toBe(false);

      expect(shouldAutoActivateSessionOnEnter({
        session,
        lifecycleState: 'ready',
        isTerminated: false,
        isAgentRuntimeDeleted: false,
        hasPendingInteraction: false,
        isStreaming: false,
        isSubmitted: false,
        ...overrides,
      })).toBe(false);
    }
  });

  it('allows manual activation for dormant assistant_chat without auto-activating on enter', () => {
    const session: SessionRecord = {
      session_id: 'assistant-1',
      user_id: 'user-1',
      state: 'READY',
      session_kind: 'assistant_chat',
      runtime_unavailable: true,
      prewarm_enabled: true,
    };

    expect(canActivateSessionSandbox({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
    })).toBe(true);

    expect(shouldAutoActivateSessionOnEnter({
      session,
      lifecycleState: 'ready',
      isTerminated: false,
      isAgentRuntimeDeleted: false,
      hasPendingInteraction: false,
      isStreaming: false,
      isSubmitted: false,
    })).toBe(false);
  });
});
