// @vitest-environment jsdom
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { TestRouter } from '@/test/TestRouter';

import i18n from '@/i18n';
import { installGetAnimationsShim } from '@/test/animations';
import { emitModelAccountPrompt } from './modelAccountPrompt';
import { ModelAccountSetupDialog } from './ModelAccountSetupDialog';

const openSettingsCalls: [string, string?][] = [];

vi.mock('@/settings/SettingsContext', () => ({
  useOptionalSettings: () => ({
    openSettings: (tab: string, subtab?: string) => openSettingsCalls.push([tab, subtab]),
  }),
}));

let restoreGetAnimations: (() => void) | undefined;
beforeAll(async () => {
  restoreGetAnimations = installGetAnimationsShim();
  await i18n.changeLanguage('en');
});
afterAll(() => {
  restoreGetAnimations?.();
});
beforeEach(() => {
  openSettingsCalls.length = 0;
});
afterEach(cleanup);

describe('ModelAccountSetupDialog', () => {
  it('opens for MODEL_ACCOUNT_REQUIRED and opens Connections → Models on CTA', async () => {
    const user = userEvent.setup();
    render(
      <TestRouter>
        <ModelAccountSetupDialog />
      </TestRouter>,
    );

    act(() => {
      emitModelAccountPrompt({ status: 409, code: 'MODEL_ACCOUNT_REQUIRED' });
    });

    const dialog = await screen.findByTestId('model-account-setup-dialog');
    expect(dialog.textContent).toContain('Connect a model to start');

    await user.click(screen.getByTestId('model-account-setup-cta'));
    expect(openSettingsCalls).toEqual([['connections', 'models']]);
  });

  it('shows reconnect copy for MODEL_ACCOUNT_SIGN_IN_REQUIRED', async () => {
    render(
      <TestRouter>
        <ModelAccountSetupDialog />
      </TestRouter>,
    );

    act(() => {
      emitModelAccountPrompt({ status: 409, code: 'MODEL_ACCOUNT_SIGN_IN_REQUIRED' });
    });

    const dialog = await screen.findByTestId('model-account-setup-dialog');
    expect(dialog.textContent).toContain('Reconnect your model account');
  });

  it('shows key-rejected copy for MODEL_ACCOUNT_API_KEY_REJECTED', async () => {
    render(
      <TestRouter>
        <ModelAccountSetupDialog />
      </TestRouter>,
    );

    act(() => {
      emitModelAccountPrompt({ status: 409, code: 'MODEL_ACCOUNT_API_KEY_REJECTED' });
    });

    const dialog = await screen.findByTestId('model-account-setup-dialog');
    expect(dialog.textContent).toContain('Check your API key');
  });
});
