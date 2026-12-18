// The files a message carries, from the composer to the upload.
//
// Every file of a message is uploaded first (`stageAttachments`) and the
// message then names it. The server writes each one into the agent's
// workspace and, when the engine reads that format natively and the file is
// small, also sends it inside the model message. What the engine accepts is
// therefore the server's decision: the composer takes any file, within the
// limits the upload route enforces.
import type { AttachmentKind, SentAttachmentRef, StagedAttachment } from '../types';

/** The most files one message carries. */
export const MAX_ATTACHMENTS = 10;
/** The largest file a message carries, in bytes. */
export const MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024;

/**
 * Image types a message shows as a picture: the ones a browser renders
 * without running anything the file says. The server serves exactly these
 * inline and everything else as a download.
 */
const PICTURE_MEDIA_TYPES: ReadonlySet<string> = new Set([
  'image/png',
  'image/jpeg',
  'image/gif',
  'image/webp',
]);

export type ComposerAttachmentError =
  | { code: 'too_many'; limitCount: number }
  | { code: 'too_large'; filename: string; limitBytes: number };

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

/**
 * The file as it is uploaded: with the media type its name implies when the
 * browser gave it none. A part without a type goes out as
 * `application/octet-stream`, and the server records what the part says.
 */
export function withInferredMediaType(file: File): File {
  const mediaType = inferFileMediaType(file);
  if (mediaType === normalizeMediaType(file.type) || mediaType === 'application/octet-stream') return file;
  return new File([file], file.name, { type: mediaType, lastModified: file.lastModified });
}

/** How a message shows a file of this type. */
export function attachmentKind(mediaType: string): AttachmentKind {
  return PICTURE_MEDIA_TYPES.has(normalizeMediaType(mediaType)) ? 'image' : 'file';
}

/** How the message names the files staged for it, in the order they were uploaded. */
export function sentAttachmentRefs(staged: readonly StagedAttachment[]): SentAttachmentRef[] {
  return staged.map((file) => ({ attachment_id: file.attachment_id, kind: attachmentKind(file.media_type) }));
}

/**
 * The incoming files the composer can add beside the `existingCount` it holds:
 * at most `MAX_ATTACHMENTS` in all, each at most `MAX_ATTACHMENT_BYTES`.
 * Every type is accepted, an empty file too.
 */
export function validateIncomingFiles(
  incoming: readonly File[],
  existingCount: number,
): { accepted: File[]; errors: ComposerAttachmentError[] } {
  const accepted: File[] = [];
  const errors: ComposerAttachmentError[] = [];
  let tooMany = false;
  for (const file of incoming) {
    if (file.size > MAX_ATTACHMENT_BYTES) {
      errors.push({ code: 'too_large', filename: file.name, limitBytes: MAX_ATTACHMENT_BYTES });
      continue;
    }
    if (existingCount + accepted.length >= MAX_ATTACHMENTS) {
      tooMany = true;
      continue;
    }
    accepted.push(file);
  }
  if (tooMany) errors.push({ code: 'too_many', limitCount: MAX_ATTACHMENTS });
  return { accepted, errors };
}

/** The files on a clipboard, whatever their type. */
export function readPastedFiles(clipboard: DataTransfer | null): File[] {
  if (!clipboard) return [];
  const files: File[] = [];
  for (const item of clipboard.items) {
    if (item.kind !== 'file') continue;
    const file = item.getAsFile();
    if (file) files.push(file);
  }
  return files;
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
