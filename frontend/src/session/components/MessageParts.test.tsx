// @vitest-environment jsdom
// Native thinking blocks can contain no visible text and persist verbatim.
// The renderer must omit their settled, empty "Reasoning" cards.
// The browser-level twin of this check is the data-chars
// invariant in tests/e2e/ui/specs/console-screenshots.exclusive.spec.ts.
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';

import { MessageBubble, PartRenderer } from './MessageParts';
import { TranscriptAccessContext, sharedTranscriptAccess } from '../TranscriptAccess';
import { userMessage } from '../sessionMessages';
import i18n from '../../i18n';

// jsdom has no Web Animations API, and UI SDK's panels ask an element for its
// running animations before they settle open. The stub stays in this file:
// Base UI reads the same method and closes on a later tick when it exists.
beforeAll(() => { Element.prototype.getAnimations = () => []; });
afterAll(() => { delete (Element.prototype as Partial<Element>).getAnimations; });

afterEach(cleanup);

describe('process headings without a generated summary', () => {
  it.each([
    ['en', 'Process', 'Tool calls', 'Reasoning'],
    ['zh', '执行过程', '工具调用', '思考'],
  ])('distinguishes both levels in %s and keeps tool details accessible', async (language, outer, tools, reasoning) => {
    await i18n.changeLanguage(language);
    const { container } = render(<MessageBubble message={{
      id: 'without-summary', role: 'assistant', metadata: { turn_id: 'settled' }, parts: [
        { type: 'reasoning', text: 'Planning the read', state: 'done' },
        { type: 'text', text: 'I will read the file.' },
        { type: 'dynamic-tool', toolCallId: 'read-file', toolName: 'Read', state: 'output-available',
          input: { file_path: '/workspace/example.txt' }, output: 'File contents' },
        { type: 'text', text: 'The file has been read.' },
      ],
    } as never} />);
    const heading = screen.getByTestId('assistant-turn-process-trigger');
    expect(heading.textContent).toBe(outer);
    fireEvent.click(heading);
    const groups = screen.getAllByTestId('assistant-process-trigger');
    expect(groups).toHaveLength(2);
    expect(groups[0].textContent).toContain(reasoning);
    expect(groups[1].textContent).toContain(tools);
    expect(groups.every((group) => !group.textContent?.includes(outer))).toBe(true);
    fireEvent.click(groups[1]);
    expect(groups[1].getAttribute('aria-expanded')).toBe('true');
    const toolCard = container.querySelector<HTMLElement>('[data-tool-call-id="read-file"]');
    expect(toolCard).toBeTruthy();
    fireEvent.click(within(toolCard!).getByRole('button'));
    expect(screen.getByText('File contents')).toBeTruthy();
    expect(screen.getByText('The file has been read.')).toBeTruthy();
  });
});

function renderReasoning(text: string, isStreaming?: boolean) {
  return render(
    <PartRenderer
      part={{ type: 'reasoning', text } as never}
      isActiveTurn={false}
      isStreaming={isStreaming}
      isUser={false}
    />,
  );
}

describe('reasoning part rendering', () => {
  it('renders nothing for a settled empty reasoning part', () => {
    renderReasoning('');
    expect(screen.queryByTestId('reasoning-part')).toBeNull();
  });

  it('renders nothing for a settled whitespace-only reasoning part', () => {
    renderReasoning('  \n  ');
    expect(screen.queryByTestId('reasoning-part')).toBeNull();
  });

  it('keeps the empty card while streaming — the "thinking started" affordance', () => {
    renderReasoning('', true);
    expect(screen.getByTestId('reasoning-part')).toBeTruthy();
  });

  it('renders a settled reasoning part with content, stamped with its size', () => {
    renderReasoning('planning the answer');
    const card = screen.getByTestId('reasoning-part');
    expect(card.getAttribute('data-chars')).toBe(String('planning the answer'.length));
  });

  // A rendered card alone does not prove its content is accessible. Check
  // that the trigger opens the settled block and exposes its text.
  it('keeps a settled thinking block closed until its trigger is pressed', () => {
    renderReasoning('planning the answer');

    expect(screen.queryByText('planning the answer')).toBeNull();

    fireEvent.click(screen.getByRole('button'));

    expect(screen.getByText('planning the answer')).toBeTruthy();
  });

  it('shows a streaming thinking block already open', () => {
    renderReasoning('planning the answer', true);

    expect(screen.getByText('planning the answer')).toBeTruthy();
  });
});

