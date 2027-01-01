// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { ThemeProvider } from 'next-themes';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';
import { SidebarProvider } from '@/components/ui/sidebar';
import { SettingsProvider } from '@/settings';
import { installGetAnimationsShim } from '@/test/animations';
import type { UserInfo } from '@/types';
import { UserMenu } from './UserMenu';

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
  if (!Element.prototype.scrollIntoView) {
    Element.prototype.scrollIntoView = vi.fn();
  }
  stubMatchMedia();
});

afterAll(() => {
  restoreGetAnimations?.();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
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
  return <div data-testid="location-probe">{`${location.pathname}${location.search}`}</div>;
}

function renderMenu(
  initialEntry = '/sessions/s-1',
  props: { compact?: boolean; userInfo?: UserInfo } = { compact: true },
) {
  return render(
    <ThemeProvider attribute="class" defaultTheme="system" enableSystem>
      <TestRouter initialEntries={[initialEntry]}>
        <SidebarProvider>
          <SettingsProvider>
            <UserMenu userInfo={props.userInfo} compact={props.compact} />
            <LocationProbe />
          </SettingsProvider>
        </SidebarProvider>
      </TestRouter>
    </ThemeProvider>,
  );
}

async function openMenu() {
  const trigger = await screen.findByTestId('user-menu-trigger');
  fireEvent.click(trigger);
  return trigger;
}

describe('UserMenu unified settings menu', () => {
  it('renders identity header, settings, connections, billing fallback link, and sign out without inline theme/language controls or duplicate console item', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Alice' },
      links: {
        account: '/account/settings',
        billing: '/billing?tab=plan',
      },
    });
    const assign = vi.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...originalLocation, assign },
    });
    try {
      renderMenu('/sessions/s-1', {
        compact: false,
        userInfo: {
          user_id: 'u-1',
          display_name: 'Alice',
          avatar_url: null,
          email: null,
          is_admin: false,
          is_guest: false,
          roles: ['user'],
        },
      });
      await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
      await openMenu();

      expect(screen.getByTestId('user-menu-identity').textContent).toContain('Alice');
      const settingsItem = await screen.findByRole('menuitem', { name: 'Settings' });
      const connectionsItem = await screen.findByRole('menuitem', { name: 'Connections' });
      const billingItem = await screen.findByRole('menuitem', { name: 'Billing & Plan' });
      const signOutItem = await screen.findByRole('menuitem', { name: 'Sign out' });

      // Inline theme & language controls moved out of the dropdown; Manage Console lives in SurfaceNav.
      expect(screen.queryByRole('combobox', { name: 'Language' })).toBeNull();
      expect(screen.queryByRole('menuitem', { name: 'Personal schedules' })).toBeNull();
      expect(screen.queryByRole('menuitem', { name: 'Manage Console' })).toBeNull();
      expect(screen.queryByTestId('user-menu-console')).toBeNull();
      expect(screen.queryByRole('menuitem', { name: 'Help & terms' })).toBeNull();

      expect(billingItem.className).toContain('min-h-10');
      expect(billingItem.className).toContain('md:min-h-0');

      const items = screen.getAllByRole('menuitem');
      expect(items.indexOf(settingsItem)).toBeLessThan(items.indexOf(connectionsItem));
      expect(items.indexOf(connectionsItem)).toBeLessThan(items.indexOf(billingItem));
      expect(items.indexOf(billingItem)).toBeLessThan(items.indexOf(signOutItem));

      fireEvent.click(billingItem);
      expect(assign).toHaveBeenCalledWith('/billing?tab=plan');

      await openMenu();
      fireEvent.click(await screen.findByRole('menuitem', { name: 'Settings' }));
      expect(await screen.findByTestId('settings-dialog')).toBeTruthy();
      expect(screen.getByTestId('location-probe').textContent).toBe('/sessions/s-1?settings=general');
    } finally {
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }
  });

  it('renders Help as a standalone /support new-tab link when authLinks.support is present, ignoring legacy support extension sections', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Alice' },
      links: {
        support: '/support',
      },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        sections: [
          { id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 },
          { id: 'support', label: 'Support', icon: 'life-buoy', order: 70 },
        ],
      },
    });
    renderMenu('/sessions/s-1');
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    await openMenu();

    const helpItem = await screen.findByRole('menuitem', { name: 'Help & terms' });
    expect(helpItem.tagName).toBe('A');
    expect(helpItem.getAttribute('href')).toBe('/support');
    expect(helpItem.getAttribute('target')).toBe('_blank');
    expect(helpItem.getAttribute('rel')).toBe('noopener noreferrer');

    fireEvent.click(helpItem);
    expect(screen.getByTestId('location-probe').textContent).toBe('/sessions/s-1');
    expect(screen.queryByTestId('settings-dialog')).toBeNull();
  });

  it('omits Help when only legacy settings_extension support section exists without links.support', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Alice' },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        sections: [
          { id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 },
          { id: 'support', label: 'Support', icon: 'life-buoy', order: 70 },
        ],
      },
    });
    renderMenu('/sessions/s-1');
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    await openMenu();

    expect(await screen.findByRole('menuitem', { name: 'Billing & Plan' })).toBeTruthy();
    expect(screen.queryByRole('menuitem', { name: 'Help & terms' })).toBeNull();
  });

  it('omits billing when signed in with only unsafe links', async () => {
    stubSession({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Alice' },
      links: {
        account: 'https://evil.example/account',
        billing: '//evil.example/billing',
      },
    });
    renderMenu();
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    await openMenu();

    expect(await screen.findByRole('menuitem', { name: 'Sign out' })).toBeTruthy();
    expect(screen.queryByRole('menuitem', { name: 'Billing & Plan' })).toBeNull();
  });

  it('hides billing, help, and sign out when signed out', async () => {
    stubSession({ authenticated: false });
    renderMenu();
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    await openMenu();

    expect(await screen.findByRole('menuitem', { name: 'Settings' })).toBeTruthy();
    expect(screen.getByRole('menuitem', { name: 'Connections' })).toBeTruthy();
    expect(screen.queryByRole('menuitem', { name: 'Billing & Plan' })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: 'Manage Console' })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: 'Help & terms' })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: 'Sign out' })).toBeNull();
  });
});
