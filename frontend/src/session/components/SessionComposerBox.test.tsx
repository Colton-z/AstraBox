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

    expect(fileInput.accept).toContain('.md');
    expect(screen.getByTestId('composer-attach-button').getAttribute('aria-label')).toContain('images or documents');

    fireEvent.dragEnter(dropZone, {
      dataTransfer: { files: [], types: ['Files'] },
    });
    expect(screen.getByTestId('composer-drop-overlay').textContent).toContain('images or documents');

    // Browser sometimes drops PDFs and Markdown with empty `type`; extension fallback still admits them.
    const pdf = new File([new Uint8Array([37, 80, 68, 70])], 'report.pdf', { type: '' });
    const md = new File(['# Notes'], 'notes.md', { type: '' });
    fireEvent.drop(dropZone, {
      dataTransfer: { files: [pdf, md], types: ['Files'] },
    });

    await waitFor(() => {
      const items = screen.getAllByTestId('composer-attachment');
      expect(items.map((el) => el.getAttribute('data-filename'))).toEqual(['report.pdf', 'notes.md']);
    });
    const strip = screen.getByTestId('composer-attachments-strip');
    expect(strip.className).toContain('w-full');
    expect(strip.className).toContain('justify-start');
    expect(screen.queryByTestId('composer-attachment-error')).toBeNull();

    // Unsupported archive for Claude Code shows an inline error naming supported types and is not staged.
    const zip = new File([new Uint8Array([80, 75])], 'bundle.zip', { type: 'application/zip' });
    fireEvent.drop(dropZone, {
      dataTransfer: { files: [zip], types: ['Files'] },
    });
    const errorEl = await screen.findByTestId('composer-attachment-error');
    expect(errorEl.textContent).toContain('images and documents');
    expect(errorEl.textContent).toContain('Files panel');
    expect(screen.getAllByTestId('composer-attachment')).toHaveLength(2);
  });

  it('shows image-only hints on pi/codex and explains supported formats on drop or file-only paste', async () => {
    render(
      <SessionComposerBox
        {...composerProps({
          engineCapabilities: {
            input_content_types: ['text', 'image'],
            input_content_limits: {
              image: {
                media_types: ['image/png', 'image/jpeg', 'image/gif', 'image/webp'],
                max_bytes: 20 * 1024 * 1024,
              },
            },
          },
        })}
      />,
    );

    const attachBtn = screen.getByTestId('composer-attach-button');
    expect(attachBtn.getAttribute('aria-label')).toContain('Attach images');

    const textarea = screen.getByTestId('composer-prompt') as HTMLTextAreaElement;
    const dropZone = textarea.closest('form')!.parentElement!;
    fireEvent.dragEnter(dropZone, {
      dataTransfer: { files: [], types: ['Files'] },
    });
    expect(screen.getByTestId('composer-drop-overlay').textContent).toContain('Drop images');

    // Dropping a markdown file shows explicit supported image formats instead of a vague error.
    const md = new File(['# Bug report'], 'report.md', { type: 'text/markdown' });
    fireEvent.drop(dropZone, {
      dataTransfer: { files: [md], types: ['Files'] },
    });
    const dropError = await screen.findByTestId('composer-attachment-error');
    expect(dropError.textContent).toContain('PNG, JPEG, GIF, WebP');
    expect(dropError.textContent).toContain('report.md');
    expect(dropError.textContent).toContain('Files panel');

    // Dismiss error, then paste rich text + rejected file: text paste should NOT trigger error.
    fireEvent.click(screen.getByLabelText('Dismiss'));
    expect(screen.queryByTestId('composer-attachment-error')).toBeNull();
    fireEvent.paste(textarea, {
      clipboardData: {
        getData: (mime: string) => (mime === 'text/plain' ? 'copied text' : ''),
        items: [{ kind: 'file', type: 'text/markdown', getAsFile: () => md }],
      },
    });
    expect(screen.queryByTestId('composer-attachment-error')).toBeNull();

    // Pasting an unsupported file with NO text/plain shows the clear unsupported-type explanation.
    fireEvent.paste(textarea, {
      clipboardData: {
        getData: () => '',
        items: [{ kind: 'file', type: 'text/markdown', getAsFile: () => md }],
      },
    });
    const pasteError = await screen.findByTestId('composer-attachment-error');
    expect(pasteError.textContent).toContain('PNG, JPEG, GIF, WebP');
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
