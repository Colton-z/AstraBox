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

export type ComposerAttachmentMode =
  | 'none'
  | 'image_only'
  | 'image_and_document'
  | 'document_only'
  | 'all_files'
  | 'custom';

export interface ComposerAttachmentPolicy {
  mode: ComposerAttachmentMode;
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
  | { code: 'empty_file'; kind: AttachmentKind; filename: string }
  | { code: 'max_bytes'; kind: AttachmentKind; filename: string; limitBytes: number }
  | { code: 'max_count'; kind: AttachmentKind; filename: string; limitCount: number }
  | { code: 'max_total_bytes'; kind: AttachmentKind; filename: string; limitBytes: number };

const DEFAULT_DOCUMENT_MEDIA_TYPES = ['application/pdf', 'text/plain'];

const TEXT_DOCUMENT_EXTENSIONS = [
  '.txt',
  '.md',
  '.markdown',
  '.mdx',
  '.csv',
  '.tsv',
  '.json',
  '.jsonl',
  '.yaml',
  '.yml',
  '.xml',
  '.toml',
  '.ini',
  '.log',
  '.html',
  '.css',
  '.js',
  '.jsx',
  '.ts',
  '.tsx',
  '.py',
  '.go',
  '.rs',
  '.java',
  '.c',
  '.cpp',
  '.h',
  '.sh',
  '.sql',
] as const;

const TEXT_DOCUMENT_APPLICATION_TYPES = new Set([
  'application/json',
  'application/ld+json',
  'application/xml',
  'application/yaml',
  'application/x-yaml',
  'application/toml',
  'application/javascript',
  'application/x-javascript',
  'application/typescript',
  'application/x-sh',
  'application/sql',
  'application/graphql',
  'application/x-ndjson',
]);

const EXTENSION_MEDIA_TYPES: Record<string, string> = {
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.bmp': 'image/bmp',
  '.pdf': 'application/pdf',
  '.txt': 'text/plain',
  '.md': 'text/markdown',
  '.markdown': 'text/markdown',
  '.mdx': 'text/markdown',
  '.csv': 'text/csv',
  '.tsv': 'text/tab-separated-values',
  '.json': 'application/json',
  '.jsonl': 'application/x-ndjson',
  '.ndjson': 'application/x-ndjson',
  '.yaml': 'text/yaml',
  '.yml': 'text/yaml',
  '.xml': 'application/xml',
  '.toml': 'application/toml',
  '.ini': 'text/plain',
  '.cfg': 'text/plain',
  '.conf': 'text/plain',
  '.log': 'text/plain',
  '.env': 'text/plain',
  '.gitignore': 'text/plain',
  '.dockerignore': 'text/plain',
  '.editorconfig': 'text/plain',
  '.diff': 'text/plain',
  '.patch': 'text/plain',
  '.html': 'text/html',
  '.htm': 'text/html',
  '.css': 'text/css',
  '.scss': 'text/css',
  '.less': 'text/css',
  '.js': 'text/javascript',
  '.mjs': 'text/javascript',
  '.cjs': 'text/javascript',
  '.jsx': 'text/javascript',
  '.ts': 'text/typescript',
  '.mts': 'text/typescript',
  '.cts': 'text/typescript',
  '.tsx': 'text/typescript',
  '.py': 'text/x-python',
  '.rb': 'text/x-ruby',
  '.go': 'text/x-go',
  '.rs': 'text/x-rust',
  '.java': 'text/x-java-source',
  '.kt': 'text/x-kotlin',
  '.kts': 'text/x-kotlin',
  '.scala': 'text/x-scala',
  '.c': 'text/x-c',
  '.h': 'text/x-c',
  '.cc': 'text/x-c++',
  '.cpp': 'text/x-c++',
  '.cxx': 'text/x-c++',
  '.hpp': 'text/x-c++',
  '.cs': 'text/x-csharp',
  '.php': 'text/x-php',
  '.swift': 'text/x-swift',
  '.sh': 'text/x-sh',
  '.bash': 'text/x-sh',
  '.zsh': 'text/x-sh',
  '.fish': 'text/x-sh',
  '.ps1': 'text/x-sh',
  '.sql': 'application/sql',
  '.graphql': 'application/graphql',
  '.gql': 'application/graphql',
  '.proto': 'text/plain',
  '.tf': 'text/plain',
  '.hcl': 'text/plain',
  '.vue': 'text/plain',
  '.svelte': 'text/plain',
};

const BASENAME_MEDIA_TYPES: Record<string, string> = {
  dockerfile: 'text/plain',
  makefile: 'text/plain',
  readme: 'text/plain',
  license: 'text/plain',
  procfile: 'text/plain',
  gemfile: 'text/plain',
  rakefile: 'text/plain',
};

function normalizeMediaType(raw?: string | null): string {
  return String(raw || '').split(';', 1)[0].trim().toLowerCase();
}

export function isPlainTextDocumentMediaType(mediaType: string): boolean {
  return mediaType.startsWith('text/') || TEXT_DOCUMENT_APPLICATION_TYPES.has(mediaType);
}

export function inferFileMediaType(file: { type?: string; name?: string }): string {
  const direct = normalizeMediaType(file.type);
  if (direct && direct !== 'application/octet-stream') return direct;
  const name = String(file.name || '').trim().toLowerCase();
  const dot = name.lastIndexOf('.');
  if (dot >= 0) {
    const inferred = EXTENSION_MEDIA_TYPES[name.slice(dot)];
    if (inferred) return inferred;
  }
  const basename = name.split(/[\\/]/).pop() ?? name;
  if (basename && BASENAME_MEDIA_TYPES[basename]) {
    return BASENAME_MEDIA_TYPES[basename];
  }
  return direct || 'application/octet-stream';
}

function mediaTypeAllowed(mediaType: string, allowed?: readonly string[]): boolean {
  if (!allowed || allowed.length === 0) return false;
  if (allowed.includes('*/*')) return true;
  const slash = mediaType.indexOf('/');
  const major = slash > 0 ? mediaType.slice(0, slash) : '';
  return allowed.some((pattern) => pattern === mediaType || (major && pattern === `${major}/*`));
}

function documentMediaTypeAllowed(mediaType: string, allowed?: readonly string[]): boolean {
  if (mediaTypeAllowed(mediaType, allowed)) return true;
  return isPlainTextDocumentMediaType(mediaType) && mediaTypeAllowed('text/plain', allowed);
}

function resolveAttachmentMode({
  acceptsImages,
  acceptsDocuments,
  acceptsFiles,
  supportsAny,
  limits,
}: {
  acceptsImages: boolean;
  acceptsDocuments: boolean;
  acceptsFiles: boolean;
  supportsAny: boolean;
  limits: Partial<Record<AttachmentKind, InputContentTypeLimit>>;
}): ComposerAttachmentMode {
  if (!supportsAny) return 'none';
  if (acceptsFiles && limits.file?.media_types?.includes('*/*')) return 'all_files';
  if (acceptsImages && !acceptsDocuments && !acceptsFiles) return 'image_only';
  if (acceptsImages && acceptsDocuments && !acceptsFiles) return 'image_and_document';
  if (!acceptsImages && acceptsDocuments && !acceptsFiles) return 'document_only';
  return 'custom';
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
  const mode = resolveAttachmentMode({
    acceptsImages,
    acceptsDocuments,
    acceptsFiles,
    supportsAny,
    limits,
  });
  let acceptAttribute: string | undefined;
  if (supportsAny && !limits.file?.media_types?.includes('*/*')) {
    const parts = new Set<string>();
    for (const kind of ['image', 'document', 'file'] as const) {
      for (const mime of limits[kind]?.media_types ?? []) {
        parts.add(mime);
        if (mime === 'application/pdf') parts.add('.pdf');
        if (mime === 'text/plain') {
          for (const ext of TEXT_DOCUMENT_EXTENSIONS) parts.add(ext);
        }
      }
    }
    if (parts.size > 0) {
      acceptAttribute = Array.from(parts).join(',');
    }
  }

  return {
    mode,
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
  if (policy.acceptsDocuments && documentMediaTypeAllowed(mediaType, policy.limits.document?.media_types)) {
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
    if ((kind === 'image' || kind === 'document') && file.size === 0) {
      errors.push({
        code: 'empty_file',
        kind,
        filename: file.name,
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
): { files: File[]; rejectedFiles: File[] } {
  if (!clipboard) return { files: [], rejectedFiles: [] };
  const files: File[] = [];
  const rejectedFiles: File[] = [];
  for (const item of clipboard.items) {
    if (item.kind !== 'file') continue;
    const file = item.getAsFile();
    if (!file) continue;
    if (classifyFileForPolicy(file, policy) !== null) {
      files.push(file);
    } else {
      rejectedFiles.push(file);
    }
  }
  return { files, rejectedFiles };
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
      && declaredType !== 'application/octet-stream'
      && parsed.mediaType !== 'application/octet-stream'
      && declaredType !== parsed.mediaType
    ) {
      continue;
    }
    const effectiveType = [declaredType, parsed.mediaType].find(
      (candidate) => Boolean(candidate) && candidate !== 'application/octet-stream',
    );
    const mediaType = inferFileMediaType({
      type: effectiveType,
      name: file.filename,
    });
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
      const docMediaType =
        !mediaTypeAllowed(mediaType, policy.limits.document?.media_types)
        && isPlainTextDocumentMediaType(mediaType)
        && mediaTypeAllowed('text/plain', policy.limits.document?.media_types)
          ? 'text/plain'
          : mediaType;
      attachments.push({
        type: 'document',
        source: { type: 'base64', media_type: docMediaType, data: parsed.data },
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
