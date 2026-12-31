// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AuthProbeContext } from '@/hooks/useAuthProbe';
import type { AuthProbe } from '@/api';
import { TestRouter } from '@/test/TestRouter';
import { useLocation } from '@/router/navigation';

vi.mock('@/components/ExtensionPageHost', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/components/ExtensionPageHost')>();
  return {
    ...actual,
    ExtensionPageHost: () => <div data-testid="ext-page-mounted">extension page</div>,
  };
});

const { Route: CatchAllRoute } = await import('@/routes/$');
const CatchAllComponent = CatchAllRoute.options.component!;

afterEach(() => {
  cleanup();
});

function LocationProbe({ testId }: { testId: string }) {
  const loc = useLocation();
  return <div data-testid={testId}>{`${loc.pathname}${loc.search}`}</div>;
}

function renderCatchAll(entry: string, probe: AuthProbe) {
  const auth = {
    probe,
    retry: vi.fn(),
    refresh: vi.fn(async () => probe),
  };
  return render(
    <AuthProbeContext.Provider value={auth}>
      <TestRouter
        initialEntries={[entry]}
        routes={[
          { path: '/agents', element: <div data-testid="agents-fallback">agents</div> },
          { path: '/login', element: <LocationProbe testId="login-redirect" /> },
          { path: '/$', element: <CatchAllComponent /> },
        ]}
      />
    </AuthProbeContext.Provider>,
  );
}

describe('ExtensionCatchAllRoute (/$)', () => {
  it('renders ExtensionPageHost for public extension routes without auth redirect', async () => {
    renderCatchAll('/legal/privacy', {
      mode: 'signed-out',
      cloud_extension: {
        script_url: '/ext.js',
        public_routes: ['/legal', '/support'],
        authed_routes: ['/billing'],
      },
    });
    expect(await screen.findByTestId('ext-page-mounted')).toBeTruthy();
    expect(screen.queryByTestId('login-redirect')).toBeNull();
  });

  it('redirects signed-out users from authed extension routes to /login?next=...', async () => {
    renderCatchAll('/billing', {
      mode: 'signed-out',
      cloud_extension: {
        script_url: '/ext.js',
        public_routes: ['/legal'],
        authed_routes: ['/billing'],
      },
    });
    const loc = await screen.findByTestId('login-redirect');
    expect(loc.textContent).toBe('/login?next=%2Fbilling');
  });

  it('redirects unknown paths to /agents when no extension owns them', async () => {
    renderCatchAll('/unknown/path', {
      mode: 'no-auth',
    });
    expect(await screen.findByTestId('agents-fallback')).toBeTruthy();
  });
});
