import { useMemo } from 'react';
import { MotionConfig } from 'motion/react';
import { ThemeProvider } from 'next-themes';
import { createRootRouteWithContext, Outlet } from '@tanstack/react-router';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';

import { TooltipProvider } from '@/components/ui/tooltip';
import { AuthProbeFailure } from '@/components/AuthProbeFailure';
import { QuotaUpgradeDialog } from '@/components/billing/QuotaUpgradeDialog';
import { ModelAccountSetupDialog } from '@/components/model/ModelAccountSetupDialog';
import { AuthProbeProvider, useAuthProbe } from '@/hooks/useAuthProbe';
import { SettingsProvider } from '@/settings';
import {
  ASSISTANT_RUNTIME_PROFILES_QUERY_KEY,
  USER_CURRENT_QUERY_KEY,
  authSessionQueryOptions,
} from '@/lib/queryClient';
import type { AuthProbe } from '@/api';
import type { AppRouterContext } from '@/router/createAppRouter';

function seedProbeCaches(qc: QueryClient, probe: AuthProbe | null) {
  if (!probe) return;
  if (probe.mode === 'signed-in') {
    const u = probe.user;
    if (u.is_admin !== undefined || Array.isArray(u.roles)) {
      qc.setQueryData(USER_CURRENT_QUERY_KEY, {
        user_id: u.user_id,
        display_name: u.display_name ?? null,
        email: u.email ?? null,
        avatar_url: u.avatar_url ?? null,
        roles: u.roles ?? [],
        is_admin: u.is_admin ?? Boolean(u.roles?.includes('admin')),
      });
    }
    if (Array.isArray(probe.assistant_runtime_profiles)) {
      qc.setQueryData(ASSISTANT_RUNTIME_PROFILES_QUERY_KEY, probe.assistant_runtime_profiles);
    }
  } else if (probe.mode === 'guest') {
    if (Array.isArray(probe.assistant_runtime_profiles)) {
      qc.setQueryData(ASSISTANT_RUNTIME_PROFILES_QUERY_KEY, probe.assistant_runtime_profiles);
    }
  }
}

export const Route = createRootRouteWithContext<AppRouterContext>()({
  beforeLoad: async ({ context, location }) => {
    if (location.pathname.startsWith('/share/')) {
      return { initialProbe: null as AuthProbe | null };
    }
    try {
      const initialProbe = await context.queryClient.ensureQueryData(authSessionQueryOptions());
      seedProbeCaches(context.queryClient, initialProbe);
      return { initialProbe };
    } catch {
      return { initialProbe: { mode: 'error' } as AuthProbe };
    }
  },
  component: RootLayout,
});

function RootInner({ initialProbe }: { initialProbe: AuthProbe | null }) {
  const qc = useQueryClient();
  const handleProbeUpdated = useMemo(
    () => (next: AuthProbe) => {
      qc.setQueryData(['auth', 'session'], next);
      seedProbeCaches(qc, next);
    },
    [qc],
  );

  return (
    <AuthProbeProvider initialProbe={initialProbe} onProbeUpdated={handleProbeUpdated}>
      <RootGate />
    </AuthProbeProvider>
  );
}

function RootGate() {
  const { probe, retry } = useAuthProbe();
  if (probe?.mode === 'error') {
    return <AuthProbeFailure onRetry={retry} />;
  }
  return (
    <SettingsProvider>
      <Outlet />
      <QuotaUpgradeDialog />
      <ModelAccountSetupDialog />
    </SettingsProvider>
  );
}

function RootLayout() {
  const { initialProbe } = Route.useRouteContext();
  return (
    <ThemeProvider
      attribute="class"
      defaultTheme="system"
      enableSystem
      storageKey="astrabox-theme"
    >
      <MotionConfig reducedMotion="user">
        <TooltipProvider>
          <RootInner initialProbe={initialProbe} />
        </TooltipProvider>
      </MotionConfig>
    </ThemeProvider>
  );
}
