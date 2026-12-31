import { Suspense } from 'react';
import { createFileRoute, Outlet } from '@tanstack/react-router';
import { ExtensionBannerHost } from '@/components/ExtensionPageHost';
import { RequireAuth } from '@/components/RequireAuth';
import { ManageShell } from '@/manage/ManageApp';
import {
  adminIntegrationsQueryOptions,
  adminNavigationSummaryQueryOptions,
} from '@/lib/queryClient';

export const Route = createFileRoute('/manage')({
  loader: async ({ context }) => {
    const probe = context.initialProbe;
    const isAdmin = probe?.mode === 'signed-in' && (
      probe.user.is_admin === true || Boolean(probe.user.roles?.includes('admin'))
    );
    if (isAdmin) {
      await Promise.allSettled([
        context.queryClient.prefetchQuery(adminNavigationSummaryQueryOptions()),
        context.queryClient.prefetchQuery(adminIntegrationsQueryOptions()),
      ]);
    }
  },
  component: ManageLayoutRoute,
});

function ManageLayoutRoute() {
  return (
    <RequireAuth>
      <ExtensionBannerHost />
      <ManageShell>
        <Suspense fallback={<div className="flex h-full items-center justify-center p-8 text-sm text-muted-foreground" role="status">Loading…</div>}>
          <Outlet />
        </Suspense>
      </ManageShell>
    </RequireAuth>
  );
}
