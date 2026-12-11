/** Read native DSH mainline events and preserve independent prose blocks. */
import type { MessageRecord } from './astraApi';

export interface NativeEvent {
  type: string;
  seq: number;
  data: Record<string, unknown>;
}

export function events(value: unknown): NativeEvent[] {
  if (Array.isArray(value)) return value.flatMap(events);
  if (!value || typeof value !== 'object') return [];
  const row = value as Record<string, unknown>;
  if (typeof row.type === 'string' && typeof row.seq === 'number' && row.data) {
    return [row as unknown as NativeEvent];
  }
  return Object.values(row).flatMap(events);
}

export function textBlockValues(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((block) => block?.type === 'text').map((block) => String(block.text));
}

export function channelReplyText(parts: unknown): string {
  if (!Array.isArray(parts)) return '';
  let lastText = -1;
  for (let index = 0; index < parts.length; index += 1) {
    const part = parts[index];
    if (part?.type === 'text' && String(part.text ?? '').trim().length > 0) {
      lastText = index;
    }
  }
  if (lastText < 0) return '';
  let afterTool = -1;
  for (let index = 0; index < lastText; index += 1) {
    const kind = String(parts[index]?.type ?? '');
    if (kind === 'dynamic-tool' || kind.startsWith('tool-')) {
      afterTool = index;
    }
  }
  return parts
    .slice(afterTool + 1, lastText + 1)
    .filter((part) => part?.type === 'text' && String(part.text ?? '').trim().length > 0)
    .map((part) => String(part.text))
    .join('\n\n')
    .trim();
}

export function textBlocks(value: unknown): string {
  return textBlockValues(value).join('\n');
}

/** The text parts of a history message, one entry per part. */
export function messageProseBlocks(message: MessageRecord): string[] {
  return textBlockValues(message.parts);
}
