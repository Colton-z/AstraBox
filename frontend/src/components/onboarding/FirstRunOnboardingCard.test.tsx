// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { ThemeProvider } from 'next-themes';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';
import { SettingsProvider } from '@/settings';
import { installGetAnimationsShim } from '@/test/animations';
import {
  FirstRunOnboardingCard,
  onboardingDismissedKey,
} from './FirstRunOnboardingCard';

let restoreGetAnimations: (() => void) | undefined;

beforeAll(async () => {
  restoreGetAnimations = installGetAnimationsShim();
  await i18n.changeLanguage('en');
});

afterAll(() => {
  restoreGetAnimations?.();
});

afterEach(() => {
  cleanup();
  localStorage.clear();
});

function renderCard(props: {
  userId?: string | null;
  sessionCount: number | null | undefined;
  hasAgents?: boolean;
  onStartFirstConversation?: () => void;
  onDismiss?: () => void;
}) {
  return render(
    <TestRouter>
      <FirstRunOnboardingCard
        userId={props.userId}
        sessionCount={props.sessionCount}
        hasAgents={props.hasAgents ?? true}
        onStartFirstConversation={props.onStartFirstConversation}
        onDismiss={props.onDismiss}
      />
    </TestRouter>,
  );
}

describe('FirstRunOnboardingCard', () => {
  it('renders the 3 concise steps when the user has zero sessions and has not dismissed it', () => {
    const onStart = vi.fn();
    renderCard({ userId: 'u-new', sessionCount: 0, hasAgents: true, onStartFirstConversation: onStart });

    expect(screen.getByTestId('first-run-onboarding')).toBeTruthy();
    expect(screen.getByText('Get started in 30 seconds')).toBeTruthy();
    expect(screen.getByText('Choose a model or connect an account')).toBeTruthy();
    expect(screen.getByText('Optional: attach Skills & MCP')).toBeTruthy();
    expect(screen.getByText('Start your first conversation')).toBeTruthy();
    expect(screen.queryByRole('link', { name: 'Model accounts' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Model accounts' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Configure Agents' }).getAttribute('href')).toBe('/manage/agents');
  });

  it('opens Settings modal on Connections → Models when clicking step 1', async () => {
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
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        status: 200,
        ok: true,
        json: async () => ({ authenticated: false }),
      }) as Response),
    );
    function LocationProbe() {
      const location = useLocation();
      return <div data-testid="loc">{`${location.pathname}${location.search}`}</div>;
    }
    try {
      const user = userEvent.setup();
      render(
        <ThemeProvider attribute="class" defaultTheme="light">
          <TestRouter initialEntries={['/agents']}>
            <SettingsProvider>
              <FirstRunOnboardingCard userId="u-open" sessionCount={0} hasAgents />
              <LocationProbe />
            </SettingsProvider>
          </TestRouter>
        </ThemeProvider>,
      );

      await user.click(screen.getByRole('button', { name: 'Model accounts' }));
      expect(screen.getByTestId('loc').textContent).toBe('/agents?settings=connections&tab=models');
      expect(await screen.findByTestId('settings-dialog')).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('calls onStartFirstConversation when clicking the step 3 button', async () => {
    const user = userEvent.setup();
    const onStart = vi.fn();
    renderCard({ userId: 'u-new', sessionCount: 0, hasAgents: true, onStartFirstConversation: onStart });

    await user.click(screen.getByRole('button', { name: 'Choose an Agent' }));
    expect(onStart).toHaveBeenCalledTimes(1);
  });

  it('shows wait copy instead of a start button when there are no Agents yet', () => {
    renderCard({ userId: 'u-new', sessionCount: 0, hasAgents: false });

    expect(screen.queryByRole('button', { name: 'Choose an Agent' })).toBeNull();
    expect(screen.getByText('Create an Agent first')).toBeTruthy();
  });

  it('hides when sessionCount is positive or unknown', () => {
    const { rerender } = renderCard({ userId: 'u-existing', sessionCount: 2 });
    expect(screen.queryByTestId('first-run-onboarding')).toBeNull();

    rerender(
      <TestRouter>
        <FirstRunOnboardingCard userId="u-existing" sessionCount={null} hasAgents />
      </TestRouter>,
    );
    expect(screen.queryByTestId('first-run-onboarding')).toBeNull();

    rerender(
      <TestRouter>
        <FirstRunOnboardingCard userId="u-existing" sessionCount={undefined} hasAgents />
      </TestRouter>,
    );
    expect(screen.queryByTestId('first-run-onboarding')).toBeNull();
  });

  it('persists dismissal per user in localStorage across remounts', async () => {
    const user = userEvent.setup();
    const onDismiss = vi.fn();
    const first = renderCard({ userId: 'u-1', sessionCount: 0, onDismiss });

    await user.click(screen.getByTestId('onboarding-dismiss'));
    expect(onDismiss).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('first-run-onboarding')).toBeNull();
    expect(localStorage.getItem(onboardingDismissedKey('u-1'))).toBe('1');
    first.unmount();

    // Same user stays dismissed.
    const second = renderCard({ userId: 'u-1', sessionCount: 0 });
    expect(screen.queryByTestId('first-run-onboarding')).toBeNull();
    second.unmount();

    // A different user still sees onboarding.
    renderCard({ userId: 'u-2', sessionCount: 0 });
    expect(screen.getByTestId('first-run-onboarding')).toBeTruthy();
  });

  it('falls back to a global key when userId is absent', async () => {
    const user = userEvent.setup();
    renderCard({ userId: null, sessionCount: 0 });

    await user.click(screen.getByTestId('onboarding-dismiss'));
    expect(localStorage.getItem(onboardingDismissedKey(null))).toBe('1');
  });

  it('renders Chinese copy cleanly without internal brands', async () => {
    await i18n.changeLanguage('zh');
    try {
      const { container } = renderCard({ userId: 'u-zh', sessionCount: 0 });
      expect(screen.getByText('30 秒快速上手')).toBeTruthy();
      expect(container.textContent).not.toMatch(/casdoor|litellm|autumn/i);
    } finally {
      await i18n.changeLanguage('en');
    }
  });
});
