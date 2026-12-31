import { createFileRoute, useRouterState } from '@tanstack/react-router';
import { consoleExtension } from '@astrabox/console-extension';
import { ExtensionPageHost, matchesExtensionRoute } from '@/components/ExtensionPageHost';
import { RequireAuth } from '@/components/RequireAuth';
import { useAuthProbe } from '@/hooks/useAuthProbe';
import { Navigate } from '@/router/navigation';

function ExtensionCatchAllRoute() {
  // Read the pathname bound to the active `/$` match rather than global
  // `location`, so concurrent transitions out of `/$` (e.g. RequireAuth
  // redirecting `/billing` -> `/login?next=%2Fbilling`) never re-evaluate
  // the destination as an unknown path and overwrite it with `/agents`.
  const pathname = useRouterState({
    select: (state) => {
      const match = state.matches.find((m) => m.routeId === '/$' || String(m.fullPath) === '/$');
      if (!match) return null;
      const splat = (match.params as { _splat?: string } | undefined)?._splat;
      return splat !== undefined ? `/${splat.replace(/^\/+/, '')}` : match.pathname;
    },
  });
  const { probe } = useAuthProbe();
  if (!pathname) return null;
  const ext = probe && 'cloud_extension' in probe ? probe.cloud_extension : undefined;

  const isPublic =
    (consoleExtension.isBuiltIn && matchesExtensionRoute(pathname, consoleExtension.publicRoutes))
    || (ext ? matchesExtensionRoute(pathname, ext.public_routes) : false);
  if (isPublic) {
    return <ExtensionPageHost extension={ext} />;
  }

  const isAuthed =
    (consoleExtension.isBuiltIn && matchesExtensionRoute(pathname, consoleExtension.authedRoutes))
    || (ext ? matchesExtensionRoute(pathname, ext.authed_routes) : false);
  if (isAuthed) {
    return (
      <RequireAuth requireSignedIn>
        <ExtensionPageHost extension={ext} />
      </RequireAuth>
    );
  }

  return <Navigate to="/agents" replace />;
}

export const Route = createFileRoute('/$')({
  component: ExtensionCatchAllRoute,
});