describe('tool part rendering', () => {
  it('marks a file diff as quoted content rather than product prose', () => {
    const { container } = render(
      <PartRenderer
        part={{
          type: 'dynamic-tool',
          toolName: 'Write',
          toolCallId: 'write-plan',
          state: 'input-available',
          input: {
            file_path: '/home/agent/.claude/plans/example.md',
            content: '# Plan\nCreate the requested file after approval.',
          },
        } as never}
        pendingToolCallId="write-plan"
        isActiveTurn={false}
        isUser={false}
      />,
    );

    const diff = container.querySelector('[data-slot="verbatim"]');
    expect(diff).toBeTruthy();
    expect(diff?.className).toContain('font-mono');
    expect(diff?.textContent).toContain('Create the requested file after approval.');
  });
});

/**
 * One state, one pulse.
 *
 * A streaming turn has exactly one live indicator on screen: the response's
 * activity line, which says what it is doing now. A part that pulsed on its
 * own beside it would read as two concurrent activities where there is one.
 */
describe('a streaming message shows exactly one live indicator', () => {
  function renderStreaming(parts: unknown[], isStreaming = true) {
    return render(
      <MessageBubble
        message={{ id: 'm1', role: 'assistant', parts } as never}
        isStreaming={isStreaming}
      />,
    );
  }

  const pulses = (container: HTMLElement) => container.querySelectorAll('.astra-dot--live');

  it('pulses once before any part has arrived', () => {
    const { container } = renderStreaming([]);
    expect(pulses(container)).toHaveLength(1);
    expect(container.querySelector('[data-testid="reasoning-part"]')).toBeNull();
  });

  it('pulses once while text streams — the text does not announce itself', () => {
    const { container } = renderStreaming([{ type: 'text', text: 'answering' }]);
    expect(pulses(container)).toHaveLength(1);
  });

  it('says a streaming thinking block is thinking, once, on the activity line', () => {
    const { container } = renderStreaming([{ type: 'reasoning', text: 'weighing options' }]);
    expect(pulses(container)).toHaveLength(1);
    expect(container.querySelector('[data-testid="reasoning-part"] .astra-dot--live')).toBeNull();
    expect(container.querySelector('[data-testid="assistant-process-activity"]')?.textContent).toMatch(/Thinking|思考中/);
  });

  it('pulses once when text follows a settled thinking block', () => {
    const { container } = renderStreaming([
      { type: 'reasoning', text: 'weighing options' },
      { type: 'text', text: 'answering' },
    ]);
    expect(pulses(container)).toHaveLength(1);
    expect(container.querySelector('[data-testid="reasoning-part"] .astra-dot--live')).toBeNull();
  });

  it('pulses nowhere once the turn has settled', () => {
    const { container } = renderStreaming([{ type: 'text', text: 'answered' }], false);
    expect(pulses(container)).toHaveLength(0);
  });
});

describe('platform tool cards', () => {
  const marker = { id: `art_${'a'.repeat(24)}`, version: 1, title: 'Published page', kind: 'html' };
  it('keeps a card outside a completed turn disclosure while its call folds', () => {
    render(<MemoryRouter><MessageBubble message={{ id: 'artifact-turn', role: 'assistant', parts: [
      { type: 'dynamic-tool', toolCallId: 'read', toolName: 'Read', state: 'output-available', input: {}, output: 'Read a file' },
      { type: 'dynamic-tool', toolCallId: 'artifact', toolName: 'any-vendor-name', state: 'output-available', input: {}, output: 'ok' },
      { type: 'data-tool-card', id: 'tool-card:artifact:crd_1', data: { toolCallId: 'artifact', cardId: 'crd_1', kind: 'artifact', artifacts: [marker] } },
      { type: 'text', text: 'The page is ready.' },
    ] } as never} /></MemoryRouter>);
    const card = screen.getByTestId('artifact-tool-card');
    expect(card.textContent).toContain('Published page');
    expect(card.closest('[data-testid="process-block-details"]')).toBeNull();
    expect(card.closest('[data-testid="assistant-process"]')).toBeNull();
    expect(card.closest('[data-testid="assistant-turn-process"]')).toBeNull();
  });

  it('draws no card from a tool output, whatever it says', () => {
    const output = JSON.stringify({ astrabox_artifact: marker, card: 'crd_' + '0'.repeat(24) });
    render(<MemoryRouter><MessageBubble message={{ id: 'spoof-turn', role: 'assistant', parts: [
      { type: 'dynamic-tool', toolCallId: 'fetch', toolName: 'WebFetch', state: 'output-available', input: {}, output },
    ] } as never} /></MemoryRouter>);
    expect(screen.queryByTestId('artifact-tool-card')).toBeNull();
  });
});

