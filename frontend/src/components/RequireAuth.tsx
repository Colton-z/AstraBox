import { useEffect, useRef, useState } from 'react';
import { Navigate, useLocation } from '@/router/navigation';

import { consoleExtension } from '@astrabox/console-extension';
import { AuthProbeContext, useAuthProbe } from '@/hooks/useAuthProbe';
import { AuthProbeFailure } from './AuthProbeFailure';
import { matchesExtensionRoute, triggerExtensionAnonymousSession } from './ExtensionPageHost';

/**
 * Gate in front of the console and protected routes: ask once who this browser
 * is, then render.
 *
 * - `no-auth` passes straight through.
 * - `signed-in` passes everywhere.
 * - `guest` passes into the workspace, but redirects to `/login?next=...` when
 *   `requireSignedIn` is set (e.g. `/billing`, `/account`, `/admin/ops`).
 * - `signed-out` automatically establishes an anonymous guest session when the
 *   deployment's `cloud_extension.auto_guest` is enabled and the route does not
 *   require a full signed-in account; otherwise it redirects to `/login?next=...`.
 */
export function RequireAuth({
  children,
  requireSignedIn = false,
}: {
  children: React.ReactNode;
  requireSignedIn?: boolean;
}) {
  const location = useLocation();
  const auth = useAuthProbe();
  const { probe, retry, refresh } = auth;
  const autoGuestAttemptedRef = useRef(false);
  const [autoGuestFailed, setAutoGuestFailed] = useState(false);

  const isAuthedRoute = Boolean(
    (consoleExtension.isBuiltIn && matchesExtensionRoute(location.pathname, consoleExtension.authedRoutes))
    || (probe?.mode === 'signed-out' && probe.cloud_extension && matchesExtensionRoute(location.pathname, probe.cloud_extension.authed_routes)),
  );
  const shouldAutoGuest = Boolean(
    !requireSignedIn
    && probe?.mode === 'signed-out'
    && (probe.cloud_extension?.auto_guest || (consoleExtension.isBuiltIn && typeof consoleExtension.ensureAnonymousSession === 'function'))
    && !isAuthedRoute,
  );

  useEffect(() => {
    if (!shouldAutoGuest || !probe || probe.mode !== 'signed-out') return;
    if (autoGuestAttemptedRef.current) return;
    autoGuestAttemptedRef.current = true;
    let active = true;
    void triggerExtensionAnonymousSession(probe.cloud_extension)
      .then(async (ok) => {
        if (!active) return;
        if (!ok) {
          setAutoGuestFailed(true);
          return;
        }
        const nextProbe = await refresh();
        if (!active) return;
        if (nextProbe.mode === 'signed-out') {
          setAutoGuestFailed(true);
        }
      })
      .catch(() => {
        if (active) setAutoGuestFailed(true);
      });
    return () => {
      active = false;
    };
  }, [shouldAutoGuest, probe, refresh]);

  if (!probe) return <div className="min-h-svh bg-background" aria-busy="true" />;
  if (probe.mode === 'error') return <AuthProbeFailure onRetry={retry} />;

  if (shouldAutoGuest && !autoGuestFailed) {
    return <div className="min-h-svh bg-background" aria-busy="true" />;
  }

  if (probe.mode === 'signed-out' || (requireSignedIn && probe.mode === 'guest')) {
    // TanStack Router's useLocation() updates to the in-flight target before
    // the previous route unmounts during concurrent transitions. Never nest
    // `/login?next=/login?...` redirects.
    if (location.pathname === '/login' || location.pathname.startsWith('/login/')) {
      return null;
    }
    const next = location.pathname + location.search;
    return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />;
  }
  return <AuthProbeContext.Provider value={auth}>{children}</AuthProbeContext.Provider>;
}
