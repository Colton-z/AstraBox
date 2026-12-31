// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { ThemeProvider } from 'next-themes';
import { ASSISTANT_RUNTIME_PROFILES_QUERY_KEY } from '@/lib/queryClient';
import { TestQueryProvider } from '@/test/TestQueryProvider';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { ApiError } from '@/api';
import i18n from '@/i18n';
import { SidebarProvider } from '@/components/ui/sidebar';
import { SurfaceNav } from '@/components/shell/SurfaceNav';
import { installGetAnimationsShim } from '@/test/animations';
import { RequireAuth } from '@/components/RequireAuth';
import {
  SettingsExtensionPanel,
  ensureStylesheetLoaded,
  type SettingsExtensionModule,
  type SettingsExtensionMountProps,
} from './SettingsExtensionPanel';
import { PersonalSchedulesPanel } from './PersonalSchedulesPanel';
import { SettingsProvider, useSettings } from './SettingsContext';

let restoreGetAnimations: (() => void) | undefined;

function stubMatchMedia() {
  vi.stubGlobal(
    'matchMedia',
    vi.fn().mockReturnValue({
      matches: false,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }),
  );
}

beforeAll(async () => {
  restoreGetAnimations = installGetAnimationsShim();
  await i18n.changeLanguage('en');
  stubMatchMedia();
});

afterAll(() => {
  restoreGetAnimations?.();
});

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  document.head.querySelectorAll('link[data-astrabox-settings-ext-css]').forEach((el) => el.remove());
  await i18n.changeLanguage('en');
  stubMatchMedia();
});

function stubSession(body: unknown) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({
      status: 200,
      ok: true,
      json: async () => body,
    }) as Response),
  );
}

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="loc">{`${location.pathname}${location.search}`}</div>;
}

function OpenButton({ section, subTab }: { section?: string; subTab?: string }) {
  const { openSettings } = useSettings();
  return (
    <button type="button" onClick={() => openSettings(section, subTab)}>
      open
    </button>
  );
}

