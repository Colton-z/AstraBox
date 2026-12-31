import type React from 'react';
import type { HTMLAttributes } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeHighlight from 'rehype-highlight';
import { FileIcon, FileTextIcon, XIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import { localizeDisplayText } from '../../utils/format';

// Construct the syntax highlighter once and share it across all markdown blocks.
const highlightMarkdown = rehypeHighlight();
const sharedHighlight = () => highlightMarkdown;

export interface ConversationBubbleProps extends HTMLAttributes<HTMLDivElement> {
  from: 'user' | 'assistant' | 'system';
}

/** Product-owned outer container for a user or assistant message row. */
export function ConversationBubble({
  from,
  className,
  children,
  ...props
}: ConversationBubbleProps) {
  return (
    <div
      data-slot="conversation-bubble"
      className={cn(
        'group flex w-full max-w-full flex-col gap-2',
        from === 'user' ? 'is-user ml-auto justify-end' : 'is-assistant',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}

export interface ConversationBubbleBodyProps extends HTMLAttributes<HTMLDivElement> {
  from: 'user' | 'assistant' | 'system';
}

/** Bounded message body whose width and clipping rules belong solely to the product. */
export function ConversationBubbleBody({
  from,
  className,
  children,
  ...props
}: ConversationBubbleBodyProps) {
  return (
    <div
      data-slot="conversation-bubble-body"
      className={cn(
        'clip-content flex min-w-0 flex-col gap-2.5 overflow-clip text-sm text-foreground',
        from === 'user'
          ? 'ml-auto w-fit max-w-[85%] rounded-2xl rounded-tr-md border border-border bg-secondary px-3.5 py-2.5'
          : 'w-full max-w-full',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}

/** Single Markdown renderer for transcripts and viewers with table horizontal scrolling. */
export function MarkdownProse({
  text,
  testid,
  className,
}: {
  text: string;
  testid?: string;
  className?: string;
}) {
  return (
    <div
      data-slot="markdown-prose"
      className={cn('markdown min-w-0 max-w-full', className)}
      data-testid={testid}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[sharedHighlight]}
        components={{
          table: ({ children, ...props }) => (
            <div data-slot="markdown-table-scroll" className="my-2 max-w-full overflow-x-auto">
              <table {...props}>{children}</table>
            </div>
          ),
        }}
      >
        {localizeDisplayText(text)}
      </ReactMarkdown>
    </div>
  );
}

/** Left-aligned full-width strip for staged attachments inside the composer. */
export function AttachmentStrip({
  className,
  children,
  ...props
}: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      data-slot="attachment-strip"
      className={cn(
        'flex w-full self-stretch flex-wrap items-center justify-start gap-2 px-3 pt-2.5',
        className,
      )}
      {...props}
    >
      {children}
    </div>
  );
}

export interface AttachmentChipProps {
  filename: string;
  mediaType?: string;
  isImage?: boolean;
  imageSrc?: string;
  isDocument?: boolean;
  sizeLabel?: string | null;
  removeLabel: string;
  onRemove: () => void;
  testId?: string;
}

/** Single-border attachment chip without nested vendor queue pills. */
export function AttachmentChip({
  filename,
  mediaType,
  isImage = false,
  imageSrc,
  isDocument = false,
  sizeLabel,
  removeLabel,
  onRemove,
  testId = 'composer-attachment',
}: AttachmentChipProps) {
  const displayName = filename || mediaType || '';
  return (
    <span
      data-slot="attachment-chip"
      {...(!isImage
        ? {
            'data-testid': testId,
            'data-filename': filename,
            'data-media-type': mediaType,
          }
        : {})}
      className={cn(
        'inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-lg border border-border bg-muted/40 text-xs',
        isImage ? 'p-1 pr-1.5' : 'px-2.5 py-1',
      )}
    >
      {isImage ? (
        <img
          data-testid={testId}
          data-filename={filename}
          src={imageSrc}
          alt={displayName}
          className="size-7 shrink-0 rounded object-cover"
        />
      ) : isDocument ? (
        <FileTextIcon className="size-3.5 shrink-0 text-muted-foreground" />
      ) : (
        <FileIcon className="size-3.5 shrink-0 text-muted-foreground" />
      )}
      <span
        className={cn('truncate text-foreground', isImage ? 'max-w-[180px]' : 'max-w-[240px]')}
        title={displayName}
      >
        {displayName}
      </span>
      {!isImage && sizeLabel ? (
        <span className="shrink-0 text-11 text-muted-foreground">{sizeLabel}</span>
      ) : null}
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        className="size-6 shrink-0 rounded-full opacity-70 hover:opacity-100 sm:size-5"
        aria-label={removeLabel}
        onClick={onRemove}
      >
        <XIcon className="size-3" />
      </Button>
    </span>
  );
}

/** Shrink-to-fit header title whose negative hover margin sits outside the button box. */
export function InlineEditableTitle({
  title,
  tooltip,
  onEdit,
  className,
}: {
  title: string;
  tooltip: string;
  onEdit: () => void;
  className?: string;
}) {
  return (
    <h1
      data-slot="inline-editable-title"
      className={cn('t-h2-tight -mx-1 min-w-0 text-15 tracking-[-0.01em]', className)}
    >
      <button
        type="button"
        title={tooltip}
        className="block max-w-full truncate rounded-md px-1 text-left transition-colors hover:bg-muted"
        onClick={onEdit}
      >
        {title}
      </button>
    </h1>
  );
}
