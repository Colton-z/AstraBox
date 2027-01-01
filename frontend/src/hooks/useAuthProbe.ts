import {
  createContext,
  createElement,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';

import { probeAuthSession, type AuthProbe } from '@/api';

export type AuthProbeState = {
  probe: AuthProbe | null;
  retry: () => void;
  refresh: () => Promise<AuthProbe>;
};

export const AuthProbeContext = createContext<AuthProbeState | null>(null);

/**
 * Shared auth probe provider mounted above the router so every route
 * (console, login, settings, cloud extension pages) shares one session state
 * and refreshes without full-page reloads.
 */
export function AuthProbeProvider({
  children,
  initialProbe,
  onProbeUpdated,
}: {
  children: ReactNode;
  initialProbe?: AuthProbe | null;
  onProbeUpdated?: (next: AuthProbe) => void;
}) {
  const [probe, setProbe] = useState<AuthProbe | null>(initialProbe ?? null);
  const [attempt, setAttempt] = useState(0);
  const seqRef = useRef(0);
  const seededRef = useRef(initialProbe !== undefined && initialProbe !== null);

  useEffect(() => {
    if (initialProbe !== undefined && initialProbe !== null && !seededRef.current) {
      seededRef.current = true;
      setProbe(initialProbe);
    }
  }, [initialProbe]);

  useEffect(() => {
    if (seededRef.current && attempt === 0) return;
    const seq = ++seqRef.current;
    const controller = new AbortController();
    void probeAuthSession(controller.signal).then((result) => {
      if (!controller.signal.aborted && seqRef.current === seq) {
        setProbe(result);
        onProbeUpdated?.(result);
      }
    }).catch(() => {
      if (!controller.signal.aborted && seqRef.current === seq) {
        const errProbe: AuthProbe = { mode: 'error' };
        setProbe(errProbe);
        onProbeUpdated?.(errProbe);
      }
    });
    return () => controller.abort();
  }, [attempt, onProbeUpdated]);

  const retry = useCallback(() => {
    seededRef.current = false;
    setProbe(null);
    setAttempt((value) => value + 1);
  }, []);

  const refresh = useCallback(async (): Promise<AuthProbe> => {
    const seq = ++seqRef.current;
    const result = await probeAuthSession();
    if (seqRef.current === seq) {
      seededRef.current = true;
      setProbe(result);
      onProbeUpdated?.(result);
    }
    return result;
  }, [onProbeUpdated]);

  const state = useMemo(() => ({ probe, retry, refresh }), [probe, retry, refresh]);
  return createElement(AuthProbeContext.Provider, { value: state }, children);
}

/**
 * Read the shared auth probe when inside `AuthProbeProvider`, otherwise fall
 * back to a local probe (keeps isolated unit tests self-contained).
 */
export function useAuthProbe(): AuthProbeState {
  const shared = useContext(AuthProbeContext);
  const [localProbe, setLocalProbe] = useState<AuthProbe | null>(null);
  const [attempt, setAttempt] = useState(0);
  const seqRef = useRef(0);

  useEffect(() => {
    if (shared !== null) return;
    const seq = ++seqRef.current;
    const controller = new AbortController();
    void probeAuthSession(controller.signal).then((result) => {
      if (!controller.signal.aborted && seqRef.current === seq) setLocalProbe(result);
    }).catch(() => {
      if (!controller.signal.aborted && seqRef.current === seq) setLocalProbe({ mode: 'error' });
    });
    return () => controller.abort();
  }, [shared, attempt]);

  const localRetry = useCallback(() => {
    setLocalProbe(null);
    setAttempt((value) => value + 1);
  }, []);

  const localRefresh = useCallback(async (): Promise<AuthProbe> => {
    const seq = ++seqRef.current;
    const result = await probeAuthSession();
    if (seqRef.current === seq) {
      setLocalProbe(result);
    }
    return result;
  }, []);

  const localState = useMemo(
    () => ({ probe: localProbe, retry: localRetry, refresh: localRefresh }),
    [localProbe, localRetry, localRefresh],
  );

  return shared ?? localState;
}

export function useOptionalAuthProbe(): AuthProbeState | null {
  return useContext(AuthProbeContext);
}
