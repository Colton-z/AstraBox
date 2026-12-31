import { createFileRoute, Outlet } from '@tanstack/react-router';
import { ExtensionBannerHost } from '@/components/ExtensionPageHost';
import { RequireAuth } from '@/components/RequireAuth';
import { WorkspaceShell } from '@/App';

export const Route = createFileRoute('/_workspace')({
  component: WorkspaceLayoutRoute,
});

function WorkspaceLayoutRoute() {
  return (
    <RequireAuth>
      <ExtensionBannerHost />
      <WorkspaceShell>
        <Outlet />
      </WorkspaceShell>
    </RequireAuth>
  );
}
