// @vitest-environment jsdom
import { cleanup, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  markSessionRead: vi.fn(),
}));

vi.mock('@/api', () => api);

import { useMarkSessionRead } from './useMarkSessionRead';
import { useSessionBootstrapEffects } from './useSessionBootstrapEffects';

describe('useMarkSessionRead', () => {
  beforeEach(() => {
    api.markSessionRead.mockResolvedValue({});
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('does not re-fire when lastOutputAt settles from undefined to null', () => {
    const { rerender, unmount } = renderHook(
      ({ lastOutputAt }: { lastOutputAt: string | null | undefined }) =>
        useMarkSessionRead('session-1', lastOutputAt),
      { initialProps: { lastOutputAt: undefined as string | null | undefined } },
    );
    expect(api.markSessionRead).toHaveBeenCalledTimes(1);

    rerender({ lastOutputAt: null });
    expect(api.markSessionRead).toHaveBeenCalledTimes(1);

    rerender({ lastOutputAt: '2026-12-04T00:00:01Z' });
    expect(api.markSessionRead).toHaveBeenCalledTimes(3);

    unmount();
    expect(api.markSessionRead).toHaveBeenCalledTimes(4);
  });
});

describe('useSessionBootstrapEffects', () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it('ignores startup_progress ticks while still reacting to state/title/availability changes', () => {
    const onSessionChanged = vi.fn().mockResolvedValue(undefined);
    const lifecycle = {
      session: null,
      error: null,
      refresh: vi.fn().mockResolvedValue(undefined),
    } as never;

    const baseSession = {
      session_id: 'session-1',
      state: 'CREATING',
      title: 'Warm test',
      startup_progress: 'resolving_agent',
      runtime_unavailable: false,
    };

    const { rerender } = renderHook(
      ({ effectiveSession }: { effectiveSession: unknown }) =>
        useSessionBootstrapEffects({
          sessionId: 'session-1',
          effectiveSession: effectiveSession as never,
          lifecycle,
          onSessionChanged,
        }),
      { initialProps: { effectiveSession: baseSession as unknown } },
    );
    expect(onSessionChanged).toHaveBeenCalledTimes(1);

    rerender({
      effectiveSession: {
        ...baseSession,
        startup_progress: 'provisioning_container',
      },
    });
    expect(onSessionChanged).toHaveBeenCalledTimes(1);

    rerender({
      effectiveSession: {
        ...baseSession,
        state: 'READY',
        startup_progress: null,
      },
    });
    expect(onSessionChanged).toHaveBeenCalledTimes(2);
  });
});
