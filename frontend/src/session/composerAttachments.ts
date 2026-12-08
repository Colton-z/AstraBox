// Attachments the composer can hand to the engine, and how they get there.
//
// Each engine declares which non-text blocks (`image`, `document`, `file`) and
// limits (`media_types`, `max_bytes`, `max_count`, `max_total_bytes`) it
// accepts natively. Everything here derives the composer's acceptance policy
// from that manifest, validates incoming files against the engine's exact
// limits, and encodes them into the turn-input blocks the engine expects.
import type { FileUIPart } from 'ai';
import { COMPOSER_IMAGE_MEDIA_TYPES } from '../types';
import type {
  EngineCapabilityManifest,
  InputContentTypeLimit,
  TurnInputAttachment,
  TurnInputImage,
} from '../types';

export { COMPOSER_IMAGE_MEDIA_TYPES };
export type {
  InputContentTypeLimit,
  TurnInputAttachment,
  TurnInputDocument,
  TurnInputFile,
  TurnInputImage,
} from '../types';

export type AttachmentKind = 'image' | 'document' | 'file';

export interface ComposerAttachmentPolicy {
  acceptsImages: boolean;
  acceptsDocuments: boolean;
  acceptsFiles: boolean;
  supportsAny: boolean;
  limits: Partial<Record<AttachmentKind, InputContentTypeLimit>>;
  acceptAttribute?: string;
}

export interface StagedAttachmentMeta {
  type?: string;
  name?: string;
  size: number;
}

export type ComposerAttachmentError =
  | { code: 'not_supported_engine'; filename: string }
  | { code: 'unsupported_type'; filename: string; mediaType: string }
  | { code: 'max_bytes'; kind: AttachmentKind; filename: string; limitBytes: number }
  | { code: 'max_count'; kind: AttachmentKind; filename: string; limitCount: number }
  | { code: 'max_total_bytes'; kind: AttachmentKind; filename: string; limitBytes: number };

const DEFAULT_DOCUMENT_MEDIA_TYPES = ['application/pdf', 'text/plain'];

const EXTENSION_MEDIA_TYPES: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.bmp': 'image/bmp',
  '.pdf': 'application/pdf',
  '.txt': 'text/plain',
};

function normalizeMediaType(raw?: string | null): string {
  return String(raw || '').split(';', 1)[0].trim().toLowerCase();
}

export function inferFileMediaType(file: { type?: string; name?: string }): string {
  const direct = normalizeMediaType(file.type);
  if (direct) return direct;
  const name = String(file.name || '').trim().toLowerCase();
  const dot = name.lastIndexOf('.');
  if (dot >= 0) {
    const inferred = EXTENSION_MEDIA_TYPES[name.slice(dot)];
    if (inferred) return inferred;
  }
  return 'application/octet-stream';
}

function mediaTypeAllowed(mediaType: string, allowed?: readonly string[]): boolean {
  if (!allowed || allowed.length === 0) return false;
  if (allowed.includes('*/*')) return true;
  const slash = mediaType.indexOf('/');
  const major = slash > 0 ? mediaType.slice(0, slash) : '';
  return allowed.some((pattern) => pattern === mediaType || (major && pattern === `${major}/*`));
}

export function buildComposerAttachmentPolicy(
  capabilities?: Pick<EngineCapabilityManifest, 'input_content_types' | 'input_content_limits'> | null,
): ComposerAttachmentPolicy {
  const types = new Set(capabilities?.input_content_types ?? []);
  const rawLimits = capabilities?.input_content_limits ?? {};
  const acceptsImages = types.has('image');
  const acceptsDocuments = types.has('document');
  const acceptsFiles = types.has('file');

  const limits: Partial<Record<AttachmentKind, InputContentTypeLimit>> = {};
  if (acceptsImages) {
    const raw = rawLimits.image;
    limits.image = {
      ...raw,
      media_types: raw?.media_types?.length
        ? raw.media_types
        : [...COMPOSER_IMAGE_MEDIA_TYPES],
    };
  }
  if (acceptsDocuments) {
    const raw = rawLimits.document;
    limits.document = {
      ...raw,
      media_types: raw?.media_types?.length
        ? raw.media_types
        : [...DEFAULT_DOCUMENT_MEDIA_TYPES],
    };
  }
  if (acceptsFiles) {
    const raw = rawLimits.file;
    limits.file = {
      ...raw,
      media_types: raw?.media_types?.length ? raw.media_types : ['*/*'],
    };
  }

  const supportsAny = acceptsImages || acceptsDocuments || acceptsFiles;
  let acceptAttribute: string | undefined;
  if (supportsAny && !limits.file?.media_types?.includes('*/*')) {
    const parts = new Set<string>();
    for (const kind of ['image', 'document', 'file'] as const) {
      for (const mime of limits[kind]?.media_types ?? []) {
        parts.add(mime);
        if (mime === 'application/pdf') parts.add('.pdf');
        if (mime === 'text/plain') parts.add('.txt');
      }
    }
    if (parts.size > 0) {
      acceptAttribute = Array.from(parts).join(',');
    }
  }

  return {
    acceptsImages,
    acceptsDocuments,
    acceptsFiles,
    supportsAny,
    limits,
    acceptAttribute,
  };
}

