// What the composer lets a message carry, and how the upload names it.
//
// The server decides what reaches the engine natively; the composer only
// enforces the upload route's own limits. Every file type is a message's to
// carry, and the type the upload part declares is the one the server records.
import { describe, expect, it } from 'vitest';

import {
  MAX_ATTACHMENTS,
  MAX_ATTACHMENT_BYTES,
  attachmentKind,
  inferFileMediaType,
  readPastedFiles,
  sentAttachmentRefs,
  validateIncomingFiles,
  withInferredMediaType,
} from './composerAttachments';

function sized(file: File, size: number): File {
  Object.defineProperty(file, 'size', { value: size });
  return file;
}

function clipboard(entries: Array<{ kind: string; type: string; file?: File }>): DataTransfer {
  return {
    items: entries.map((entry) => ({
      kind: entry.kind,
      type: entry.type,
      getAsFile: () => entry.file ?? null,
    })),
  } as unknown as DataTransfer;
}

describe('validateIncomingFiles', () => {
  it('accepts any file type, an empty file too', () => {
    const files = [
      new File([new Uint8Array([80, 75])], 'bundle.zip', { type: 'application/zip' }),
      new File(['MZ'], 'tool.exe', { type: 'application/x-msdownload' }),
      new File([], 'empty.bin', { type: '' }),
      new File(['# Notes'], 'notes.md', { type: '' }),
      new File([new Uint8Array([1])], 'shot.heic', { type: 'image/heic' }),
    ];
    expect(validateIncomingFiles(files, 0)).toEqual({ accepted: files, errors: [] });
  });

  it('refuses a file over 25 MiB and keeps the rest', () => {
    const big = sized(new File(['x'], 'video.mov', { type: 'video/quicktime' }), MAX_ATTACHMENT_BYTES + 1);
    const atLimit = sized(new File(['x'], 'dump.bin', { type: '' }), MAX_ATTACHMENT_BYTES);
    const { accepted, errors } = validateIncomingFiles([big, atLimit], 0);
    expect(MAX_ATTACHMENT_BYTES).toBe(25 * 1024 * 1024);
    expect(accepted).toEqual([atLimit]);
    expect(errors).toEqual([{ code: 'too_large', filename: 'video.mov', limitBytes: MAX_ATTACHMENT_BYTES }]);
  });

  it('takes no more than 10 files in all, counting those already held', () => {
    const files = Array.from({ length: 4 }, (_, index) => new File(['x'], `f${index}.txt`));
    const { accepted, errors } = validateIncomingFiles(files, MAX_ATTACHMENTS - 2);
    expect(MAX_ATTACHMENTS).toBe(10);
    expect(accepted).toEqual(files.slice(0, 2));
    expect(errors).toEqual([{ code: 'too_many', limitCount: MAX_ATTACHMENTS }]);

    const eleven = Array.from({ length: 11 }, (_, index) => new File(['x'], `g${index}.txt`));
    const fromEmpty = validateIncomingFiles(eleven, 0);
    expect(fromEmpty.accepted).toHaveLength(10);
    expect(fromEmpty.errors).toEqual([{ code: 'too_many', limitCount: 10 }]);
  });
});

describe('the type an upload declares', () => {
  it('reads the type from the name when the browser gave none', () => {
    const md = withInferredMediaType(new File(['# Notes'], 'notes.md', { type: '' }));
    expect(md.type).toBe('text/markdown');
    expect(md.name).toBe('notes.md');
    expect(withInferredMediaType(new File(['{}'], 'config.json', { type: 'application/octet-stream' })).type)
      .toBe('application/json');
    expect(inferFileMediaType({ name: 'Makefile', type: '' })).toBe('text/plain');
  });

  it('keeps a file whose type is already said, or that nothing names', () => {
    const png = new File([new Uint8Array([1])], 'shot.png', { type: 'image/png' });
    expect(withInferredMediaType(png)).toBe(png);
    const unknown = new File(['?'], 'blob.xyz', { type: '' });
    expect(withInferredMediaType(unknown)).toBe(unknown);
  });

  it('shows the four picture types as images and everything else as a file', () => {
    for (const mediaType of ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'IMAGE/PNG; q=1']) {
      expect(attachmentKind(mediaType)).toBe('image');
    }
    for (const mediaType of ['image/svg+xml', 'image/bmp', 'image/heic', 'application/pdf', 'text/plain', '']) {
      expect(attachmentKind(mediaType)).toBe('file');
    }
  });

  it('names staged files by id, as an image or a file, in upload order', () => {
    expect(sentAttachmentRefs([
      { attachment_id: 'a1', name: 'shot.png', media_type: 'image/png', size: 3, expires_at: 'x' },
      { attachment_id: 'a2', name: 'spec.pdf', media_type: 'application/pdf', size: 9, expires_at: 'x' },
    ])).toEqual([
      { attachment_id: 'a1', kind: 'image' },
      { attachment_id: 'a2', kind: 'file' },
    ]);
  });
});

describe('readPastedFiles', () => {
  it('takes every file on the clipboard and ignores its strings', () => {
    const png = new File([new Uint8Array([1])], 'shot.png', { type: 'image/png' });
    const md = new File(['# hi'], 'notes.md', { type: 'text/markdown' });
    expect(readPastedFiles(clipboard([
      { kind: 'string', type: 'text/plain' },
      { kind: 'file', type: 'image/png', file: png },
      { kind: 'file', type: 'text/markdown', file: md },
    ]))).toEqual([png, md]);
    expect(readPastedFiles(null)).toEqual([]);
  });
});
