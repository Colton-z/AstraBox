// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { TooltipProvider } from '@/components/ui/tooltip';
import i18n from '@/i18n';
import { installGetAnimationsShim } from '@/test/animations';
import { ConsoleFieldRow, ConsoleSearchSelect, ConsoleTextField } from './ConsoleForm';

let restoreGetAnimations: (() => void) | undefined;
let originalMatchMedia: PropertyDescriptor | undefined;

afterEach(cleanup);
beforeAll(async () => {
  restoreGetAnimations = installGetAnimationsShim();
  originalMatchMedia = Object.getOwnPropertyDescriptor(window, 'matchMedia');
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
  await i18n.changeLanguage('en');
});

afterAll(() => {
  restoreGetAnimations?.();
  if (originalMatchMedia) {
    Object.defineProperty(window, 'matchMedia', originalMatchMedia);
  } else {
    delete (window as { matchMedia?: unknown }).matchMedia;
  }
});

describe('ConsoleFieldRow naming', () => {
  it('names a required searchable field by its label alone, with the marker beside it', () => {
    render(
      <ConsoleFieldRow label="Model" htmlFor="model" required idTag="model">
        <ConsoleSearchSelect
          id="model"
          value=""
          onChange={() => undefined}
          options={[{ value: 'deepseek-v4-flash', label: 'deepseek-v4-flash' }]}
          allowCustom
        />
      </ConsoleFieldRow>,
    );
    // The label element is what `aria-labelledby` names a control with, and
    // that name takes the element whole. Only the label text may live in it.
    const label = document.querySelector('label[for="model"]');
    expect(label?.textContent).toBe('Model');
    expect(screen.getByText('*').getAttribute('aria-hidden')).toBe('true');
    expect(screen.getByRole('combobox', { name: 'Model' })).toBeTruthy();
  });
});

describe('ConsoleFieldRow help tooltip and popover', () => {
  it('moves static help into a toggleable Tooltip beside the label while preserving aria-describedby without duplicating DOM text', () => {
    render(
      <TooltipProvider delay={0} closeDelay={0}>
        <ConsoleFieldRow
          label="Model"
          htmlFor="model-help-test"
          required
          help="Optional. Controls which model responds."
        >
          <ConsoleTextField id="model-help-test" value="" onChange={() => undefined} />
        </ConsoleFieldRow>
      </TooltipProvider>,
    );

    const label = document.querySelector('label[for="model-help-test"]');
    expect(label?.textContent).toBe('Model');
    expect(document.querySelector('[data-slot="field-description"]')).toBeNull();
    // Single copy of the help copy in the DOM (the TooltipContent element itself).
    expect(screen.getAllByText('Optional. Controls which model responds.')).toHaveLength(1);

    const input = screen.getByRole('textbox', { name: 'Model' });
    const describedBy = input.getAttribute('aria-describedby');
    expect(describedBy).toBe('model-help-test-help');
    const helpSpan = document.getElementById('model-help-test-help');
    expect(helpSpan?.textContent).toBe('Optional. Controls which model responds.');
    const helpNode = helpSpan?.closest<HTMLElement>('[data-slot="tooltip-content"]');
    expect(helpNode).toBeTruthy();
    expect(helpNode?.hasAttribute('hidden')).toBe(true);

    const trigger = screen.getByRole('button', { name: 'Field help' });
    expect(trigger.getAttribute('aria-describedby')).toBe(helpNode?.id);
    fireEvent.click(trigger);
    const content = document.querySelector<HTMLElement>('[data-slot="tooltip-content"]');
    expect(content).toBe(helpNode);
    expect(content?.hasAttribute('hidden')).toBe(false);
    expect(content?.textContent).toContain('Optional. Controls which model responds.');
    expect(content?.className).toContain('max-w-[min(20rem,calc(100vw-2rem))]');
    expect(content?.className).toContain('whitespace-normal');
    expect(content?.className).toContain('text-left');
    expect(content?.className).toContain('leading-relaxed');
    expect(content?.className).toContain('font-normal');

    fireEvent.click(trigger);
    const after = document.querySelector<HTMLElement>('[data-slot="tooltip-content"]');
    if (after) {
      expect(after.hasAttribute('data-open')).toBe(false);
      expect(after.hasAttribute('hidden')).toBe(true);
    }
  });

  it('keeps FieldError inline with error taking aria-describedby priority while preserving help trigger', () => {
    render(
      <TooltipProvider delay={0}>
        <ConsoleFieldRow
          label="Timeout"
          htmlFor="timeout"
          help="Seconds before aborting."
          error="Must be a positive integer."
        >
          <ConsoleTextField id="timeout" value="-1" onChange={() => undefined} invalid />
        </ConsoleFieldRow>
      </TooltipProvider>,
    );

    const input = screen.getByRole('textbox', { name: 'Timeout' });
    expect(input.getAttribute('aria-describedby')).toBe('timeout-error');
    const alert = screen.getByRole('alert');
    expect(alert.id).toBe('timeout-error');
    expect(alert.textContent).toBe('Must be a positive integer.');
    expect(screen.getByRole('button', { name: 'Field help' })).toBeTruthy();
  });

  it('renders interactive help inside a Popover without duplicating hidden links', () => {
    render(
      <ConsoleFieldRow
        label="Model"
        htmlFor="interactive-model"
        help={
          <>
            Choose a model. <a href="/manage/model-accounts">Manage accounts</a>
          </>
        }
        helpInteractive
      >
        <ConsoleTextField id="interactive-model" value="" onChange={() => undefined} />
      </ConsoleFieldRow>,
    );

    expect(document.getElementById('interactive-model-help')).toBeNull();
    expect(screen.queryByRole('link', { name: 'Manage accounts' })).toBeNull();

    const trigger = screen.getByRole('button', { name: 'Field help' });
    fireEvent.click(trigger);
    const popover = document.querySelector<HTMLElement>('[data-slot="popover-content"]');
    expect(popover).toBeTruthy();
    expect(popover?.hasAttribute('hidden')).toBe(false);
    expect(screen.getByRole('link', { name: 'Manage accounts' })).toBeTruthy();
  });
});