export function classifyFileForPolicy(
  file: { type?: string; name?: string },
  policy: ComposerAttachmentPolicy,
): AttachmentKind | null {
  const mediaType = inferFileMediaType(file);
  if (policy.acceptsImages && mediaTypeAllowed(mediaType, policy.limits.image?.media_types)) {
    return 'image';
  }
  if (policy.acceptsDocuments && mediaTypeAllowed(mediaType, policy.limits.document?.media_types)) {
    return 'document';
  }
  if (policy.acceptsFiles && mediaTypeAllowed(mediaType, policy.limits.file?.media_types)) {
    return 'file';
  }
  return null;
}

export function validateIncomingFiles(
  incoming: readonly File[],
  existing: readonly StagedAttachmentMeta[],
  policy: ComposerAttachmentPolicy,
): { accepted: File[]; errors: ComposerAttachmentError[] } {
  if (incoming.length === 0) return { accepted: [], errors: [] };
  if (!policy.supportsAny) {
    return {
      accepted: [],
      errors: incoming.map((file) => ({
        code: 'not_supported_engine' as const,
        filename: file.name,
      })),
    };
  }

  const counts: Record<AttachmentKind, number> = { image: 0, document: 0, file: 0 };
  const totalBytes: Record<AttachmentKind, number> = { image: 0, document: 0, file: 0 };
  for (const item of existing) {
    const kind = classifyFileForPolicy(item, policy);
    if (!kind) continue;
    counts[kind] += 1;
    totalBytes[kind] += Math.max(0, item.size || 0);
  }

  const accepted: File[] = [];
  const errors: ComposerAttachmentError[] = [];

  for (const file of incoming) {
    const kind = classifyFileForPolicy(file, policy);
    if (!kind) {
      errors.push({
        code: 'unsupported_type',
        filename: file.name,
        mediaType: inferFileMediaType(file),
      });
      continue;
    }
    const rule = policy.limits[kind];
    if (typeof rule?.max_bytes === 'number' && file.size > rule.max_bytes) {
      errors.push({
        code: 'max_bytes',
        kind,
        filename: file.name,
        limitBytes: rule.max_bytes,
      });
      continue;
    }
    if (typeof rule?.max_count === 'number' && counts[kind] + 1 > rule.max_count) {
      errors.push({
        code: 'max_count',
        kind,
        filename: file.name,
        limitCount: rule.max_count,
      });
      continue;
    }
    if (
      typeof rule?.max_total_bytes === 'number'
      && totalBytes[kind] + file.size > rule.max_total_bytes
    ) {
      errors.push({
        code: 'max_total_bytes',
        kind,
        filename: file.name,
        limitBytes: rule.max_total_bytes,
      });
      continue;
    }
    counts[kind] += 1;
    totalBytes[kind] += file.size;
    accepted.push(file);
  }

  return { accepted, errors };
}

function isSupportedImage(mediaType: string): boolean {
  return (COMPOSER_IMAGE_MEDIA_TYPES as readonly string[]).includes(mediaType);
}

/** The images on a clipboard, ignoring anything the engine cannot read. */
export function readPastedImageFiles(clipboard: DataTransfer | null): File[] {
  if (!clipboard) return [];
  const images: File[] = [];
  for (const item of clipboard.items) {
    if (item.kind !== 'file') continue;
    const file = item.getAsFile();
    if (file && isSupportedImage(normalizeMediaType(file.type))) images.push(file);
  }
  return images;
}