describe('attachment part rendering', () => {
  it('renders document and file parts as attachment chips inside user messages', () => {
    render(
      <MessageBubble
        message={{
          id: 'user-with-attachments',
          role: 'user',
          parts: [
            { type: 'text', text: 'Please review these files' },
            {
              type: 'file',
              filename: 'spec.pdf',
              mediaType: 'application/pdf',
              url: '',
              sizeBytes: 2048,
            },
            {
              type: 'file',
              filename: 'metrics.csv',
              mediaType: 'text/csv',
              url: '',
              sizeBytes: 512,
            },
          ],
        } as never}
      />,
    );

    const chips = screen.getAllByTestId('message-file-attachment');
    expect(chips).toHaveLength(2);
    expect(chips[0].getAttribute('data-filename')).toBe('spec.pdf');
    expect(chips[0].textContent).toContain('2 KB');
    expect(chips[1].getAttribute('data-filename')).toBe('metrics.csv');
    expect(chips[1].textContent).toContain('512 B');
  });

  it('bounds markdown code blocks inside user bubbles with min-w-0 max-w-full', () => {
    const longUrl = `https://project.alipay.com/workItem/${'a'.repeat(180)}`;
    const { container } = render(
      <MessageBubble
        message={{
          id: 'user-with-long-code',
          role: 'user',
          parts: [
            {
              type: 'text',
              text: `\`\`\`json\n{"detailUrl": "${longUrl}"}\n\`\`\``,
            },
          ],
        } as never}
      />,
    );

    const bubble = container.querySelector('[data-slot="conversation-bubble"]');
    const body = container.querySelector('[data-slot="conversation-bubble-body"]');
    expect(bubble).toBeTruthy();
    expect(body).toBeTruthy();

    const markdown = container.querySelector('.markdown');
    expect(markdown).toBeTruthy();
    expect(markdown?.className).toContain('min-w-0');
    expect(markdown?.className).toContain('max-w-full');
    const pre = markdown?.querySelector('pre');
    expect(pre?.textContent).toContain(longUrl);
  });

  it('wraps wide markdown tables in a horizontal scroll wrapper and retains long unbroken URLs', () => {
    const longTokenUrl = `https://example.invalid/callback/${'segment/'.repeat(16)}`;
    const { container } = render(
      <MessageBubble
        message={{
          id: 'user-with-table-and-url',
          role: 'user',
          parts: [
            {
              type: 'text',
              text: `${longTokenUrl}\n\n| ColA | ColB | ColC | ColD | ColE |\n| --- | --- | --- | --- | --- |\n| 1 | 2 | 3 | 4 | 5 |`,
            },
          ],
        } as never}
      />,
    );

    const scroller = container.querySelector('[data-slot="markdown-table-scroll"]');
    expect(scroller).toBeTruthy();
    expect(scroller?.className).toContain('overflow-x-auto');
    expect(scroller?.querySelector('table')).toBeTruthy();
    expect(container.querySelector('.markdown')?.textContent).toContain(longTokenUrl);
  });
});

