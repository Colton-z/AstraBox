import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useLocation, useSearchParams } from '@/router/navigation';

import {
  probeAuthSession,
  type AuthProbe,
  type AuthSessionLinks,
  type AuthSettingsExtension,
} from '@/api';
import { useOptionalAuthProbe } from '@/hooks/useAuthProbe';
import { preloadSettingsExtension } from './SettingsExtensionPanel';
import { SettingsDialog } from './SettingsDialog';

export type SettingsContextValue = {
  isOpen: boolean;
  activeSection: string;
  activeSubTab: string | null;
  search: string;
  openSettings: (section?: string, subTab?: string) => void;
  closeSettings: () => void;
  settingsExtension: AuthSettingsExtension | undefined;
  authLinks: AuthSessionLinks | undefined;
  hasAuthSession: boolean;
  authResolved: boolean;
};

const SettingsContext = createContext<SettingsContextValue | null>(null);

function normalizeSectionId(raw: string | null | undefined): string {
  const value = (raw ?? '').trim().toLowerCase();
  return value;
}

export function SettingsProvider({ children }: { children: ReactNode }) {
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const sharedAuth = useOptionalAuthProbe();
  const hasSharedAuth = sharedAuth !== null;
  const [localProbe, setLocalProbe] = useState<AuthProbe | null>(null);
  const [localResolved, setLocalResolved] = useState(false);

  useEffect(() => {
    if (hasSharedAuth) return;
    const controller = new AbortController();
    void probeAuthSession(controller.signal)
      .then((probe) => {
        if (controller.signal.aborted) return;
        setLocalProbe(probe);
        setLocalResolved(true);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setLocalResolved(true);
        }
      });
    return () => controller.abort();
  }, [hasSharedAuth]);

  const effectiveProbe = hasSharedAuth ? sharedAuth.probe : localProbe;
  const authResolved = hasSharedAuth ? sharedAuth.probe !== null : localResolved;
  const hasAuthSession = effectiveProbe?.mode === 'signed-in';
  const authLinks = effectiveProbe?.mode === 'signed-in' ? effectiveProbe.links : undefined;
  const settingsExtension =
    effectiveProbe?.mode === 'signed-in' ? effectiveProbe.settings_extension : undefined;

  useEffect(() => {
    if (!settingsExtension) return;
    preloadSettingsExtension(settingsExtension);
  }, [settingsExtension]);

  const rawSection = normalizeSectionId(searchParams.get('settings'));
  const isOpen = rawSection.length > 0;
  const activeSection = rawSection || 'general';
  const activeSubTab = searchParams.get('tab');

  const openSettings = useCallback(
    (section = 'general', subTab?: string) => {
      const target = normalizeSectionId(section) || 'general';
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          const prevSection = normalizeSectionId(prev.get('settings'));
          next.set('settings', target);
          if (subTab !== undefined) {
            if (subTab) next.set('tab', subTab);
            else next.delete('tab');
          } else if (prevSection !== target) {
            next.delete('tab');
          }
          if (target !== 'billing') {
            next.delete('checkout');
          }
          if (target !== 'connections' || (subTab !== undefined && subTab !== 'mcp')) {
            next.delete('connected');
          }
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const closeSettings = useCallback(() => {
    setSearchParams(
      (prev) => {
        if (
          !prev.has('settings')
          && !prev.has('tab')
          && !prev.has('checkout')
          && !prev.has('connected')
        ) {
          return prev;
        }
        const next = new URLSearchParams(prev);
        next.delete('settings');
        next.delete('tab');
        next.delete('checkout');
        next.delete('connected');
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);

  const value = useMemo<SettingsContextValue>(
    () => ({
      isOpen,
      activeSection,
      activeSubTab,
      search: location.search,
      openSettings,
      closeSettings,
      settingsExtension,
      authLinks,
      hasAuthSession,
      authResolved,
    }),
    [
      isOpen,
      activeSection,
      activeSubTab,
      location.search,
      openSettings,
      closeSettings,
      settingsExtension,
      authLinks,
      hasAuthSession,
      authResolved,
    ],
  );

  return (
    <SettingsContext.Provider value={value}>
      {children}
      <SettingsDialog />
    </SettingsContext.Provider>
  );
}

export function useSettings(): SettingsContextValue {
  const ctx = useContext(SettingsContext);
  if (!ctx) {
    throw new Error('useSettings must be used within a SettingsProvider');
  }
  return ctx;
}

export function useOptionalSettings(): SettingsContextValue | null {
  return useContext(SettingsContext);
}