/** Read clipboard file items partitioned by the active engine's policy. */
export function readPastedFiles(
  clipboard: DataTransfer | null,
  policy: ComposerAttachmentPolicy,
): { files: File[] } {
  if (!clipboard) return { files: [] };
  const files: File[] = [];
  for (const item of clipboard.items) {
    if (item.kind !== 'file') continue;
    const file = item.getAsFile();
    if (file && classifyFileForPolicy(file, policy) !== null) {
      files.push(file);
    }
  }
  return { files };
}

function parseBase64DataUrl(url: string): { mediaType: string; data: string } | null {
  const match = /^data:([^;,]*)(?:;[^;,=]+=[^;,]+)*;base64,(.*)$/is.exec(url);
  if (!match) return null;
  return {
    mediaType: normalizeMediaType(match[1]),
    data: match[2],
  };
}

/**
 * The image blocks for one submit, read out of the attachments the composer
 * is holding.
 */
export function turnInputImages(files: readonly FileUIPart[]): TurnInputImage[] {
  const images: TurnInputImage[] = [];
  for (const file of files) {
    const parsed = parseBase64DataUrl(String(file.url || ''));
    if (!parsed || !parsed.data) continue;
    const declaredType = normalizeMediaType(file.mediaType);
    if (declaredType && parsed.mediaType && declaredType !== parsed.mediaType) {
      continue;
    }
    const mediaType = declaredType || parsed.mediaType;
    if (!isSupportedImage(mediaType)) continue;
    images.push({
      type: 'image',
      source: { type: 'base64', media_type: mediaType, data: parsed.data },
    });
  }
  return images;
}

/**
 * Convert staged `PromptInput` files into turn-input blocks matching the
 * active engine's declared capabilities and limits.
 */
export function turnInputAttachments(
  files: readonly FileUIPart[],
  policy: ComposerAttachmentPolicy,
): TurnInputAttachment[] {
  const attachments: TurnInputAttachment[] = [];
  for (const file of files) {
    const parsed = parseBase64DataUrl(String(file.url || ''));
    if (!parsed) continue;
    const declaredType = normalizeMediaType(file.mediaType);
    if (
      declaredType
      && parsed.mediaType
      && declaredType !== parsed.mediaType
    ) {
      continue;
    }
    const mediaType =
      declaredType
      || parsed.mediaType
      || inferFileMediaType({ name: file.filename });
    const kind = classifyFileForPolicy(
      { type: mediaType, name: file.filename },
      policy,
    );
    if (!kind) continue;
    if (kind === 'image') {
      if (!parsed.data) continue;
      attachments.push({
        type: 'image',
        source: { type: 'base64', media_type: mediaType, data: parsed.data },
      });
    } else if (kind === 'document') {
      if (!parsed.data) continue;
      attachments.push({
        type: 'document',
        source: { type: 'base64', media_type: mediaType, data: parsed.data },
        ...(file.filename ? { filename: file.filename } : {}),
      });
    } else {
      attachments.push({
        type: 'file',
        filename: String(file.filename || '').trim() || 'attachment',
        source: {
          type: 'base64',
          media_type: mediaType || 'application/octet-stream',
          data: parsed.data,
        },
      });
    }
  }
  return attachments;
}

/** The `content` one turn input is sent as: a string, or blocks. */
export function turnInputContent(
  text: string,
  attachments: readonly TurnInputAttachment[],
): string | Array<{ type: 'text'; text: string } | TurnInputAttachment> {
  if (attachments.length === 0) return text;
  const blocks: Array<{ type: 'text'; text: string } | TurnInputAttachment> = [];
  if (text) blocks.push({ type: 'text', text });
  blocks.push(...attachments);
  return blocks;
}

export function formatAttachmentBytes(bytes?: number | null): string {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes) || bytes < 0) {
    return '';
  }
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) {
    const kb = bytes / 1024;
    return `${Number.isInteger(kb) ? kb : kb.toFixed(1)} KB`;
  }
  const mb = bytes / (1024 * 1024);
  return `${Number.isInteger(mb) ? mb : mb.toFixed(1)} MB`;
}
