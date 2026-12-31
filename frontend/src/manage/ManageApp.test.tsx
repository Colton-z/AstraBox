// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { Route as ModelAccountsRoute } from '@/routes/manage.model-accounts';
import { Route as ApiKeysRoute } from '@/routes/manage.api-keys';
import { Route as McpTokensRoute } from '@/routes/manage.mcp-tokens';
import { TestQueryProvider } from '@/test/TestQueryProvider';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api';
import { SidebarProvider } from '@/components/ui/sidebar';
import { SettingsProvider } from '@/settings';
import i18n from '@/i18n';

import { MANAGE_NAV_COUNT_KEYS } from './navCounts';

const api = vi.hoisted(() => ({
  getCurrentUser: vi.fn(),
  adminListIntegrations: vi.fn(),
  adminNavigationSummary: vi.fn(),
  adminListSessions: vi.fn(),
  listAdminRuntimeProfiles: vi.fn(),
  listAgents: vi.fn(),
  listAgentsPage: vi.fn(),
  listAssistantRuntimeProfiles: vi.fn(),
  probeAuthSession: vi.fn(),
}));

const assistantApi = vi.hoisted(() => ({
  ensurePrimaryAssistant: vi.fn(),
}));

vi.mock('@/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api')>()),
  ...api,
}));

vi.mock('@/assistant/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/assistant/api')>()),
  ...assistantApi,
}));

const { ManageSidebar, ManageSidebarFooter } = await import('./ManageApp');
const { ModelGatewayLink } = await import('./ModelGatewayLink');

afterEach(cleanup);
beforeAll(async () => {
  vi.stubGlobal(
    'matchMedia',
    vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }),
  );
  await i18n.changeLanguage('en');
});
beforeEach(() => {
  for (const mock of Object.values(api)) mock.mockReset();
  for (const mock of Object.values(assistantApi)) mock.mockReset();
  api.getCurrentUser.mockResolvedValue({ user_id: 'admin', is_admin: true });
  api.adminListIntegrations.mockResolvedValue({ services: [] });
  api.adminNavigationSummary.mockResolvedValue({ agents: 3, runtime_profiles: 4, sessions: 5 });
  api.probeAuthSession.mockResolvedValue({ mode: 'local' });
  api.listAssistantRuntimeProfiles.mockResolvedValue([
    { name: 'hermes', engine_kind: 'assistant', display_name: 'Hermes' },
  ]);
  assistantApi.ensurePrimaryAssistant.mockResolvedValue({
    assistant_id: 'asst_1',
    display_name: 'Assistant',
  });
});

function renderSidebar(pathname: string, fallback: Record<string, number> = {}, withGateway = false) {
  return render(
    <TestQueryProvider seed={fallback}>
      <TestRouter initialEntries={[pathname]}>
        <SidebarProvider>
          <ManageSidebar />
          {withGateway && <ModelGatewayLink />}
        </SidebarProvider>
      </TestRouter>
    </TestQueryProvider>,
  );
}

function badgeFor(linkName: string): Element | null | undefined {
  return screen
    .getByRole('link', { name: linkName })
    .parentElement
    ?.querySelector('[data-slot="sidebar-menu-badge"]');
}

describe('ManageSidebar collection counts', () => {
  it('loads one count-only summary instead of three collection listings', async () => {
    renderSidebar('/manage/credentials');

    await waitFor(() => expect(badgeFor('Agents')?.textContent).toBe('3'));
    expect(badgeFor('Runtime profiles')?.textContent).toBe('4');
    expect(badgeFor('Sessions')?.textContent).toBe('5');
    expect(api.adminNavigationSummary).toHaveBeenCalledTimes(1);
    expect(api.listAgents).not.toHaveBeenCalled();
    expect(api.listAgentsPage).not.toHaveBeenCalled();
    expect(api.listAdminRuntimeProfiles).not.toHaveBeenCalled();
    expect(api.adminListSessions).not.toHaveBeenCalled();
  });

  it('lets an open list response override its summary count', async () => {
    renderSidebar('/manage/agents', { [MANAGE_NAV_COUNT_KEYS.agents]: 9 });

    await waitFor(() => expect(badgeFor('Agents')?.textContent).toBe('9'));
  });
});

