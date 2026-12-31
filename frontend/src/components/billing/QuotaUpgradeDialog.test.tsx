// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { ThemeProvider } from 'next-themes';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';
import { SettingsProvider } from '@/settings';
import { installGetAnimationsShim } from '@/test/animations';

const probeAuthSession = vi.hoisted(() => vi.fn());

vi.mock('@/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api')>()),
  probeAuthSession,
}));

import {
  emitQuotaExceeded,
  extractBillingUrlFromPayload,
  isQuotaError,
  sanitizeSafeBillingUrl,
} from './quota';
import { QuotaUpgradeDialog } from './QuotaUpgradeDialog';

let restoreGetAnimations: (() => void) | undefined;

beforeAll(async () => {
  restoreGetAnimations = installGetAnimationsShim();
  await i18n.changeLanguage('en');
});

afterAll(() => {
  restoreGetAnimations?.();
});

beforeEach(() => {
  probeAuthSession.mockReset();
  probeAuthSession.mockResolvedValue({ mode: 'no-auth' });
});

afterEach(() => {
  cleanup();
});

describe('quota helpers and safe billing URL validation', () => {
  it('matches HTTP 402 and explicit quota error codes only', () => {
    expect(isQuotaError(402, 'HTTP_402')).toBe(true);
    expect(isQuotaError(402, '')).toBe(true);
    expect(isQuotaError(429, 'QUOTA_EXCEEDED')).toBe(true);
    expect(isQuotaError(403, 'CREDITS_EXHAUSTED')).toBe(true);
    expect(isQuotaError(409, 'CONCURRENT_SANDBOX_LIMIT')).toBe(true);
    expect(isQuotaError(400, 'BAD_REQUEST')).toBe(false);
    expect(isQuotaError(429, 'RATE_LIMITED')).toBe(false);
    expect(isQuotaError(500, 'INTERNAL_ERROR')).toBe(false);
  });

  it('allows only same-origin relative paths starting with a single slash', () => {
    expect(sanitizeSafeBillingUrl('/billing')).toBe('/billing');
    expect(sanitizeSafeBillingUrl('/account/billing?tab=plan')).toBe('/account/billing?tab=plan');
    expect(sanitizeSafeBillingUrl('  /billing  ')).toBe('/billing');

    expect(sanitizeSafeBillingUrl('//evil.example/billing')).toBeNull();
    expect(sanitizeSafeBillingUrl('/\\evil.example/billing')).toBeNull();
    expect(sanitizeSafeBillingUrl('https://evil.example/billing')).toBeNull();
    expect(sanitizeSafeBillingUrl('http://localhost/billing')).toBeNull();
    expect(sanitizeSafeBillingUrl('javascript:alert(1)')).toBeNull();
    expect(sanitizeSafeBillingUrl('data:text/html,<script>alert(1)</script>')).toBeNull();
    expect(sanitizeSafeBillingUrl('/billing\r\nheader: x')).toBeNull();
    expect(sanitizeSafeBillingUrl('billing')).toBeNull();
    expect(sanitizeSafeBillingUrl('')).toBeNull();
    expect(sanitizeSafeBillingUrl(null)).toBeNull();
  });

  it('extracts the first safe billing_url from nested error envelopes', () => {
    expect(
      extractBillingUrlFromPayload({
        error: {
          evidence: { billing_url: '//evil.example/pay' },
          billing_url: '/billing/safe',
        },
      }),
    ).toBe('/billing/safe');
    expect(
      extractBillingUrlFromPayload({
        data: { billing_url: '/account/plan' },
      }),
    ).toBe('/account/plan');
    expect(
      extractBillingUrlFromPayload({
        error: { evidence: { billing_url: 'https://external.example/pay' } },
      }),
    ).toBeNull();
  });
});

