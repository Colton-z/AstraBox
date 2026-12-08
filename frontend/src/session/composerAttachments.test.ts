// What the composer is allowed to send, and what it refuses to invent.
//
// The engine reads an image as a base64 content block. Every step between a
// clipboard and that block can lose the picture or produce one the server
// will reject, and both failures look the same to a user: they pasted
// something and the agent never saw it.
import { describe, expect, it } from 'vitest';
import type { FileUIPart } from 'ai';

import {
  buildComposerAttachmentPolicy,
  classifyFileForPolicy,
  readPastedFiles,
  readPastedImageFiles,
  turnInputAttachments,
  turnInputContent,
  turnInputImages,
  validateIncomingFiles,
} from './composerAttachments';

const PNG_DATA = 'iVBORw0KGgo=';

function filePart(overrides: Partial<FileUIPart> = {}): FileUIPart {
  return {
    type: 'file',
    filename: 'slide.png',
    mediaType: 'image/png',
    url: `data:image/png;base64,${PNG_DATA}`,
    ...overrides,
  } as FileUIPart;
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

describe('readPastedImageFiles', () => {
  it('takes the images a slide paste carries', () => {
    const png = new File([new Uint8Array([1])], 'slide.png', { type: 'image/png' });
    const files = readPastedImageFiles(clipboard([
      { kind: 'string', type: 'text/plain' },
      { kind: 'string', type: 'text/html' },
      { kind: 'file', type: 'image/png', file: png },
    ]));
    expect(files).toEqual([png]);
  });

  it('leaves a file the engine cannot read alone', () => {
    // Adding it would show an attachment for something the send would then
    // refuse — worse than not offering to carry it at all.
    const pdf = new File([new Uint8Array([1])], 'deck.pdf', { type: 'application/pdf' });
    expect(readPastedImageFiles(clipboard([
      { kind: 'file', type: 'application/pdf', file: pdf },
    ]))).toEqual([]);
  });

  it('reads nothing off a clipboard that is not there', () => {
    expect(readPastedImageFiles(null)).toEqual([]);
  });
});

describe('turnInputImages', () => {
  it('reads the base64 out of the data URL the composer resolved', () => {
    expect(turnInputImages([filePart()])).toEqual([{
      type: 'image',
      source: { type: 'base64', media_type: 'image/png', data: PNG_DATA },
    }]);
  });

  it('drops an attachment whose URL never became base64', () => {
    // A blob URL means the conversion did not happen. Sending the URL would
    // hand the engine a string that resolves to nothing in the box.
    expect(turnInputImages([filePart({ url: 'blob:http://localhost/abc' })])).toEqual([]);
  });

  it('drops an unsupported media type rather than letting the server refuse it', () => {
    expect(turnInputImages([filePart({
      mediaType: 'image/bmp',
      url: 'data:image/bmp;base64,Qk0=',
    })])).toEqual([]);
  });

  it('drops a data URL whose declared type is not the one it carries', () => {
    expect(turnInputImages([filePart({
      url: `data:image/jpeg;base64,${PNG_DATA}`,
    })])).toEqual([]);
  });
});

describe('turnInputContent', () => {
  it('stays a plain string when the message is only words', () => {
    expect(turnInputContent('hello', [])).toBe('hello');
  });

  it('puts the text before the images it was pasted with', () => {
    const [image] = turnInputImages([filePart()]);
    expect(turnInputContent('look at this', [image])).toEqual([
      { type: 'text', text: 'look at this' },
      image,
    ]);
  });

  it('sends an image with no caption as blocks without an empty text block', () => {
    const [image] = turnInputImages([filePart()]);
    expect(turnInputContent('', [image])).toEqual([image]);
  });
});

describe('buildComposerAttachmentPolicy & validateIncomingFiles', () => {
  const claudePolicy = buildComposerAttachmentPolicy({
    input_content_types: ['text', 'image', 'document'],
    input_content_limits: {
      image: {
        media_types: ['image/png', 'image/jpeg', 'image/gif', 'image/webp'],
        max_bytes: 5 * 1024 * 1024,
        max_count: 20,
        max_total_bytes: 32 * 1024 * 1024,
      },
      document: {
        media_types: ['application/pdf', 'text/plain'],
        max_bytes: 24 * 1024 * 1024,
        max_count: 5,
        max_total_bytes: 24 * 1024 * 1024,
      },
    },
  });

  const dshPolicy = buildComposerAttachmentPolicy({
    input_content_types: ['text', 'image', 'file'],
    input_content_limits: {
      image: {
        media_types: ['image/png', 'image/jpeg', 'image/webp', 'image/gif'],
        max_bytes: 20 * 1024 * 1024,
        max_count: 20,
        max_total_bytes: 200 * 1024 * 1024,
      },
      file: {
        media_types: ['*/*'],
        max_bytes: 50 * 1024 * 1024,
        max_count: 20,
        max_total_bytes: 100 * 1024 * 1024,
      },
    },
  });

  const codexPolicy = buildComposerAttachmentPolicy({
    input_content_types: ['text', 'image'],
    input_content_limits: {
      image: {
        media_types: ['image/png', 'image/jpeg', 'image/gif', 'image/webp'],
        max_bytes: 20 * 1024 * 1024,
        max_count: 10,
        max_total_bytes: 50 * 1024 * 1024,
      },
    },
  });

  it('infers document media type from extension when browser leaves type empty', () => {
    const pdfNoMime = new File([new Uint8Array([1])], 'spec.pdf', { type: '' });
    expect(classifyFileForPolicy(pdfNoMime, claudePolicy)).toBe('document');
    expect(classifyFileForPolicy(pdfNoMime, codexPolicy)).toBeNull();
    expect(classifyFileForPolicy(pdfNoMime, dshPolicy)).toBe('file');
  });

  it('enforces Claude document & image limits and rejects unsupported archives', () => {
    const pdf = new File([new Uint8Array([1, 2])], 'spec.pdf', { type: 'application/pdf' });
    const zip = new File([new Uint8Array([1, 2])], 'archive.zip', { type: 'application/zip' });
    const hugeImage = new File([new Uint8Array(10)], 'huge.png', { type: 'image/png' });
    Object.defineProperty(hugeImage, 'size', { value: 6 * 1024 * 1024 });

    const res = validateIncomingFiles([pdf, zip, hugeImage], [], claudePolicy);
    expect(res.accepted).toEqual([pdf]);
    expect(res.errors).toEqual([
      { code: 'unsupported_type', filename: 'archive.zip', mediaType: 'application/zip' },
      { code: 'max_bytes', kind: 'image', filename: 'huge.png', limitBytes: 5 * 1024 * 1024 },
    ]);
  });

  it('enforces max_count and max_total_bytes against already staged files', () => {
    const policy = buildComposerAttachmentPolicy({
      input_content_types: ['text', 'file'],
      input_content_limits: {
        file: { media_types: ['*/*'], max_bytes: 10, max_count: 2, max_total_bytes: 12 },
      },
    });
    const first = new File([new Uint8Array(8)], 'a.csv', { type: 'text/csv' });
    const second = new File([new Uint8Array(6)], 'b.csv', { type: 'text/csv' });
    const resTotal = validateIncomingFiles(
      [second],
      [{ name: 'existing.csv', type: 'text/csv', size: 8 }],
      policy,
    );
    expect(resTotal.accepted).toEqual([]);
    expect(resTotal.errors).toEqual([
      { code: 'max_total_bytes', kind: 'file', filename: 'b.csv', limitBytes: 12 },
    ]);

    const resCount = validateIncomingFiles(
      [first],
      [
        { name: 'one.csv', type: 'text/csv', size: 1 },
        { name: 'two.csv', type: 'text/csv', size: 1 },
      ],
      policy,
    );
    expect(resCount.accepted).toEqual([]);
    expect(resCount.errors).toEqual([
      { code: 'max_count', kind: 'file', filename: 'a.csv', limitCount: 2 },
    ]);
  });

  it('builds exact TurnInputAttachment shapes for image, document, and zero-byte file', () => {
    const parts: FileUIPart[] = [
      filePart(),
      {
        type: 'file',
        filename: 'spec.pdf',
        mediaType: 'application/pdf',
        url: 'data:application/pdf;base64,JVBERi0=',
      } as FileUIPart,
      {
        type: 'file',
        filename: 'empty.csv',
        mediaType: 'text/csv',
        url: 'data:text/csv;base64,',
      } as FileUIPart,
    ];
    const hermesOrDshLike = buildComposerAttachmentPolicy({
      input_content_types: ['text', 'image', 'document', 'file'],
      input_content_limits: {
        image: { media_types: ['image/png'] },
        document: { media_types: ['application/pdf'] },
        file: { media_types: ['*/*'] },
      },
    });
    expect(turnInputAttachments(parts, hermesOrDshLike)).toEqual([
      {
        type: 'image',
        source: { type: 'base64', media_type: 'image/png', data: PNG_DATA },
      },
      {
        type: 'document',
        filename: 'spec.pdf',
        source: { type: 'base64', media_type: 'application/pdf', data: 'JVBERi0=' },
      },
      {
        type: 'file',
        filename: 'empty.csv',
        source: { type: 'base64', media_type: 'text/csv', data: '' },
      },
    ]);
  });

  it('classifies markdown, structured text, code, and extensionless files across engines', () => {
    const hermesPolicy = buildComposerAttachmentPolicy({
      input_content_types: ['text', 'image', 'document', 'file'],
      input_content_limits: {
        image: { media_types: ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/bmp'] },
        document: { media_types: ['application/pdf'] },
        file: { media_types: ['*/*'] },
      },
    });
    const textOnlyPolicy = buildComposerAttachmentPolicy({ input_content_types: ['text'] });

    expect(claudePolicy.mode).toBe('image_and_document');
    expect(codexPolicy.mode).toBe('image_only');
    expect(dshPolicy.mode).toBe('all_files');
    expect(hermesPolicy.mode).toBe('all_files');
    expect(textOnlyPolicy.mode).toBe('none');

    expect(claudePolicy.acceptAttribute).toContain('.md');
    expect(claudePolicy.acceptAttribute).toContain('.json');

    const candidates = [
      new File(['# Title'], 'report.md', { type: '' }),
      new File(['# Title'], 'report.md', { type: 'text/markdown' }),
      new File(['# Title'], 'report.md', { type: 'application/octet-stream' }),
      new File(['{}'], 'config.json', { type: '' }),
      new File(['a,b'], 'table.csv', { type: 'text/csv' }),
      new File(['print(1)'], 'script.py', { type: '' }),
      new File(['all:'], 'Makefile', { type: '' }),
    ];

    for (const file of candidates) {
      expect(classifyFileForPolicy(file, claudePolicy)).toBe('document');
      // Hermes declares document=['application/pdf'] only, so text files route to `file`.
      expect(classifyFileForPolicy(file, hermesPolicy)).toBe('file');
      expect(classifyFileForPolicy(file, dshPolicy)).toBe('file');
      expect(classifyFileForPolicy(file, codexPolicy)).toBeNull();
    }
  });

  it('serializes octet-stream data URLs via filename fallback and normalizes text/plain documents for Claude', () => {
    const hermesPolicy = buildComposerAttachmentPolicy({
      input_content_types: ['text', 'image', 'document', 'file'],
      input_content_limits: {
        image: { media_types: ['image/png'] },
        document: { media_types: ['application/pdf'] },
        file: { media_types: ['*/*'] },
      },
    });
    const parts: FileUIPart[] = [
      {
        type: 'file',
        filename: 'report.pdf',
        mediaType: '',
        url: 'data:application/octet-stream;base64,JVBERi0=',
      } as FileUIPart,
      {
        type: 'file',
        filename: 'notes.md',
        mediaType: 'text/markdown',
        url: 'data:text/markdown;base64,IyBoZWxsbw==',
      } as FileUIPart,
      {
        type: 'file',
        filename: 'snippet.py',
        mediaType: 'application/octet-stream',
        url: 'data:application/octet-stream;base64,cHJpbnQoMSk=',
      } as FileUIPart,
    ];

    expect(turnInputAttachments(parts, claudePolicy)).toEqual([
      {
        type: 'document',
        filename: 'report.pdf',
        source: { type: 'base64', media_type: 'application/pdf', data: 'JVBERi0=' },
      },
      {
        type: 'document',
        filename: 'notes.md',
        source: { type: 'base64', media_type: 'text/plain', data: 'IyBoZWxsbw==' },
      },
      {
        type: 'document',
        filename: 'snippet.py',
        source: { type: 'base64', media_type: 'text/plain', data: 'cHJpbnQoMSk=' },
      },
    ]);

    expect(turnInputAttachments(parts, hermesPolicy)).toEqual([
      {
        type: 'document',
        filename: 'report.pdf',
        source: { type: 'base64', media_type: 'application/pdf', data: 'JVBERi0=' },
      },
      {
        type: 'file',
        filename: 'notes.md',
        source: { type: 'base64', media_type: 'text/markdown', data: 'IyBoZWxsbw==' },
      },
      {
        type: 'file',
        filename: 'snippet.py',
        source: { type: 'base64', media_type: 'text/x-python', data: 'cHJpbnQoMSk=' },
      },
    ]);
  });

  it('rejects zero-byte images/documents with empty_file while allowing zero-byte generic files', () => {
    const emptyMd = new File([], 'empty.md', { type: 'text/markdown' });
    const emptyPng = new File([], 'empty.png', { type: 'image/png' });

    const claudeRes = validateIncomingFiles([emptyMd, emptyPng], [], claudePolicy);
    expect(claudeRes.accepted).toEqual([]);
    expect(claudeRes.errors).toEqual([
      { code: 'empty_file', kind: 'document', filename: 'empty.md' },
      { code: 'empty_file', kind: 'image', filename: 'empty.png' },
    ]);

    const codexRes = validateIncomingFiles([emptyPng], [], codexPolicy);
    expect(codexRes.accepted).toEqual([]);
    expect(codexRes.errors).toEqual([
      { code: 'empty_file', kind: 'image', filename: 'empty.png' },
    ]);

    const dshRes = validateIncomingFiles([emptyMd], [], dshPolicy);
    expect(dshRes.accepted).toEqual([emptyMd]);
    expect(dshRes.errors).toEqual([]);
  });

  it('partitions pasted files into accepted and rejected based on engine policy', () => {
    const png = new File([new Uint8Array([1])], 'shot.png', { type: 'image/png' });
    const md = new File(['# hi'], 'notes.md', { type: 'text/markdown' });
    const clip = clipboard([
      { kind: 'file', type: 'image/png', file: png },
      { kind: 'file', type: 'text/markdown', file: md },
    ]);

    expect(readPastedFiles(clip, codexPolicy)).toEqual({
      files: [png],
      rejectedFiles: [md],
    });
    expect(readPastedFiles(clip, claudePolicy)).toEqual({
      files: [png, md],
      rejectedFiles: [],
    });
  });
});
