// @vitest-environment jsdom
import { describe, it, expect, afterEach, beforeAll, beforeEach, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';

import i18n from '../../i18n';
import { TestQueryProvider } from '@/test/TestQueryProvider';
import { SessionComposerBox } from './SessionComposerBox';

function renderComposer(props: React.ComponentProps<typeof SessionComposerBox>) {
  return render(
    <TestQueryProvider>
      <SessionComposerBox {...props} />
    </TestQueryProvider>,
  );
}

beforeAll(async () => {
  await i18n.changeLanguage('en');
});

const { createObjectURL, revokeObjectURL } = URL;

afterEach(() => {
  cleanup();
  URL.createObjectURL = createObjectURL;
  URL.revokeObjectURL = revokeObjectURL;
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

function sized(file: File, size: number): File {
  Object.defineProperty(file, 'size', { value: size });
  return file;
}

function dropZoneOf(): HTMLElement {
  return screen.getByTestId('composer-prompt').closest('form')!.parentElement!;
}

function drop(files: File[]) {
  fireEvent.drop(dropZoneOf(), { dataTransfer: { files, types: ['Files'] } });
}

describe('SessionComposerBox attachments & drag-drop', () => {
  beforeEach(() => {
    let next = 0;
    URL.createObjectURL = vi.fn(() => `blob:preview-${next++}`);
    URL.revokeObjectURL = vi.fn();
  });

  it('accepts any file type from a drop, whatever the engine', async () => {
    renderComposer(composerProps());

    const attach = screen.getByTestId('composer-attach-button');
    expect(attach.getAttribute('aria-label')).toBe('Attach files');
    // The picker offers every file: no accept filter.
    expect((screen.getByTestId('composer-file-input') as HTMLInputElement).getAttribute('accept')).toBeNull();

    fireEvent.dragEnter(dropZoneOf(), { dataTransfer: { files: [], types: ['Files'] } });
    expect(screen.getByTestId('composer-drop-overlay').textContent).toBe('Drop files to attach to this message');

    const zip = new File([new Uint8Array([80, 75])], 'bundle.zip', { type: 'application/zip' });
    const md = new File(['# Notes'], 'notes.md', { type: '' });
    const empty = new File([], 'empty.log', { type: '' });
    const png = new File([new Uint8Array([137, 80])], 'shot.png', { type: 'image/png' });
    drop([zip, md, empty, png]);

    await waitFor(() => {
      expect(screen.getAllByTestId('composer-attachment').map((el) => el.getAttribute('data-filename')))
        .toEqual(['bundle.zip', 'notes.md', 'empty.log', 'shot.png']);
    });
    // A picture previews from the bytes the page holds.
    const preview = screen.getAllByTestId('composer-attachment')[3];
    expect(preview.tagName).toBe('IMG');
    expect(preview.getAttribute('src')).toMatch(/^blob:preview-/);
    const strip = screen.getByTestId('composer-attachments-strip');
    expect(strip.className).toContain('w-full');
    expect(strip.className).toContain('justify-start');
    expect(screen.queryByTestId('composer-attachment-error')).toBeNull();
  });

  it('refuses a file over 25 MiB and an 11th file, saying why', async () => {
    renderComposer(composerProps());

    const big = sized(new File(['x'], 'recording.mov', { type: 'video/quicktime' }), 25 * 1024 * 1024 + 1);
    drop([big]);
    const tooLarge = await screen.findByTestId('composer-attachment-error');
    expect(tooLarge.textContent).toBe('"recording.mov" is larger than 25 MB, the most one attached file can be.');
    expect(screen.queryByTestId('composer-attachment')).toBeNull();

    fireEvent.click(screen.getByLabelText('Dismiss'));
    drop(Array.from({ length: 11 }, (_, index) => new File(['x'], `part-${index}.txt`, { type: 'text/plain' })));
    await waitFor(() => expect(screen.getAllByTestId('composer-attachment')).toHaveLength(10));
    expect(screen.getByTestId('composer-attachment-error').textContent).toBe('A message carries at most 10 files.');

    // A full composer takes nothing more, from a paste either.
    fireEvent.paste(screen.getByTestId('composer-prompt'), {
      clipboardData: {
        getData: () => '',
        items: [{ kind: 'file', type: 'text/plain', getAsFile: () => new File(['y'], 'more.txt') }],
      },
    });
    expect(screen.getAllByTestId('composer-attachment')).toHaveLength(10);
  });

  it('takes pasted files of any type and leaves pasted words to the textarea', async () => {
    renderComposer(composerProps());
    const textarea = screen.getByTestId('composer-prompt');
    const pdf = new File(['%PDF'], 'spec.pdf', { type: 'application/pdf' });

    const withWords = fireEvent.paste(textarea, {
      clipboardData: {
        getData: (mime: string) => (mime === 'text/plain' ? 'copied text' : ''),
        items: [{ kind: 'file', type: 'application/pdf', getAsFile: () => pdf }],
      },
    });
    // Not cancelled: the controlled textarea's default insertion carries the words.
    expect(withWords).toBe(true);
    await waitFor(() => expect(screen.getAllByTestId('composer-attachment')).toHaveLength(1));

    const fileOnly = fireEvent.paste(textarea, {
      clipboardData: {
        getData: () => '',
        items: [{ kind: 'file', type: 'application/pdf', getAsFile: () => pdf }],
      },
    });
    expect(fileOnly).toBe(false);
    await waitFor(() => expect(screen.getAllByTestId('composer-attachment')).toHaveLength(2));
    expect(screen.queryByTestId('composer-attachment-error')).toBeNull();
  });

  it('hands the send the files themselves and empties the strip', async () => {
    const submitText = vi.fn();
    renderComposer(composerProps({ submitText, draft: 'look' }));
    const md = new File(['# Notes'], 'notes.md', { type: '' });
    const png = new File([new Uint8Array([137, 80])], 'shot.png', { type: 'image/png' });
    drop([md, png]);
    await waitFor(() => expect(screen.getAllByTestId('composer-attachment')).toHaveLength(2));

    fireEvent.click(screen.getByTestId('composer-submit'));

    await waitFor(() => expect(submitText).toHaveBeenCalledTimes(1));
    const [, files] = submitText.mock.calls[0] as [string, File[]];
    expect(files).toHaveLength(2);
    expect(files[0]).toBe(md);
    expect(files[1]).toBe(png);
    await waitFor(() => expect(screen.queryByTestId('composer-attachment')).toBeNull());
  });

  it('sends attachments without words, and Backspace in an empty draft takes back the last one', async () => {
    const handleKeyDown = vi.fn();
    renderComposer(composerProps({ handleKeyDown }));
    expect((screen.getByTestId('composer-submit') as HTMLButtonElement).disabled).toBe(true);

    drop([new File(['a'], 'a.txt'), new File(['b'], 'b.txt')]);
    await waitFor(() => expect(screen.getAllByTestId('composer-attachment')).toHaveLength(2));
    expect((screen.getByTestId('composer-submit') as HTMLButtonElement).disabled).toBe(false);

    fireEvent.keyDown(screen.getByTestId('composer-prompt'), { key: 'Backspace' });
    expect(screen.getAllByTestId('composer-attachment').map((el) => el.getAttribute('data-filename')))
      .toEqual(['a.txt']);
    expect(handleKeyDown).not.toHaveBeenCalled();
  });
});