describe('QuotaUpgradeDialog', () => {
  it('opens on quota event with a safe relative billing link and closes on Escape', async () => {
    render(<QuotaUpgradeDialog />);
    expect(screen.queryByRole('dialog')).toBeNull();

    act(() => {
      emitQuotaExceeded({
        status: 402,
        code: 'CREDITS_EXHAUSTED',
        billingUrl: '/account/billing',
      });
    });

    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('Credits exhausted');
    expect(dialog.textContent).not.toMatch(/casdoor|litellm|autumn/i);
    const link = screen.getByTestId('quota-billing-link');
    expect(link.getAttribute('href')).toBe('/account/billing');
    expect(screen.queryByTestId('quota-admin-hint')).toBeNull();
    expect(probeAuthSession).not.toHaveBeenCalled();

    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('falls back to /api/v1/auth/session links.billing when error detail has no safe link', async () => {
    probeAuthSession.mockResolvedValue({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
      links: { billing: '/billing/upgrade' },
    });
    render(<QuotaUpgradeDialog />);

    act(() => {
      emitQuotaExceeded({
        status: 402,
        code: 'QUOTA_EXCEEDED',
        billingUrl: 'https://blocked.example/billing',
      });
    });

    const link = await screen.findByTestId('quota-billing-link');
    expect(link.getAttribute('href')).toBe('/billing/upgrade');
    expect(screen.getByText('Quota limit reached')).toBeTruthy();
  });

  it('degrades to clear copy and admin contact hint when no safe billing link exists', async () => {
    probeAuthSession.mockResolvedValue({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
      links: { billing: '//evil.example/pay' },
    });
    render(<QuotaUpgradeDialog />);

    act(() => {
      emitQuotaExceeded({
        status: 409,
        code: 'CONCURRENT_SANDBOX_LIMIT',
        billingUrl: null,
      });
    });

    expect(await screen.findByText('Concurrent sandbox limit reached')).toBeTruthy();
    await waitFor(() => {
      expect(probeAuthSession).toHaveBeenCalledTimes(1);
    });
    expect(screen.queryByTestId('quota-billing-link')).toBeNull();
    expect(screen.getByTestId('quota-admin-hint')).toBeTruthy();

    fireEvent.click(screen.getAllByRole('button', { name: 'Close' })[0]);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('uses explicit sessionBillingUrl prop without probing', async () => {
    render(<QuotaUpgradeDialog sessionBillingUrl="/billing" />);

    act(() => {
      emitQuotaExceeded({ status: 402, code: 'HTTP_402', billingUrl: null });
    });

    const link = await screen.findByTestId('quota-billing-link');
    expect(link.getAttribute('href')).toBe('/billing');
    expect(probeAuthSession).not.toHaveBeenCalled();
  });

  it('opens the unified Settings modal on billing when a Cloud billing extension section exists', async () => {
    if (!window.matchMedia) {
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
    probeAuthSession.mockResolvedValue({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        sections: [{ id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 }],
      },
    });
    function LocationProbe() {
      const location = useLocation();
      return <div data-testid="quota-location">{`${location.pathname}${location.search}`}</div>;
    }
    render(
      <ThemeProvider attribute="class" defaultTheme="light">
        <TestRouter initialEntries={['/sessions/s-42']}>
          <SettingsProvider>
            <QuotaUpgradeDialog />
            <LocationProbe />
          </SettingsProvider>
        </TestRouter>
      </ThemeProvider>,
    );
    await waitFor(() => expect(probeAuthSession).toHaveBeenCalledTimes(1));

    act(() => {
      emitQuotaExceeded({ status: 402, code: 'CREDITS_EXHAUSTED', billingUrl: '/billing' });
    });

    const action = await screen.findByTestId('quota-billing-link');
    expect(action.tagName).toBe('BUTTON');
    fireEvent.click(action);

    await waitFor(() => {
      expect(screen.getByTestId('quota-location').textContent).toBe('/sessions/s-42?settings=billing');
    });
    expect(screen.getByTestId('settings-dialog')).toBeTruthy();
  });
});
