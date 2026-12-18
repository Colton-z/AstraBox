// @vitest-environment jsdom
// How the owner's page sends a message that carries files: upload them, then
// send the message naming them, and send it again without losing or
// duplicating them.
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import type { UIMessage } from 'ai';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, readSessionAttachment, sendInput, stageAttachments } from '../../api';
import i18n from '../../i18n';
import type { SessionRecord, StagedAttachment } from '../../types';
import { messageAttachments } from '../sessionMessages';
import { useSessionChat } from './useSessionChat';

vi.mock('../../api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../api')>(),
  sendInput: vi.fn(),
  stageAttachments: vi.fn(),
  readSessionAttachment: vi.fn(),
}));

// The stream is not what these tests are about; the follower only has to exist.
vi.mock('../sessionFollower', () => ({
  SessionFollower: class {
    start() {}
    stop() {}
    writing() { return null; }
    written() { return Promise.resolve(); }
    recordApproval() { return false; }
  },
}));

const SESSION = {
  session_id: 'sess-1',
  state: 'READY',
  current_responses: [],
  held_inputs: [],
} as unknown as SessionRecord;

function staged(attachment_id: string, file: File): StagedAttachment {
  return { attachment_id, name: file.name, media_type: file.type, size: file.size, expires_at: '2026-12-17T00:15:00Z' };
}

function receipt(clientMessageId: string, inputId = 'in-1') {
  return {
    input_id: inputId,
    client_message_id: clientMessageId,
    accepted_at: '2026-12-17T00:00:00Z',
    state: 'pending',
    duplicate: false,
  } as never;
}

function renderChat(messages: UIMessage[] = []) {
  return renderHook(() => useSessionChat({
    sessionId: 'sess-1',
    session: SESSION,
    history: { messages, outputSeq: 0, pendingInteraction: null, hasMore: false, nextCursor: null },
    refresh: async () => ({ detail: null }),
    onSessionChanged: () => {},
    onArtifactAppeared: () => {},
  }));
}

function userIds(messages: readonly UIMessage[]): string[] {
  return messages.filter((message) => message.role === 'user').map((message) => message.id);
}

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
beforeEach(() => vi.resetAllMocks());
afterEach(cleanup);