describe('management integrations permissions', () => {
  it('keeps public Agent navigation without requesting administrator APIs for a visitor', async () => {
    api.getCurrentUser.mockResolvedValue({ user_id: 'visitor', is_admin: false });
    api.adminListIntegrations.mockRejectedValue(new Error('ADMIN_ROLE_REQUIRED'));
    renderSidebar('/manage/agents', { [MANAGE_NAV_COUNT_KEYS.agents]: 1 }, true);

    await act(async () => {});
    expect(api.getCurrentUser).toHaveBeenCalledTimes(1);
    expect(api.adminListIntegrations).not.toHaveBeenCalled();
    expect(api.adminNavigationSummary).not.toHaveBeenCalled();
    expect(badgeFor('Agents')?.textContent).toBe('1');
    expect(screen.queryByRole('alert')).toBeNull();
    // Defining Agent categories is an administrator's write; a visitor is not
    // offered a page whose every action would be refused.
    expect(screen.queryByRole('link', { name: 'Agent categories' })).toBeNull();
  });

  it('offers Agent categories to a platform administrator, beside Agents', async () => {
    renderSidebar('/manage/agents');

    await screen.findByRole('link', { name: 'Agent categories' });
    const links = screen.getAllByRole('link').map((link) => link.textContent);
    expect(links.indexOf('Agent categories')).toBe(links.indexOf('Agents') + 1);
  });

  it('waits for the user role before reading administrator APIs', async () => {
    api.getCurrentUser.mockReturnValue(new Promise(() => {}));
    renderSidebar('/manage/agents', {}, true);

    await act(async () => {});
    expect(api.adminListIntegrations).not.toHaveBeenCalled();
    expect(api.adminNavigationSummary).not.toHaveBeenCalled();
  });

  it('shares the integration read between the rail and model field for administrators', async () => {
    api.adminListIntegrations.mockResolvedValue({ services: [{
      id: 'gateway', name: 'Team Gateway', category: 'model_gateway', admin_url: '/gateway-console',
    }] });
    renderSidebar('/manage/agents', {}, true);

    await waitFor(() => expect(screen.getAllByRole('link').filter(
      (link) => link.getAttribute('href') === '/gateway-console',
    )).toHaveLength(2));
    expect(api.adminListIntegrations).toHaveBeenCalledTimes(1);
  });

  it('still reports an integration failure to an administrator', async () => {
    api.adminListIntegrations.mockRejectedValue(new Error('Internal server error'));
    renderSidebar('/manage/agents');

    expect((await screen.findByRole('alert')).textContent)
      .toContain('Integrated service links are unavailable.');
  });
});

describe('ManageApp information architecture convergence', () => {
  it('omits duplicate personal settings entries from the console sidebar', async () => {
    renderSidebar('/manage/agents');

    await screen.findByRole('link', { name: 'Agents' });
    expect(screen.queryByRole('link', { name: 'Model accounts' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'API keys' })).toBeNull();
    expect(screen.queryByRole('link', { name: 'MCP clients' })).toBeNull();
    expect(screen.getByRole('link', { name: 'Assistants' })).toBeTruthy();
  });

  it('hides Assistants nav item without calling ensurePrimaryAssistant when no assistant runtime profile exists', async () => {
    api.listAssistantRuntimeProfiles.mockResolvedValue([]);
    renderSidebar('/manage/agents');

    await screen.findByRole('link', { name: 'Agents' });
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Assistants' })).toBeNull());
    expect(api.listAssistantRuntimeProfiles).toHaveBeenCalledTimes(1);
    expect(assistantApi.ensurePrimaryAssistant).not.toHaveBeenCalled();
  });

  it('hides Assistants nav item without retrying when ASSISTANT_DEFAULTS_UNAVAILABLE is returned', async () => {
    api.listAssistantRuntimeProfiles.mockRejectedValue(
      new ApiError('ASSISTANT_DEFAULTS_UNAVAILABLE', 'No assistant defaults configured', 409),
    );
    renderSidebar('/manage/agents');

    await screen.findByRole('link', { name: 'Agents' });
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Assistants' })).toBeNull());
    expect(api.listAssistantRuntimeProfiles).toHaveBeenCalledTimes(1);
    expect(assistantApi.ensurePrimaryAssistant).not.toHaveBeenCalled();
  });

  it('renders the full UserMenu with avatar and display name in ManageSidebarFooter', async () => {
    api.getCurrentUser.mockResolvedValue({
      user_id: 'alice',
      display_name: 'Alice Chen',
      avatar_url: null,
      is_admin: false,
    });
    render(
      <TestQueryProvider>
        <TestRouter initialEntries={['/manage/agents']}>
          <SidebarProvider>
            <SettingsProvider>
              <ManageSidebarFooter />
            </SettingsProvider>
          </SidebarProvider>
        </TestRouter>
      </TestQueryProvider>,
    );

    const trigger = await screen.findByTestId('user-menu-trigger');
    await waitFor(() => expect(trigger.textContent).toContain('Alice Chen'));
    expect(trigger.textContent).toContain('alice');
    expect(api.getCurrentUser).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['/manage/model-accounts', ModelAccountsRoute.options.component!, '/?settings=connections&tab=models'],
    ['/manage/api-keys', ApiKeysRoute.options.component!, '/?settings=connections&tab=api-keys'],
    ['/manage/mcp-tokens', McpTokensRoute.options.component!, '/?settings=connections&tab=mcp'],
  ])('redirects legacy %s to %s', async (from, RouteComp, expected) => {
    function LocationProbe() {
      const location = useLocation();
      return <div data-testid="redirect-loc">{`${location.pathname}${location.search}`}</div>;
    }

    render(
      <TestQueryProvider>
        <TestRouter
          initialEntries={[from]}
          routes={[
            { path: from, element: <RouteComp /> },
            { path: '/', element: <SettingsProvider><LocationProbe /></SettingsProvider> },
          ]}
        />
      </TestQueryProvider>,
    );

    expect((await screen.findByTestId('redirect-loc')).textContent).toBe(expected);
  });
});
