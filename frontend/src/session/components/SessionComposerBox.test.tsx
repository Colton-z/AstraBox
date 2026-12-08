// @vitest-environment jsdom
import { describe, it, expect, afterEach, beforeAll, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';

import i18n from '../../i18n';
import { SessionComposerBox } from './SessionComposerBox';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});

afterEach(() => {
  cleanup();
});

function composerProps(
  overrides: Partial<React.ComponentProps<typeof SessionComposerBox>> = {},
): React.ComponentProps<typeof SessionComposerBox> {
  return {
    sessionId: 'sess-1',
    hasSlashCommands: false,
    showSlashPopup: false,
    slashPopupRef: createRef<HTMLDivElement | null>(),
    filteredSlashCommands: [],
    slashPopupIndex: 0,
    acceptSlashCommand: vi.fn(),
    submitText: vi.fn(),
    submitLabel: 'Send',
    draft: '',
    setDraft: vi.fn(),
    handleKeyDown: vi.fn(),
    canSend: true,
    isTerminated: false,
    isStreaming: false,
    isSubmitted: false,
    hasPendingInteraction: false,
    permissionMode: 'default',
    permissionModes: ['default'],
    showPermissionMode: false,
    canChangePermissionMode: false,
    modeSwitching: false,
    cyclePermissionMode: vi.fn(async () => {}),
    selectPermissionMode: vi.fn(async () => {}),
    isInterruptSettling: false,
    wrappedStopGeneration: vi.fn(async () => {}),
    ...overrides,
  };
}

describe('SessionComposerBox attachments & drag-drop', () => {
  it('shows attach button and accepts dropped documents aligned with engine limits', async () => {
    render(
      <SessionComposerBox
        {...composerProps({
          engineCapabilities: {
            input_content_types: ['text', 'image', 'document'],
            input_content_limits: {
              image: { media_types: ['image/png'], max_bytes: 5 * 1024 * 1024 },
              document: { media_types: ['application/pdf', 'text/plain'], max_bytes: 24 * 1024 * 1024 },
            },
          },
        })}
      />,
    );

    expect(screen.getByTestId('composer-attach-button')).toBeTruthy();
    const fileInput = screen.getByTestId('composer-file-input') as HTMLInputElement;
    expect(fileInput.accept).toContain('application/pdf');

    const textarea = screen.getByTestId('composer-prompt') as HTMLTextAreaElement;
    const dropZone = textarea.closest('form')!.parentElement!;

    fireEvent.dragEnter(dropZone, {
      dataTransfer: { files: [], types: ['Files'] },
    });
    expect(screen.getByTestId('composer-drop-overlay')).toBeTruthy();

    // Browser sometimes drops PDFs with empty `type`; extension fallback still admits it.
    const pdf = new File([new Uint8Array([37, 80, 68, 70])], 'report.pdf', { type: '' });
    fireEvent.drop(dropZone, {
      dataTransfer: { files: [pdf], types: ['Files'] },
    });

    await waitFor(() => {
      expect(screen.getByTestId('composer-attachment').getAttribute('data-filename')).toBe('report.pdf');
    });
    expect(screen.queryByTestId('composer-attachment-error')).toBeNull();

    // Unsupported archive for Claude Code shows an inline error and is not staged.
    const zip = new File([new Uint8Array([80, 75])], 'bundle.zip', { type: 'application/zip' });
    fireEvent.drop(dropZone, {
      dataTransfer: { files: [zip], types: ['Files'] },
    });
    expect(await screen.findByTestId('composer-attachment-error')).toBeTruthy();
    expect(screen.getAllByTestId('composer-attachment')).toHaveLength(1);
  });

  it('clears incompatible non-image attachments when engine switches to image-only', async () => {
    const props = composerProps({
      engineCapabilities: {
        input_content_types: ['text', 'image', 'document'],
        input_content_limits: {
          image: { media_types: ['image/png'] },
          document: { media_types: ['application/pdf'] },
        },
      },
    });
    const view = render(<SessionComposerBox {...props} />);
    const dropZone = screen.getByTestId('composer-prompt').closest('form')!.parentElement!;
    const pdf = new File([new Uint8Array([37, 80, 68, 70])], 'report.pdf', { type: 'application/pdf' });
    fireEvent.drop(dropZone, {
      dataTransfer: { files: [pdf], types: ['Files'] },
    });
    await screen.findByTestId('composer-attachment');

    view.rerender(
      <SessionComposerBox
        {...props}
        engineCapabilities={{
          input_content_types: ['text', 'image'],
          input_content_limits: { image: { media_types: ['image/png'] } },
        }}
      />,
    );

    await waitFor(() => {
      expect(screen.queryByTestId('composer-attachment')).toBeNull();
    });
  });
});