describe('sending a message with files', () => {
  it('shows it at once, uploads its files, then sends it naming them as images or files', async () => {
    const png = new File([new Uint8Array([137, 80])], 'shot.png', { type: 'image/png' });
    const md = new File(['# Notes'], 'notes.md', { type: '' });
    let finishUpload!: (value: StagedAttachment[]) => void;
    vi.mocked(stageAttachments).mockReturnValue(new Promise((resolve) => { finishUpload = resolve; }));
    vi.mocked(sendInput).mockImplementation(async (_sessionId, body) => receipt(body.client_message_id));
    const { result } = renderChat();

    act(() => result.current.sendMessage('  look at these  ', [png, md]));

    // Shown before the upload finishes, with the files the page holds.
    await waitFor(() => expect(userIds(result.current.messages)).toHaveLength(1));
    const [shown] = result.current.messages;
    expect(shown.parts).toEqual([{ type: 'text', text: 'look at these' }]);
    expect(messageAttachments(shown).map((attachment) => [attachment.name, attachment.kind, attachment.media_type]))
      .toEqual([['shot.png', 'image', 'image/png'], ['notes.md', 'file', 'text/markdown']]);
    expect(result.current.unsent.get(shown.id)?.status).toBe('sending');
    expect(sendInput).not.toHaveBeenCalled();

    // The upload declares the type a typeless file's name implies.
    const [sessionId, uploaded] = vi.mocked(stageAttachments).mock.calls[0];
    expect(sessionId).toBe('sess-1');
    expect(uploaded[0]).toBe(png);
    expect([uploaded[1].name, uploaded[1].type]).toEqual(['notes.md', 'text/markdown']);

    await act(async () => finishUpload([staged('att-png', png), staged('att-md', uploaded[1])]));

    await waitFor(() => expect(sendInput).toHaveBeenCalledTimes(1));
    expect(sendInput).toHaveBeenCalledWith('sess-1', {
      content: 'look at these',
      attachments: [{ attachment_id: 'att-png', kind: 'image' }, { attachment_id: 'att-md', kind: 'file' }],
      client_message_id: shown.id,
    });
    await waitFor(() => expect(result.current.unsent.has(shown.id)).toBe(false));
  });

  it('retries the same message naming the files it already uploaded', async () => {
    const pdf = new File(['%PDF'], 'spec.pdf', { type: 'application/pdf' });
    vi.mocked(stageAttachments).mockResolvedValue([staged('att-pdf', pdf)]);
    vi.mocked(sendInput)
      .mockRejectedValueOnce(new Error('NETWORK_ERROR: the connection dropped'))
      .mockImplementation(async (_sessionId, body) => receipt(body.client_message_id));
    const { result } = renderChat();

    act(() => result.current.sendMessage('', [pdf]));
    await waitFor(() => expect(result.current.unsent.values().next().value?.status).toBe('failed'));
    const [id, entry] = [...result.current.unsent.entries()][0];
    expect(entry.resendAsNew).toBe(false);
    expect(entry.attachments).toEqual([{ attachment_id: 'att-pdf', kind: 'file' }]);

    act(() => result.current.retryUnsent(id));

    await waitFor(() => expect(sendInput).toHaveBeenCalledTimes(2));
    expect(stageAttachments).toHaveBeenCalledTimes(1);
    expect(vi.mocked(sendInput).mock.calls[1]).toEqual(['sess-1', {
      content: '',
      attachments: [{ attachment_id: 'att-pdf', kind: 'file' }],
      client_message_id: id,
    }]);
    await waitFor(() => expect(result.current.unsent.has(id)).toBe(false));
  });

  it('uploads again when the upload itself failed', async () => {
    const csv = new File(['a,b'], 'table.csv', { type: 'text/csv' });
    vi.mocked(stageAttachments)
      .mockRejectedValueOnce(new Error('NETWORK_ERROR: the upload dropped'))
      .mockResolvedValue([staged('att-csv', csv)]);
    vi.mocked(sendInput).mockImplementation(async (_sessionId, body) => receipt(body.client_message_id));
    const { result } = renderChat();

    act(() => result.current.sendMessage('numbers', [csv]));
    await waitFor(() => expect(result.current.unsent.values().next().value?.status).toBe('failed'));
    const [id, entry] = [...result.current.unsent.entries()][0];
    expect(entry.attachments).toBeUndefined();
    expect(sendInput).not.toHaveBeenCalled();

    act(() => result.current.retryUnsent(id));

    await waitFor(() => expect(sendInput).toHaveBeenCalledTimes(1));
    expect(stageAttachments).toHaveBeenCalledTimes(2);
    expect(vi.mocked(sendInput).mock.calls[0][1]).toEqual({
      content: 'numbers',
      attachments: [{ attachment_id: 'att-csv', kind: 'file' }],
      client_message_id: id,
    });
  });

  it('says the files expired, and sends them again as a new message that uploads them again', async () => {
    const png = new File([new Uint8Array([137, 80])], 'shot.png', { type: 'image/png' });
    vi.mocked(stageAttachments)
      .mockResolvedValueOnce([staged('att-old', png)])
      .mockResolvedValueOnce([staged('att-new', png)]);
    vi.mocked(sendInput)
      .mockRejectedValueOnce(new ApiError('INPUT_ATTACHMENT_UNAVAILABLE', 'attachment att-old is unavailable', 409, false))
      .mockImplementation(async (_sessionId, body) => receipt(body.client_message_id, 'in-2'));
    const { result } = renderChat();

    act(() => result.current.sendMessage('again', [png]));
    await waitFor(() => expect(result.current.unsent.values().next().value?.status).toBe('failed'));
    const [failedId, entry] = [...result.current.unsent.entries()][0];
    expect(entry.resendAsNew).toBe(true);
    expect(entry.error).toBe(
      'The attached files expired before this message was sent. Send it again to upload them again.',
    );

    act(() => result.current.retryUnsent(failedId));

    await waitFor(() => expect(sendInput).toHaveBeenCalledTimes(2));
    expect(stageAttachments).toHaveBeenCalledTimes(2);
    expect(vi.mocked(stageAttachments).mock.calls[1][1]).toEqual([png]);
    const [, resent] = vi.mocked(sendInput).mock.calls[1];
    expect(resent.client_message_id).not.toBe(failedId);
    expect(resent.attachments).toEqual([{ attachment_id: 'att-new', kind: 'image' }]);
    await waitFor(() => expect(userIds(result.current.messages)).toEqual([resent.client_message_id]));
  });

  it('sends a refused message from history again by reading its files back', async () => {
    const refused = {
      id: 'cm-refused',
      role: 'user',
      parts: [{ type: 'text', text: 'please' }],
      metadata: {
        input_id: 'in-0',
        state: 'failed',
        failure: { code: 'INPUT_ATTACHMENT_DELIVERY_FAILED', message: 'could not be written' },
        attachments: [{
          attachment_id: 'att-0', kind: 'image', name: 'shot.png', media_type: 'image/png', size: 2,
          path: 'uploads/in-0/shot.png', sent_inline: false,
        }],
      },
    } as unknown as UIMessage;
    vi.mocked(readSessionAttachment).mockResolvedValue(new Blob([new Uint8Array([137, 80])], { type: 'image/png' }));
    vi.mocked(stageAttachments).mockImplementation(async (_sessionId, files) => files.map((file) => staged('att-1', file)));
    vi.mocked(sendInput).mockImplementation(async (_sessionId, body) => receipt(body.client_message_id, 'in-1'));
    const { result } = renderChat([refused]);

    act(() => result.current.sendAgain(refused));

    await waitFor(() => expect(sendInput).toHaveBeenCalledTimes(1));
    expect(readSessionAttachment).toHaveBeenCalledWith('sess-1', 'att-0');
    const [, files] = vi.mocked(stageAttachments).mock.calls[0];
    expect(files.map((file) => [file.name, file.type, file.size])).toEqual([['shot.png', 'image/png', 2]]);
    const [, body] = vi.mocked(sendInput).mock.calls[0];
    expect(body).toEqual({
      content: 'please',
      attachments: [{ attachment_id: 'att-1', kind: 'image' }],
      client_message_id: expect.any(String),
    });
    expect(body.client_message_id).not.toBe('cm-refused');
    await waitFor(() => expect(result.current.resentMessageIds.has('cm-refused')).toBe(true));
  });
});
