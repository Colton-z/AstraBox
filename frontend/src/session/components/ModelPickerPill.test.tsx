// @vitest-environment jsdom
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { ThemeProvider } from 'next-themes';
import { SettingsProvider } from '@/settings';
import { ModelPickerPill } from './ModelPickerPill';

import { installGetAnimationsShim } from '@/test/animations';

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="loc">{`${location.pathname}${location.search}`}</div>;
}

afterEach(cleanup);

let restoreGetAnimations: (() => void) | undefined;

beforeAll(() => {
  restoreGetAnimations = installGetAnimationsShim();
});

afterAll(() => {
  restoreGetAnimations?.();
});

describe('ModelPickerPill (@ui-sdk/react/popover)', () => {
  it('opens popover, searches models, and calls onSelect', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn().mockResolvedValue(undefined);
    render(
      <TestRouter>
        <ModelPickerPill
          currentModel="gpt-6.1-sol"
          defaultModel="gpt-6.3-astra"
          models={[
            { id: 'gpt-6.3-astra', display_name: 'GPT-6.3-Astra' },
            { id: 'gpt-6.1-sol', display_name: 'GPT-6.1-Sol' },
            { id: 'gpt-6-sol', display_name: 'GPT-6-Sol' },
          ]}
          allowCustom={true}
          modelsError={null}
          modelsLoading={false}
          canSwitch={true}
          isBusy={false}
          switching={false}
          onSelect={onSelect}
        />
      </TestRouter>,
    );

    const trigger = screen.getByTestId('session-model-picker');
    expect(trigger.textContent).toContain('GPT-6.1-Sol');

    await user.click(trigger);
    await waitFor(() => {
      expect(screen.getByTestId('session-model-menu')).toBeTruthy();
    });

    const search = screen.getByTestId('session-model-search');
    expect(search.className).toContain('text-base');
    await user.type(search, 'astra');
    const option = screen.getByRole('button', { name: /GPT-6\.3-Astra/i });
    await user.click(option);
    expect(onSelect).toHaveBeenCalledWith('gpt-6.3-astra');
  });

  it('offers custom model ID when allowCustom is enabled', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn().mockResolvedValue(undefined);
    render(
      <TestRouter>
        <ModelPickerPill
          currentModel="claude-sonnet-5-6"
          defaultModel="claude-sonnet-5-6"
          models={[{ id: 'claude-sonnet-5-6', display_name: 'Claude Sonnet 5.6' }]}
          allowCustom={true}
          modelsError={null}
          modelsLoading={false}
          canSwitch={true}
          isBusy={false}
          switching={false}
          onSelect={onSelect}
        />
      </TestRouter>,
    );

    await user.click(screen.getByTestId('session-model-picker'));
    const search = await screen.findByTestId('session-model-search');
    await user.type(search, 'claude-opus-5-6');
    await user.click(screen.getByTestId('session-model-custom-option'));
    expect(onSelect).toHaveBeenCalledWith('claude-opus-5-6');
  });

  it('renders BYOK model options with clean display names and never exposes raw account UUIDs', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn().mockResolvedValue(undefined);
    const byokId = 'byok/mact_444aa2d3b6f741838e7230fc65c3705e/deepseek-v4-pro';
    render(
      <TestRouter>
        <ModelPickerPill
          currentModel={byokId}
          defaultModel="gpt-6.3-astra"
          models={[
            { id: 'gpt-6.3-astra', display_name: 'GPT-6.3-Astra' },
            { id: byokId, display_name: 'deepseek-v4-pro (ds · DeepSeek)' },
          ]}
          allowCustom={false}
          modelsError={null}
          modelsLoading={false}
          canSwitch={true}
          isBusy={false}
          switching={false}
          onSelect={onSelect}
        />
      </TestRouter>,
    );

    const trigger = screen.getByTestId('session-model-picker');
    expect(trigger.textContent).toContain('deepseek-v4-pro (ds · DeepSeek)');
    expect(trigger.textContent).not.toContain('mact_444aa2d3b6f741838e7230fc65c3705e');
    expect(trigger.getAttribute('title')).toBe('deepseek-v4-pro (ds · DeepSeek)');

    await user.click(trigger);
    const menu = await screen.findByTestId('session-model-menu');
    expect(menu.textContent).toContain('deepseek-v4-pro (ds · DeepSeek)');
    expect(menu.textContent).not.toContain('mact_444aa2d3b6f741838e7230fc65c3705e');
    expect(menu.textContent).not.toContain('byok/');
  });

  it('renders ChatGPT plan model options with clean display names and never exposes raw account UUIDs', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn().mockResolvedValue(undefined);
    const cgptId = 'chatgpt/mact_999aa2d3b6f741838e7230fc65c3705e/gpt-5.3-codex';
    render(
      <TestRouter>
        <ModelPickerPill
          currentModel={cgptId}
          defaultModel="glm-5.4"
          models={[
            { id: 'glm-5.4', display_name: 'GLM-5.4' },
            { id: cgptId, display_name: 'GPT-5.3 Codex (me · ChatGPT)' },
          ]}
          allowCustom={false}
          modelsError={null}
          modelsLoading={false}
          canSwitch={true}
          isBusy={false}
          switching={false}
          onSelect={onSelect}
        />
      </TestRouter>,
    );

    const trigger = screen.getByTestId('session-model-picker');
    expect(trigger.textContent).toContain('GPT-5.3 Codex (me · ChatGPT)');
    expect(trigger.textContent).not.toContain('mact_999aa2d3b6f741838e7230fc65c3705e');
    expect(trigger.textContent).not.toContain('chatgpt/');

    await user.click(trigger);
    const menu = await screen.findByTestId('session-model-menu');
    expect(menu.textContent).toContain('GPT-5.3 Codex (me · ChatGPT)');
    expect(menu.textContent).not.toContain('mact_999aa2d3b6f741838e7230fc65c3705e');
    expect(menu.textContent).not.toContain('chatgpt/');
  });

  it('renders Anthropic API key model options cleanly without exposing raw account UUIDs', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn().mockResolvedValue(undefined);
    const antId = 'anthropic/mact_888aa2d3b6f741838e7230fc65c3705e/claude-sonnet-4-6';
    render(
      <TestRouter>
        <ModelPickerPill
          currentModel={antId}
          defaultModel="glm-5.4"
          models={[
            { id: 'glm-5.4', display_name: 'GLM-5.4' },
            { id: antId, display_name: 'Claude Sonnet 4.6 (work · Anthropic)' },
          ]}
          allowCustom={false}
          modelsError={null}
          modelsLoading={false}
          canSwitch={true}
          isBusy={false}
          switching={false}
          onSelect={onSelect}
        />
      </TestRouter>,
    );

    const trigger = screen.getByTestId('session-model-picker');
    expect(trigger.textContent).toContain('Claude Sonnet 4.6 (work · Anthropic)');
    expect(trigger.textContent).not.toContain('mact_888aa2d3b6f741838e7230fc65c3705e');
    expect(trigger.textContent).not.toContain('anthropic/');

    await user.click(trigger);
    const menu = await screen.findByTestId('session-model-menu');
    expect(menu.textContent).toContain('Claude Sonnet 4.6 (work · Anthropic)');
    expect(menu.textContent).not.toContain('mact_888aa2d3b6f741838e7230fc65c3705e');
    expect(menu.textContent).not.toContain('anthropic/');
  });

  it('opens Settings modal on Connections → Models instead of navigating away on modelsError', async () => {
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
    try {
      const user = userEvent.setup();
      render(
        <ThemeProvider attribute="class" defaultTheme="light">
          <TestRouter initialEntries={['/sessions/sess-1']}>
            <SettingsProvider>
              <ModelPickerPill
                currentModel={null}
                defaultModel={null}
                models={[]}
                allowCustom={false}
                modelsError="No provider credentials"
                modelsLoading={false}
                canSwitch={true}
                isBusy={false}
                switching={false}
                onSelect={vi.fn().mockResolvedValue(undefined)}
              />
              <LocationProbe />
            </SettingsProvider>
          </TestRouter>
        </ThemeProvider>,
      );

      await user.click(screen.getByTestId('session-model-picker'));
      const manageBtn = await screen.findByRole('button', { name: 'Manage model accounts' });
      expect(screen.queryByRole('link', { name: 'Manage model accounts' })).toBeNull();
      await user.click(manageBtn);

      await waitFor(() => {
        expect(screen.getByTestId('loc').textContent).toBe('/sessions/sess-1?settings=connections&tab=models');
      });
      expect(await screen.findByTestId('settings-dialog')).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