describe('SettingsDialog & SettingsContext', () => {
  it('opens from deep link, sorts extension sections by order, localizes labels, and clears query params on close without navigating away', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        sections: [
          { id: 'support', label: 'Support', label_zh: '帮助与支持', icon: 'life-buoy', order: 70 },
          { id: 'account', label: 'Account', label_zh: '账号与安全', icon: 'user', order: 20 },
          { id: 'billing', label: 'Billing', label_zh: '账单与套餐', icon: 'credit-card', order: 30 },
          { id: 'general', label: 'Hijack', icon: 'shield', order: 1 },
        ],
      },
    });

    render(
      <ThemeProvider attribute="class" defaultTheme="light">
        <TestRouter initialEntries={['/sessions/sess-99?settings=billing&checkout=success&keep=1']}>
          <SettingsProvider>
            <LocationProbe />
          </SettingsProvider>
        </TestRouter>
      </ThemeProvider>,
    );

    const dialog = await screen.findByTestId('settings-dialog');
    await waitFor(() => expect(screen.getByTestId('settings-nav-account')).toBeTruthy());

    const navButtons = Array.from(screen.getByTestId('settings-nav').querySelectorAll('button'));
    expect(navButtons.map((btn) => btn.getAttribute('data-testid'))).toEqual([
      'settings-nav-general',
      'settings-nav-account',
      'settings-nav-billing',
      'settings-nav-connections',
      'settings-nav-schedules',
    ]);
    // Legacy extension `support` section is excluded from SettingsDialog.
    expect(screen.queryByTestId('settings-nav-support')).toBeNull();
    // Built-in general was not hijacked by the extension section.
    expect(screen.getByTestId('settings-nav-general').textContent).toBe('General');
    expect(screen.getByTestId('settings-nav-billing').getAttribute('aria-current')).toBe('page');

    // Switch language to zh and check label_zh renders cleanly.
    await i18n.changeLanguage('zh');
    await waitFor(() => {
      expect(screen.getByTestId('settings-nav-account').textContent).toBe('账号与安全');
      expect(screen.getByTestId('settings-nav-billing').textContent).toBe('账单与套餐');
    });

    // No internal brand names exposed.
    expect(dialog.textContent ?? '').not.toMatch(/casdoor|litellm|autumn/i);

    // Close removes settings/tab/checkout while preserving route and unrelated params.
    fireEvent.click(screen.getByTestId('settings-close-button'));
    await waitFor(() => expect(screen.queryByTestId('settings-dialog')).toBeNull());
    expect(screen.getByTestId('loc').textContent).toBe('/sessions/sess-99?keep=1');
  });

  it('closes on Escape and resets back to active route', async () => {
    stubSession({ authenticated: false });
    render(
      <ThemeProvider attribute="class" defaultTheme="light">
        <TestRouter initialEntries={['/sessions/abc']}>
          <SettingsProvider>
            <OpenButton section="general" />
            <LocationProbe />
          </SettingsProvider>
        </TestRouter>
      </ThemeProvider>,
    );

    fireEvent.click(screen.getByText('open'));
    const dialog = await screen.findByTestId('settings-dialog');
    expect(screen.getByTestId('settings-panel-general')).toBeTruthy();

    fireEvent.keyDown(dialog, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('settings-dialog')).toBeNull());
    expect(screen.getByTestId('loc').textContent).toBe('/sessions/abc');
  });

  it('clears sub-tab when clicking a left-rail section item directly', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        sections: [
          { id: 'models', label: 'Models & Usage', label_zh: '模型与用量', icon: 'bar-chart', order: 40 },
        ],
      },
    });
    render(
      <ThemeProvider attribute="class" defaultTheme="light">
        <TestRouter initialEntries={['/sessions/abc?settings=models&tab=usage']}>
          <SettingsProvider>
            <LocationProbe />
          </SettingsProvider>
        </TestRouter>
      </ThemeProvider>,
    );

    await waitFor(() => expect(screen.getByTestId('settings-nav-models')).toBeTruthy());
    expect(screen.getByTestId('loc').textContent).toBe('/sessions/abc?settings=models&tab=usage');

    fireEvent.click(screen.getByTestId('settings-nav-models'));
    await waitFor(() => {
      expect(screen.getByTestId('loc').textContent).toBe('/sessions/abc?settings=models');
    });
  });

  it('shares a single probeAuthSession call between RequireAuth and SettingsProvider with zero nav jump', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Ada' },
      links: { support: '/support', billing: '/billing' },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        sections: [
          { id: 'account', label: 'Account', icon: 'user', order: 20 },
          { id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 },
        ],
      },
    });

    function ProbeObserver() {
      const { authResolved, authLinks, settingsExtension } = useSettings();
      return (
        <div data-testid="observer">
          {`${authResolved}:${authLinks?.support ?? ''}:${settingsExtension?.sections.length ?? 0}`}
        </div>
      );
    }

    render(
      <ThemeProvider attribute="class" defaultTheme="light">
        <TestRouter initialEntries={['/sessions/s-1?settings=general']}>
          <RequireAuth>
            <SettingsProvider>
              <ProbeObserver />
            </SettingsProvider>
          </RequireAuth>
        </TestRouter>
      </ThemeProvider>,
    );

    expect(await screen.findByTestId('observer')).toBeTruthy();
    expect(screen.getByTestId('observer').textContent).toBe('true:/support:2');
    expect(fetch).toHaveBeenCalledTimes(1);
    const navButtons = Array.from(screen.getByTestId('settings-nav').querySelectorAll('button'));
    expect(navButtons.map((btn) => btn.getAttribute('data-testid'))).toEqual([
      'settings-nav-general',
      'settings-nav-account',
      'settings-nav-billing',
      'settings-nav-connections',
      'settings-nav-schedules',
    ]);
  });

  it('keeps SettingsExtensionPanel mounted with hidden when switching to built-in tabs while dialog stays open', async () => {
    const extPath = '/beta/persist-ext-test.js';
    const cssPath = '/beta/persist-ext-test.css';
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: extPath,
        css_url: cssPath,
        sections: [
          { id: 'account', label: 'Account', icon: 'user', order: 20 },
          { id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 },
        ],
      },
    });

    render(
      <ThemeProvider attribute="class" defaultTheme="light">
        <TestRouter initialEntries={['/sessions/s-1?settings=account']}>
          <SettingsProvider>
            <LocationProbe />
          </SettingsProvider>
        </TestRouter>
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-nav-account');
    const slot = await screen.findByTestId('settings-extension-slot');
    expect(slot.className).not.toContain('hidden');

    fireEvent.click(screen.getByTestId('settings-nav-general'));
    await screen.findByTestId('settings-panel-general');
    const slotAfterSwitch = screen.getByTestId('settings-extension-slot');
    expect(slotAfterSwitch).toBe(slot);
    expect(slotAfterSwitch.className).toContain('hidden');
    expect(slotAfterSwitch.getAttribute('aria-hidden')).toBe('true');

    fireEvent.click(screen.getByTestId('settings-nav-billing'));
    await waitFor(() => {
      expect(screen.getByTestId('settings-extension-slot').className).not.toContain('hidden');
    });
    expect(screen.getByTestId('settings-extension-slot')).toBe(slot);
  });

  it('maps legacy ?settings=models bookmark to usage when extension defines usage without models', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: '/beta/usage-ext-test.js',
        sections: [
          { id: 'usage', label: 'Usage', label_zh: '用量与额度', icon: 'bar-chart', order: 40 },
        ],
      },
    });

    render(
      <TestQueryProvider>
        <ThemeProvider attribute="class" defaultTheme="light">
          <TestRouter initialEntries={['/sessions/s-1?settings=models']}>
            <SettingsProvider>
              <LocationProbe />
            </SettingsProvider>
          </TestRouter>
        </ThemeProvider>
      </TestQueryProvider>,
    );

    await waitFor(() => expect(screen.getByTestId('settings-nav-usage')).toBeTruthy());
    expect(screen.getByTestId('settings-nav-usage').getAttribute('aria-current')).toBe('page');
    expect(screen.getByTestId('settings-section-heading').textContent).toBe('Usage');
  });

  it('hides schedules nav when assistants are unavailable and user has no schedules', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes('/api/v1/me/schedules')) {
        return new Response(JSON.stringify({ code: 'OK', data: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ authenticated: false }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <TestQueryProvider seed={[[ASSISTANT_RUNTIME_PROFILES_QUERY_KEY, []]]}>
        <ThemeProvider attribute="class" defaultTheme="light">
          <TestRouter initialEntries={['/sessions/s-1?settings=general']}>
            <SettingsProvider>
              <LocationProbe />
            </SettingsProvider>
          </TestRouter>
        </ThemeProvider>
      </TestQueryProvider>,
    );

    await screen.findByTestId('settings-dialog');
    await waitFor(() => expect(screen.queryByTestId('settings-nav-schedules')).toBeNull());
  });

  it('hides the dead /assistants button in PersonalSchedulesPanel when assistants are unavailable', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input);
        if (url.includes('/api/v1/agent-configuration/runtime-profiles')) {
          return new Response(
            JSON.stringify({ code: 'OK', data: [] }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            },
          );
        }
        if (
          url.includes('/api/v1/me/schedules')
          || url.includes('/api/v1/agents')
          || url.includes('/api/v1/assistants')
        ) {
          return new Response(JSON.stringify({ code: 'OK', data: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(JSON.stringify({ code: 'OK', data: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );

    render(
      <TestQueryProvider>
        <TestRouter>
          <PersonalSchedulesPanel active />
        </TestRouter>
      </TestQueryProvider>,
    );

    const empty = await screen.findByTestId('personal-schedules-empty');
    expect(empty.textContent).toContain('Assistants are not enabled');
    expect(screen.queryByRole('link', { name: /Ask Assistant/i })).toBeNull();
  });
});

describe('SettingsExtensionPanel', () => {
  it('awaits stylesheet load before mounting and revealing, injects css once, updates props, and unmounts on cleanup', async () => {
    const mount = vi.fn((container: HTMLElement, props: SettingsExtensionMountProps) => {
      container.textContent = `mounted:${props.section}:${props.lang}:${props.theme}`;
      return { update, unmount };
    });
    const update = vi.fn((props: SettingsExtensionMountProps) => {
      expect(props.section).toBe('billing');
    });
    const unmount = vi.fn();
    const loadModule = vi.fn(async (): Promise<SettingsExtensionModule> => ({
      mountSettingsPanel: mount,
    }));

    const { rerender, unmount: reactUnmount } = render(
      <SettingsExtensionPanel
        scriptUrl="/beta/ext.js"
        cssUrl="/beta/ext.css"
        section="account"
        subTab={null}
        lang="en"
        theme="light"
        search="?settings=account"
        onNavigateSection={() => {}}
        onClose={() => {}}
        loadModule={loadModule}
      />,
    );

    const cssLinks = document.head.querySelectorAll('link[data-astrabox-settings-ext-css]');
    expect(cssLinks).toHaveLength(1);
    // Still waiting for stylesheet onload before mounting or revealing.
    await Promise.resolve();
    expect(mount).not.toHaveBeenCalled();
    expect(screen.getByTestId('settings-extension-loading')).toBeTruthy();

    fireEvent.load(cssLinks[0]);
    await waitFor(() => expect(mount).toHaveBeenCalledTimes(1));
    expect(document.head.querySelectorAll('link[data-astrabox-settings-ext-css]')).toHaveLength(1);
    expect(screen.getByTestId('settings-extension-mount').textContent).toBe('mounted:account:en:light');

    rerender(
      <SettingsExtensionPanel
        scriptUrl="/beta/ext.js"
        cssUrl="/beta/ext.css"
        section="billing"
        subTab="invoices"
        lang="zh"
        theme="dark"
        search="?settings=billing&tab=invoices"
        onNavigateSection={() => {}}
        onClose={() => {}}
        loadModule={loadModule}
      />,
    );

    await waitFor(() => expect(update).toHaveBeenCalled());
    expect(mount).toHaveBeenCalledTimes(1);
    expect(document.head.querySelectorAll('link[data-astrabox-settings-ext-css]')).toHaveLength(1);

    reactUnmount();
    expect(unmount).toHaveBeenCalledTimes(1);
  });

  it('resolves immediately if stylesheet already has sheet and times out safely after 2000ms', async () => {
    const preloaded = document.createElement('link');
    preloaded.rel = 'stylesheet';
    preloaded.href = '/beta/ready.css';
    preloaded.setAttribute('data-astrabox-settings-ext-css', '');
    Object.defineProperty(preloaded, 'sheet', { value: {} });
    document.head.appendChild(preloaded);
    await expect(ensureStylesheetLoaded('/beta/ready.css')).resolves.toBeUndefined();

    vi.useFakeTimers();
    try {
      let resolved = false;
      const waiting = ensureStylesheetLoaded('/beta/hanging.css').then(() => {
        resolved = true;
      });
      await Promise.resolve();
      expect(resolved).toBe(false);
      await vi.advanceTimersByTimeAsync(2000);
      await waiting;
      expect(resolved).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows error fallback with fallback link when extension load fails', async () => {
    const loadModule = vi.fn(async () => {
      throw new Error('network error');
    });

    render(
      <SettingsExtensionPanel
        scriptUrl="/beta/broken.js"
        section="billing"
        subTab={null}
        lang="en"
        theme="light"
        search="?settings=billing"
        fallbackUrl="/billing"
        onNavigateSection={() => {}}
        onClose={() => {}}
        loadModule={loadModule}
      />,
    );

    expect(await screen.findByTestId('settings-extension-error')).toBeTruthy();
    const fallback = screen.getByTestId('settings-extension-fallback-link');
    expect(fallback.getAttribute('href')).toBe('/billing');
  });
});

describe('SurfaceNav', () => {
  it('renders Home, Artifacts, and Manage Console links while keeping Connections in Settings', () => {
    render(
      <TestRouter initialEntries={['/agents']}>
        <SidebarProvider>
          <SurfaceNav />
        </SidebarProvider>
      </TestRouter>,
    );

    const links = screen.getAllByRole('link');
    expect(links.map((el) => el.getAttribute('href'))).toEqual([
      '/',
      '/artifacts',
      '/manage/agents',
    ]);
    expect(screen.queryByRole('link', { name: /Connections/i })).toBeNull();
    expect(screen.getByRole('link', { name: /Manage Console/i })).toBeTruthy();
  });
});