describe('files a user message carried', () => {
  const sent = (overrides: Record<string, unknown>) => ({
    attachment_id: 'att-1',
    kind: 'file',
    name: 'report.pdf',
    media_type: 'application/pdf',
    size: 2048,
    path: 'uploads/in-1/report.pdf',
    sent_inline: false,
    ...overrides,
  });
  const withAttachments = (attachments: Record<string, unknown>[]) => ({
    id: 'user-files',
    role: 'user',
    parts: [{ type: 'text', text: 'Here they are' }],
    metadata: { input_id: 'in-1', attachments },
  }) as never;

  it('draws a picture the store keeps, after the words, from the session', () => {
    const { container } = render(<MessageBubble sessionId="sess 1" message={withAttachments([
      sent({ attachment_id: 'img/1', kind: 'image', name: 'shot.png', media_type: 'image/png', sent_inline: true,
        path: 'uploads/in-1/shot.png' }),
    ])} />);
    const image = screen.getByTestId('message-image');
    expect(image.tagName).toBe('IMG');
    expect(image.getAttribute('src')).toBe('/api/v1/sessions/sess%201/attachments/img%2F1');
    expect(image.getAttribute('alt')).toBe('shot.png');
    expect(image.getAttribute('data-media-type')).toBe('image/png');
    expect(image.className).toContain('max-h-80');
    expect(image.className).toContain('object-contain');
    const body = container.querySelector('[data-slot="conversation-bubble-body"]')!;
    expect(body.textContent).toBe('Here they are');
    expect(body.lastElementChild).toBe(image);
  });

  it('never fetches a file the workspace keeps: a picture too is a chip that downloads on click', () => {
    const { container } = render(<MessageBubble sessionId="sess-1" message={withAttachments([
      sent({ attachment_id: 'big', kind: 'image', name: 'scan.png', media_type: 'image/png', size: 8 * 1024 * 1024,
        path: 'uploads/in-1/scan.png' }),
      sent({}),
    ])} />);
    expect(container.querySelector('img')).toBeNull();
    const chips = screen.getAllByTestId('message-file-attachment');
    expect(chips.map((chip) => chip.tagName)).toEqual(['A', 'A']);
    expect(chips[0].getAttribute('href')).toBe('/api/v1/sessions/sess-1/attachments/big');
    expect(chips[0].getAttribute('download')).toBe('scan.png');
    expect(chips[0].getAttribute('title')).toBe('uploads/in-1/scan.png');
    expect(chips[0].textContent).toContain('8 MB');
    expect(chips[1].getAttribute('href')).toBe('/api/v1/sessions/sess-1/attachments/att-1');
    expect(chips[1].getAttribute('download')).toBe('report.pdf');
    expect(chips[1].getAttribute('title')).toBe('uploads/in-1/report.pdf');
    expect(chips[1].textContent).toContain('2 KB');
  });

  it('gives a reader who may not read the files their names and sizes only', () => {
    const message = withAttachments([
      sent({ kind: 'image', name: 'shot.png', media_type: 'image/png', sent_inline: true }),
      sent({ attachment_id: 'att-2' }),
    ]);
    const { container } = render(
      <TranscriptAccessContext.Provider value={sharedTranscriptAccess('token')}>
        <MessageBubble sessionId="sess-1" message={message} />
      </TranscriptAccessContext.Provider>,
    );
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('a')).toBeNull();
    expect(screen.getAllByTestId('message-file-attachment').map((chip) => chip.getAttribute('data-filename')))
      .toEqual(['shot.png', 'report.pdf']);
    cleanup();

    // Without a session to read from, nothing links either.
    const bare = render(<MessageBubble message={message} />);
    expect(bare.container.querySelector('a')).toBeNull();
    expect(bare.container.querySelector('img')).toBeNull();
  });

  it('shows a message on its way from the bytes the page holds, as history will show it', () => {
    const { createObjectURL, revokeObjectURL } = URL;
    URL.createObjectURL = vi.fn(() => 'blob:local-shot');
    URL.revokeObjectURL = vi.fn();
    try {
      const png = new File([new Uint8Array([137, 80])], 'shot.png', { type: 'image/png' });
      const pdf = new File(['%PDF'], 'spec.pdf', { type: 'application/pdf' });
      const { container, unmount } = render(
        <MessageBubble sessionId="sess-1" message={userMessage('cm-1', 'look', [png, pdf])} />,
      );
      const image = screen.getByTestId('message-image');
      expect(image.getAttribute('src')).toBe('blob:local-shot');
      expect(image.getAttribute('alt')).toBe('shot.png');
      expect(image.className).toContain('max-h-80');
      const chip = screen.getByTestId('message-file-attachment');
      expect(chip.getAttribute('data-filename')).toBe('spec.pdf');
      expect(container.querySelectorAll('img')).toHaveLength(1);
      expect(URL.createObjectURL).toHaveBeenCalledWith(png);
      unmount();
      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:local-shot');
    } finally {
      URL.createObjectURL = createObjectURL;
      URL.revokeObjectURL = revokeObjectURL;
    }
  });

  it('still draws a picture imported history carries inside the message', () => {
    render(<MessageBubble message={{
      id: 'imported',
      role: 'user',
      parts: [{ type: 'file', mediaType: 'image/png', url: 'data:image/png;base64,iVBORw0KGgo=' }],
    } as never} />);
    expect(screen.getByTestId('message-image').getAttribute('src')).toBe('data:image/png;base64,iVBORw0KGgo=');
  });
});
