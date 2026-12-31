import type { ReactNode } from 'react';
import { useContext, useMemo } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import {
  Outlet,
  RouterContextProvider,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { parsePlainSearch, stringifyPlainSearch } from '@/router/navigation';
import { TestQueryProvider } from './TestQueryProvider';

export type TestRouteDef = {
  path: string;
  element: ReactNode;
};

export type TestInitialEntry = string | { pathname: string; search?: string; hash?: string; state?: unknown };

function toTanStackPath(rawPath: string): string {
  const normalized = rawPath.startsWith('/') ? rawPath : `/${rawPath}`;
  if (normalized === '/*') return '/$';
  return normalized
    .replace(/:([A-Za-z0-9_]+)/g, '$$$1')
    .replace(/\/\*$/, '/$');
}

export function TestRouter({
  initialEntries = ['/'],
  routes,
  children,
}: {
  initialEntries?: TestInitialEntry[];
  routes?: TestRouteDef[];
  children?: ReactNode | ((outlet: ReactNode) => ReactNode);
}) {
  const router = useMemo(() => {
    const normalizedEntries = initialEntries.map((entry) =>
      typeof entry === 'string'
        ? entry
        : `${entry.pathname}${entry.search ?? ''}${entry.hash ?? ''}`,
    );
    const history = createMemoryHistory({ initialEntries: normalizedEntries });
    const lastEntry = initialEntries[initialEntries.length - 1];
    if (lastEntry && typeof lastEntry !== 'string' && lastEntry.state !== undefined) {
      const target = `${lastEntry.pathname}${lastEntry.search ?? ''}${lastEntry.hash ?? ''}`;
      history.replace(target, lastEntry.state as Record<string, unknown>);
    }

    if (routes && routes.length > 0) {
      const rootRoute = createRootRoute({
        component:
          typeof children === 'function'
            ? () => <>{children(<Outlet />)}</>
            : children
              ? () => <>{children}<Outlet /></>
              : Outlet,
      });
      const childRoutes = routes.map((def) =>
        createRoute({
          getParentRoute: () => rootRoute,
          path: toTanStackPath(def.path),
          component: () => <>{def.element}</>,
        }),
      );
      const r = createRouter({
        routeTree: rootRoute.addChildren(childRoutes),
        history,
        parseSearch: parsePlainSearch,
        stringifySearch: stringifyPlainSearch,
        defaultPendingMinMs: 0,
      });
      // Synchronously prime match state so initial render does not flash empty in jsdom.
      const matched = r.matchRoutes(r.state.location);
      r.state.matches = matched;
      r.state.status = 'idle';
      return r;
    }

    const rootRoute = createRootRoute();
    const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: '/' });
    const catchAllRoute = createRoute({ getParentRoute: () => rootRoute, path: '$' });
    const r = createRouter({
      routeTree: rootRoute.addChildren([indexRoute, catchAllRoute]),
      history,
      parseSearch: parsePlainSearch,
      stringifySearch: stringifyPlainSearch,
      defaultPendingMinMs: 0,
    });
    const matched = r.matchRoutes(r.state.location);
    r.state.matches = matched;
    r.state.status = 'idle';
    return r;
    // Build router once per TestRouter mount so test rerenders keep history state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const existingQueryClient = useContext(QueryClientContext);
  const content = !routes || routes.length === 0 ? (
    <RouterContextProvider router={router}>
      {typeof children === 'function' ? children(null) : children}
    </RouterContextProvider>
  ) : (
    <RouterProvider router={router} />
  );

  // Ensure every component/route test has an isolated QueryClient even when
  // the test does not wrap explicitly in TestQueryProvider.
  if (!existingQueryClient) {
    return <TestQueryProvider>{content}</TestQueryProvider>;
  }
  return content;
}
