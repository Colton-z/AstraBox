// @vitest-environment jsdom
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import type { UIMessage as SDKUIMessage } from 'ai';

import i18n from '../../i18n';
import { MessageList } from './MessageList';

import { installGetAnimationsShim } from '@/test/animations';

const OriginalResizeObserver = globalThis.ResizeObserver;
let restoreGetAnimations: (() => void) | undefined;

beforeAll(async () => {
  await i18n.changeLanguage('en');
  restoreGetAnimations = installGetAnimationsShim();
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterAll(() => {
  restoreGetAnimations?.();
  globalThis.ResizeObserver = OriginalResizeObserver;
});

afterEach(cleanup);

function assistantMessage(id = 'resp-1'): SDKUIMessage {
  return {
    id,
    role: 'assistant',
    parts: [{ type: 'text', text: 'Started a background job.' }],
    metadata: { input_ids: ['in-1'] },
  } as unknown as SDKUIMessage;
}

describe('MessageList continuation pending indicator', () => {
  it('renders waiting row after an assistant message when responseExpected is true without writingMessageId', () => {
    const view = render(
      <MessageList
        messages={[assistantMessage()]}
        sessionId="sess-1"
        writingMessageId={null}
        responseExpected
        firstItemIndex={1000}
        hasMore={false}
        loadingMore={false}
        loadMoreError={null}
        scrollToBottomKey="sess-1"
        onLoadOlder={vi.fn()}
      />,
    );

    expect(screen.getByTestId('response-pending-row')).toBeTruthy();

    // Once the continuation message is actively streaming in the list, do not duplicate pending row.
    view.rerender(
      <MessageList
        messages={[assistantMessage('resp-1'), assistantMessage('resp-2')]}
        sessionId="sess-1"
        writingMessageId="resp-2"
        responseExpected
        firstItemIndex={1000}
        hasMore={false}
        loadingMore={false}
        loadMoreError={null}
        scrollToBottomKey="sess-1"
        onLoadOlder={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('response-pending-row')).toBeNull();

    // At rest (`responseExpected=false`), no pending row is shown after an assistant message.
    view.rerender(
      <MessageList
        messages={[assistantMessage('resp-1')]}
        sessionId="sess-1"
        writingMessageId={null}
        responseExpected={false}
        firstItemIndex={1000}
        hasMore={false}
        loadingMore={false}
        loadMoreError={null}
        scrollToBottomKey="sess-1"
        onLoadOlder={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('response-pending-row')).toBeNull();
  });
});
