import { useCallback, useEffect, useRef, useState } from 'react';

import { listSessionChildRuns, type SessionChildRun } from '../../api';
import type { SessionRightPanelCapabilities, SessionRightPanelTab } from '../sessionCapabilities';
import { shouldPollChildRuns } from '../sessionPolling';
import { useSubagentRegistry } from './useSubagentRegistry';
import { keepsLastRead } from '../../hooks/useKeepCurrent';

// Owns the Session-scoped child-run read model and transcript-drawer selection.
// Root messages are deliberately absent: the backend projection is the sole
// lifecycle authority for both live updates and reload recovery. The list is
// read again whenever the conversation's stream carries a child-run part
// (`childRunRevision`), when a response ends, and on a timer while a child
// works with nothing on the stream.
export function useSubagentDrawer({
  sessionId,
  childRunRevision,
  rightPanelCaps,
  setRightTab,
  working,
  hasPendingInteraction,
}: {
  sessionId: string;
  childRunRevision: number;
  rightPanelCaps: SessionRightPanelCapabilities;
  setRightTab: (tab: SessionRightPanelTab) => void;
  working: boolean;
  hasPendingInteraction: boolean;
}) {
  const [childRuns, setChildRuns] = useState<SessionChildRun[]>([]);
  const [projectionError, setProjectionError] = useState<string | null>(null);
  const requestGeneration = useRef(0);
  const loadedSession = useRef<string | null>(null);
  const refreshInFlightRef = useRef<Promise<void> | null>(null);
  const workingRef = useRef({ sessionId, working });
  const subagentRegistry = useSubagentRegistry(childRuns);
  const [selectedChildRunId, setSelectedChildRunId] = useState<string | null>(null);

  const refreshChildRuns = useCallback(async () => {
    if (refreshInFlightRef.current) return refreshInFlightRef.current;
    const generation = ++requestGeneration.current;
    let pending: Promise<void> | null = null;
    pending = (async () => {
      try {
        const page = await listSessionChildRuns(sessionId);
        if (generation !== requestGeneration.current) return;
        setChildRuns(page.child_runs);
        loadedSession.current = sessionId;
        setProjectionError(null);
      } catch (error) {
        if (generation !== requestGeneration.current) return;
        const message = error instanceof Error ? error.message : String(error);
        if (!keepsLastRead(error, { background: true }, loadedSession.current === sessionId)) {
          setProjectionError(message);
        }
        throw error;
      } finally {
        if (refreshInFlightRef.current === pending) {
          refreshInFlightRef.current = null;
        }
      }
    })();
    refreshInFlightRef.current = pending;
    return pending;
  }, [sessionId]);

  useEffect(() => {
    const reconnect = () => { void refreshChildRuns().catch(() => {}); };
    window.addEventListener('online', reconnect);
    return () => window.removeEventListener('online', reconnect);
  }, [refreshChildRuns]);

  useEffect(() => {
    requestGeneration.current += 1;
    refreshInFlightRef.current = null;
    loadedSession.current = null;
    setChildRuns([]);
    setProjectionError(null);
    setSelectedChildRunId(null);
  }, [sessionId]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void refreshChildRuns().catch(() => {});
    }, 100);
    return () => window.clearTimeout(timer);
  }, [childRunRevision, refreshChildRuns]);

  useEffect(() => {
    const previous = workingRef.current;
    workingRef.current = { sessionId, working };
    // A response that ends may have ended its children with it.
    if (previous.sessionId === sessionId && previous.working && !working) {
      void refreshChildRuns().catch(() => {});
    }
  }, [refreshChildRuns, sessionId, working]);

  const openSubagent = useCallback(
    (childRunId: string) => {
      setSelectedChildRunId(childRunId);
      if (rightPanelCaps.tabs.includes('tasks')) {
        setRightTab('tasks');
      }
    },
    [rightPanelCaps, setRightTab],
  );

  useEffect(() => {
    if (!shouldPollChildRuns({
      liveSubagentCount: subagentRegistry.liveCount,
      working,
      hasPendingInteraction,
    })) {
      return;
    }
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      if (cancelled) return;
      if (document.visibilityState === 'visible' && navigator.onLine !== false) {
        await refreshChildRuns().catch(() => {});
      }
      if (cancelled) return;
      timer = window.setTimeout(() => { void poll(); }, 15000);
    };
    const onVisibility = () => {
      if (!cancelled && document.visibilityState === 'visible' && navigator.onLine !== false) {
        void refreshChildRuns().catch(() => {});
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    timer = window.setTimeout(() => { void poll(); }, 15000);
    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', onVisibility);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [
    hasPendingInteraction,
    refreshChildRuns,
    subagentRegistry.liveCount,
    working,
  ]);

  return {
    subagentRegistry,
    projectionError,
    refreshChildRuns,
    selectedChildRunId,
    setSelectedChildRunId,
    openSubagent,
  };
}
