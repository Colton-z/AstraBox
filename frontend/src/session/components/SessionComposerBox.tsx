import type React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Popover as PopoverPrimitive } from '@base-ui/react/popover';
import {
  PromptInput,
  PromptInputTextarea,
  PromptInputFooter,
  PromptInputButton,
  PromptInputSubmit,
  usePromptInputAttachments,
  type AttachmentsContext,
  type PromptInputMessage,
} from '@/components/ai-elements/prompt-input';
import {
  QueueItemAction,
  QueueItemAttachment,
  QueueItemImage,
} from '@/components/ai-elements/queue';
import { ErrorNote, ReadingColumn } from '@/components/shell';
import { Button } from '@/components/ui/button';
import { FileIcon, FileTextIcon, ImageIcon, PaperclipIcon, XIcon } from 'lucide-react';
import {
  buildComposerAttachmentPolicy,
  classifyFileForPolicy,
  formatAttachmentBytes,
  readPastedFiles,
  turnInputAttachments,
  validateIncomingFiles,
  type ComposerAttachmentError,
  type ComposerAttachmentPolicy,
  type TurnInputAttachment,
} from '../composerAttachments';
import type { EngineCapabilityManifest, PermissionMode } from '../../types';
import type { DisplaySlashCommand } from '../slashCommands';
import { PermissionModeStripInline } from './PermissionModeStrip';
import { StopGenerationButton } from './StopGenerationButton';
import { ComposerSpeechInput } from './ComposerSpeechInput';
import type { SpeechInputState } from '@/components/voice/SpeechInput';

const IMAGE_FORMAT_LABELS: Record<string, string> = {
  'image/png': 'PNG',
  'image/jpeg': 'JPEG',
  'image/gif': 'GIF',
  'image/webp': 'WebP',
  'image/bmp': 'BMP',
};

function formatSupportedImageFormats(policy: ComposerAttachmentPolicy): string {
  const labels: string[] = [];
  const seen = new Set<string>();
  for (const mime of policy.limits.image?.media_types ?? []) {
    const label = IMAGE_FORMAT_LABELS[mime.toLowerCase()] ?? mime.toUpperCase();
    if (!seen.has(label)) {
      seen.add(label);
      labels.push(label);
    }
  }
  return labels.length > 0 ? labels.join(', ') : 'PNG, JPEG, GIF, WebP';
}

function describeSupportedTypes(policy: ComposerAttachmentPolicy, t: TFunction): string {
  if (policy.mode === 'image_only') {
    return t('chat:composer.supported_types_images', {
      formats: formatSupportedImageFormats(policy),
    });
  }
  const supportsTextDocs = Boolean(policy.limits.document?.media_types?.includes('text/plain'));
  if (policy.mode === 'image_and_document') {
    return supportsTextDocs
      ? t('chat:composer.supported_types_images_and_documents')
      : t('chat:composer.supported_types_images_and_pdf');
  }
  if (policy.mode === 'document_only') {
    return supportsTextDocs
      ? t('chat:composer.supported_types_documents')
      : t('chat:composer.supported_types_pdf');
  }
  return t('chat:composer.supported_types_generic');
}

function attachButtonLabel(policy: ComposerAttachmentPolicy, t: TFunction): string {
  switch (policy.mode) {
    case 'image_only':
      return t('chat:composer.attach_image');
    case 'image_and_document':
      return t('chat:composer.attach_image_or_document');
    case 'document_only':
      return t('chat:composer.attach_document');
    default:
      return t('chat:composer.attach_file');
  }
}

function dropOverlayLabel(policy: ComposerAttachmentPolicy, t: TFunction): string {
  switch (policy.mode) {
    case 'image_only':
      return t('chat:composer.drop_to_attach_images');
    case 'image_and_document':
      return t('chat:composer.drop_to_attach_images_and_documents');
    case 'document_only':
      return t('chat:composer.drop_to_attach_documents');
    default:
      return t('chat:composer.drop_to_attach');
  }
}

function formatAttachmentError(
  err: ComposerAttachmentError,
  policy: ComposerAttachmentPolicy,
  t: TFunction,
): string {
  switch (err.code) {
    case 'not_supported_engine':
      return t('chat:composer.attachment_error_not_supported_engine');
    case 'unsupported_type':
      return t('chat:composer.attachment_error_unsupported', {
        name: err.filename || err.mediaType,
        supported: describeSupportedTypes(policy, t),
      });
    case 'empty_file':
      return t('chat:composer.attachment_error_empty', {
        name: err.filename,
      });
    case 'max_bytes':
      return t('chat:composer.attachment_error_too_large', {
        name: err.filename,
        limit: formatAttachmentBytes(err.limitBytes),
      });
    case 'max_count':
      return t('chat:composer.attachment_error_count_limit', {
        limit: err.limitCount,
      });
    case 'max_total_bytes':
      return t('chat:composer.attachment_error_total_too_large', {
        limit: formatAttachmentBytes(err.limitBytes),
      });
  }
}

function hasDraggedFiles(dataTransfer: DataTransfer | null): boolean {
  if (!dataTransfer) return false;
  if (dataTransfer.files && dataTransfer.files.length > 0) return true;
  return Array.from(dataTransfer.types ?? []).includes('Files');
}

// Bridges PromptInput's attachment store into SessionComposerBox so drag-drop,
// file-picker, and paste all go through the same engine-limit gate.
function ComposerAttachmentBridge({
  policy,
  attachmentsRef,
  pendingSizesRef,
  sizeByIdRef,
  onRemoveId,
}: {
  policy: ComposerAttachmentPolicy;
  attachmentsRef: React.MutableRefObject<AttachmentsContext | null>;
  pendingSizesRef: React.MutableRefObject<number[]>;
  sizeByIdRef: React.MutableRefObject<Map<string, number>>;
  onRemoveId: (id: string) => void;
}) {
  const { t } = useTranslation();
  const attachments = usePromptInputAttachments();

  attachmentsRef.current = attachments;

  useEffect(() => {
    const activeIds = new Set(attachments.files.map((file) => file.id));
    for (const id of Array.from(sizeByIdRef.current.keys())) {
      if (!activeIds.has(id)) {
        sizeByIdRef.current.delete(id);
      }
    }
    for (const file of attachments.files) {
      if (!sizeByIdRef.current.has(file.id)) {
        const nextSize = pendingSizesRef.current.shift() ?? 0;
        sizeByIdRef.current.set(file.id, nextSize);
      }
    }
  }, [attachments.files, pendingSizesRef, sizeByIdRef]);

  useEffect(() => {
    if (attachments.files.length === 0) return;
    if (!policy.supportsAny) {
      attachments.clear();
      return;
    }
    for (const file of attachments.files) {
      if (classifyFileForPolicy({ type: file.mediaType, name: file.filename }, policy) === null) {
        attachments.remove(file.id);
      }
    }
  }, [attachments, policy]);

  if (!policy.supportsAny || attachments.files.length === 0) return null;
  return (
    <QueueItemAttachment
      data-testid="composer-attachments-strip"
      className="mt-0 flex w-full self-stretch flex-wrap items-center justify-start gap-2 px-3 pt-2.5"
    >
      {attachments.files.map((file) => {
        const kind = classifyFileForPolicy({ type: file.mediaType, name: file.filename }, policy);
        const isImage = kind === 'image' || String(file.mediaType || '').startsWith('image/');
        if (isImage) {
          return (
            <span
              key={file.id}
              className="inline-flex max-w-full min-w-0 items-center gap-1.5 rounded-lg border border-border bg-muted/40 p-1 pr-1.5 text-xs"
            >
              <QueueItemImage
                data-testid="composer-attachment"
                data-filename={file.filename}
                src={file.url}
                alt={file.filename || file.mediaType}
                className="size-7 rounded object-cover"
              />
              <span
                className="max-w-[180px] truncate text-foreground"
                title={file.filename || file.mediaType}
              >
                {file.filename || file.mediaType}
              </span>
              <QueueItemAction
                className="opacity-70 hover:opacity-100"
                aria-label={t('chat:composer.remove_attachment')}
                onClick={() => {
                  onRemoveId(file.id);
                  attachments.remove(file.id);
                }}
              >
                <XIcon className="size-3" />
              </QueueItemAction>
            </span>
          );
        }
        const isDoc =
          kind === 'document'
          || file.mediaType === 'application/pdf'
          || String(file.mediaType || '').startsWith('text/');
        const sizeLabel = formatAttachmentBytes(sizeByIdRef.current.get(file.id));
        return (
          <span
            key={file.id}
            data-testid="composer-attachment"
            data-filename={file.filename}
            data-media-type={file.mediaType}
            className="inline-flex max-w-full min-w-0 items-center gap-1.5 rounded-lg border border-border bg-muted/40 px-2.5 py-1 text-xs"
          >
            {isDoc ? (
              <FileTextIcon className="size-3.5 shrink-0 text-muted-foreground" />
            ) : (
              <FileIcon className="size-3.5 shrink-0 text-muted-foreground" />
            )}
            <span
              className="max-w-[240px] truncate text-foreground"
              title={file.filename || file.mediaType}
            >
              {file.filename || file.mediaType}
            </span>
            {sizeLabel ? (
              <span className="shrink-0 text-11 text-muted-foreground">{sizeLabel}</span>
            ) : null}
            <QueueItemAction
              className="opacity-70 hover:opacity-100"
              aria-label={t('chat:composer.remove_attachment')}
              onClick={() => {
                onRemoveId(file.id);
                attachments.remove(file.id);
              }}
            >
              <XIcon className="size-3" />
            </QueueItemAction>
          </span>
        );
      })}
    </QueueItemAttachment>
  );
}

function ComposerTextarea({
  policy,
  onFilesIncoming,
  ...props
}: React.ComponentProps<typeof PromptInputTextarea> & {
  policy: ComposerAttachmentPolicy;
  onFilesIncoming: (files: File[]) => void;
}) {
  return (
    <PromptInputTextarea
      {...props}
      onPaste={(event) => {
        if (!policy.supportsAny) return;
        const { files, rejectedFiles } = readPastedFiles(event.clipboardData, policy);
        const hasPlainText = Boolean(event.clipboardData.getData('text/plain'));
        if (files.length > 0) {
          // Copying a slide puts its words on the clipboard beside its picture.
          // Taking the picture must not cancel the paste that carries the
          // words: the textarea is controlled, so the default insertion is what
          // puts them in the draft. Pre-empt it only when it has nothing to
          // insert.
          if (!hasPlainText) {
            event.preventDefault();
          }
          onFilesIncoming(files);
          return;
        }
        if (rejectedFiles.length > 0 && !hasPlainText) {
          event.preventDefault();
          onFilesIncoming(rejectedFiles);
        }
      }}
    />
  );
}

function ComposerSubmit({
  hasText,
  supportsAttachments,
  blocked,
  ...props
}: React.ComponentProps<typeof PromptInputSubmit> & {
  hasText: boolean;
  supportsAttachments: boolean;
  blocked: boolean;
}) {
  const attachments = usePromptInputAttachments();
  // An attachment on its own is a message; requiring text would make it
  // unsendable without a caption.
  const hasSomethingToSend = hasText || (supportsAttachments && attachments.files.length > 0);
  return <PromptInputSubmit {...props} disabled={!hasSomethingToSend || blocked} />;
}

// Composer footer used when no pending interaction is active. It contains the
// queued-message strip, slash-command popup, and prompt input.
export function SessionComposerBox({
  userAction,
  sessionId,
  hasSlashCommands,
  showSlashPopup,
  slashPopupRef,
  filteredSlashCommands,
  slashPopupIndex,
  acceptSlashCommand,
  submitText,
  acceptsImages = false,
  engineCapabilities,
  submitLabel,
  draft,
  setDraft,
  handleKeyDown,
  canSend,
  isTerminated,
  isStreaming,
  isSubmitted,
  hasPendingInteraction,
  permissionMode,
  permissionModes,
  showPermissionMode,
  canChangePermissionMode,
  modeSwitching,
  cyclePermissionMode,
  selectPermissionMode,
  isInterruptSettling,
  wrappedStopGeneration,
}: {
  userAction?: React.ReactNode;
  sessionId: string;
  hasSlashCommands: boolean;
  showSlashPopup: boolean;
  slashPopupRef: React.MutableRefObject<HTMLDivElement | null>;
  filteredSlashCommands: DisplaySlashCommand[];
  slashPopupIndex: number;
  acceptSlashCommand: (cmd: string) => void;
  submitText: (rawText: string, attachments?: TurnInputAttachment[]) => void;
  acceptsImages?: boolean;
  engineCapabilities?: Pick<EngineCapabilityManifest, 'input_content_types' | 'input_content_limits'> | null;
  submitLabel: string;
  draft: string;
  setDraft: (draft: string) => void;
  handleKeyDown: (e: React.KeyboardEvent<HTMLTextAreaElement>) => void;
  canSend: boolean;
  isTerminated: boolean;
  isStreaming: boolean;
  isSubmitted: boolean;
  hasPendingInteraction: boolean;
  permissionMode: PermissionMode;
  permissionModes: readonly PermissionMode[];
  showPermissionMode: boolean;
  canChangePermissionMode: boolean;
  modeSwitching: boolean;
  cyclePermissionMode: () => Promise<void>;
  selectPermissionMode: (mode: string) => Promise<void>;
  isInterruptSettling: boolean;
  wrappedStopGeneration: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const [voiceState, setVoiceState] = useState<SpeechInputState>('idle');
  const voiceBusy = voiceState !== 'idle';
  const isBusy = isStreaming || isSubmitted;
  const policyKey = engineCapabilities
    ? JSON.stringify({
        types: engineCapabilities.input_content_types ?? [],
        limits: engineCapabilities.input_content_limits ?? {},
      })
    : (acceptsImages ? 'legacy-image' : 'legacy-text');
  const policy = useMemo(() => {
    const parsed = policyKey === 'legacy-image'
      ? { input_content_types: ['text', 'image'] }
      : policyKey === 'legacy-text'
        ? { input_content_types: ['text'] }
        : (() => {
            const data = JSON.parse(policyKey) as {
              types: string[];
              limits: EngineCapabilityManifest['input_content_limits'];
            };
            return {
              input_content_types: data.types,
              input_content_limits: data.limits,
            };
          })();
    return buildComposerAttachmentPolicy(parsed);
  }, [policyKey]);

  const composerAnchorRef = useRef<HTMLDivElement | null>(null);
  const attachmentsRef = useRef<AttachmentsContext | null>(null);
  const pendingSizesRef = useRef<number[]>([]);
  const sizeByIdRef = useRef<Map<string, number>>(new Map());
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [dragActive, setDragActive] = useState(false);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);

  useEffect(() => {
    setAttachmentError(null);
  }, [policy]);

  const handleIncomingFiles = useCallback(
    (incoming: File[]) => {
      if (incoming.length === 0) return;
      const store = attachmentsRef.current;
      const existingMeta = (store?.files ?? []).map((file) => ({
        type: file.mediaType,
        name: file.filename,
        size: sizeByIdRef.current.get(file.id) ?? 0,
      }));
      const { accepted, errors } = validateIncomingFiles(incoming, existingMeta, policy);
      if (accepted.length > 0 && store) {
        pendingSizesRef.current.push(...accepted.map((file) => file.size));
        store.add(accepted);
      }
      if (errors.length > 0) {
        setAttachmentError(formatAttachmentError(errors[0], policy, t));
      } else if (accepted.length > 0) {
        setAttachmentError(null);
      }
    },
    [policy, t],
  );

  const handleRemoveId = useCallback((id: string) => {
    sizeByIdRef.current.delete(id);
    setAttachmentError(null);
  }, []);

  const handleDragEnterCapture = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      if (!canSend || hasPendingInteraction || !hasDraggedFiles(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      if (policy.supportsAny) {
        setDragActive(true);
      }
    },
    [canSend, hasPendingInteraction, policy.supportsAny],
  );

  const handleDragOverCapture = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      if (!canSend || hasPendingInteraction || !hasDraggedFiles(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      event.dataTransfer.dropEffect = policy.supportsAny ? 'copy' : 'none';
      if (policy.supportsAny && !dragActive) {
        setDragActive(true);
      }
    },
    [canSend, dragActive, hasPendingInteraction, policy.supportsAny],
  );

  const handleDragLeaveCapture = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      if (!dragActive) return;
      if (event.currentTarget.contains(event.relatedTarget as Node | null)) {
        return;
      }
      setDragActive(false);
    },
    [dragActive],
  );

  const handleDropCapture = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      if (!hasDraggedFiles(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      event.nativeEvent.stopPropagation();
      setDragActive(false);
      if (!canSend || hasPendingInteraction) {
        return;
      }
      const files = Array.from(event.dataTransfer.files ?? []);
      if (files.length > 0) {
        handleIncomingFiles(files);
      }
    },
    [canSend, handleIncomingFiles, hasPendingInteraction],
  );

  const handleFileInputChange = useCallback(
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const files = Array.from(event.currentTarget.files ?? []);
      event.currentTarget.value = '';
      if (files.length > 0) {
        handleIncomingFiles(files);
      }
    },
    [handleIncomingFiles],
  );

  return (
    <ReadingColumn className="pb-4 pt-2">
      {userAction}
      {attachmentError && (
        <ErrorNote
          className="mb-2 flex items-center justify-between gap-2 py-2 text-xs"
        >
          <span data-testid="composer-attachment-error" className="min-w-0 break-words">
            {attachmentError}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-5 shrink-0"
            aria-label={t('chat:composer.dismiss_error')}
            onClick={() => setAttachmentError(null)}
          >
            <XIcon className="size-3" />
          </Button>
        </ErrorNote>
      )}
      <PopoverPrimitive.Root open={showSlashPopup}>
        <div
          ref={composerAnchorRef}
          className="relative"
          onDragEnterCapture={handleDragEnterCapture}
          onDragOverCapture={handleDragOverCapture}
          onDragLeaveCapture={handleDragLeaveCapture}
          onDropCapture={handleDropCapture}
        >
          {dragActive && (
            <div
              data-testid="composer-drop-overlay"
              className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center rounded-xl border-2 border-dashed border-primary bg-background/85 px-4 text-center text-sm font-medium text-foreground"
            >
              {dropOverlayLabel(policy, t)}
            </div>
          )}
          <PromptInput
            onSubmitCapture={(event) => {
              if (voiceBusy) { event.preventDefault(); event.stopPropagation(); }
            }}
            className="rounded-xl border border-border bg-card shadow-none transition-colors duration-150 focus-within:border-primary/60 has-[textarea:focus]:border-primary/60 [&>[data-slot=input-group]]:has-disabled:opacity-100"
            accept={undefined}
            maxFiles={policy.supportsAny ? undefined : 0}
            onSubmit={(msg: PromptInputMessage) => {
              setAttachmentError(null);
              pendingSizesRef.current = [];
              sizeByIdRef.current.clear();
              submitText(
                msg.text,
                policy.supportsAny ? turnInputAttachments(msg.files, policy) : [],
              );
            }}
          >
          <ComposerAttachmentBridge
            policy={policy}
            attachmentsRef={attachmentsRef}
            pendingSizesRef={pendingSizesRef}
            sizeByIdRef={sizeByIdRef}
            onRemoveId={handleRemoveId}
          />
          <ComposerTextarea
            policy={policy}
            onFilesIncoming={handleIncomingFiles}
            data-testid="composer-prompt"
            className="min-h-[52px] text-sm leading-relaxed placeholder:text-muted-foreground/70"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={
              canSend ? t('chat:composer.placeholder')
                : isTerminated ? t('chat:composer.placeholder_terminated')
                : isStreaming ? t('chat:composer.placeholder_streaming') : ''
            }
            disabled={hasPendingInteraction || !canSend}
          />
          <input
            ref={fileInputRef}
            data-testid="composer-file-input"
            type="file"
            multiple
            accept={policy.acceptAttribute}
            className="hidden"
            onChange={handleFileInputChange}
          />
          {voiceState === 'failed' && (
            <p role="status" className="w-full px-3 py-1 text-sm text-muted-foreground">
              {t('chat:voice.retained')}
            </p>
          )}
          <PromptInputFooter className="items-center gap-2 px-2 py-1.5">
            <div className="flex min-w-0 items-center gap-2">
              {showPermissionMode && (
                <PermissionModeStripInline
                  permissionMode={permissionMode}
                  permissionModes={permissionModes}
                  canChange={canChangePermissionMode}
                  modeSwitching={modeSwitching}
                  onSelect={selectPermissionMode}
                />
              )}
              {canSend && hasSlashCommands && (
                <PromptInputButton
                  data-testid="composer-command-menu-trigger"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={(event) => {
                    setDraft('/');
                    const form = event.currentTarget.closest('form');
                    window.requestAnimationFrame(() => form?.querySelector('textarea')?.focus());
                  }}
                >
                  <span aria-hidden="true" className="font-mono text-sm font-semibold">/</span>
                  <span>{t('chat:composer.commands')}</span>
                </PromptInputButton>
              )}
              {canSend && policy.supportsAny && (
                <PromptInputButton
                  data-testid="composer-attach-button"
                  aria-label={attachButtonLabel(policy, t)}
                  title={attachButtonLabel(policy, t)}
                  disabled={hasPendingInteraction}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => fileInputRef.current?.click()}
                >
                  {policy.mode === 'image_only' ? (
                    <ImageIcon className="size-4" />
                  ) : (
                    <PaperclipIcon className="size-4" />
                  )}
                </PromptInputButton>
              )}
              {canSend && (
                <span className="hidden text-11 text-muted-foreground sm:inline">
                  {t('chat:composer.shortcut_hint')}
                </span>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <ComposerSpeechInput
                key={sessionId}
                sessionId={sessionId}
                disabled={!canSend || hasPendingInteraction || isInterruptSettling}
                onStateChange={setVoiceState}
                onTranscriptionChange={(text) => setDraft(draft ? `${draft}${/\s$/.test(draft) ? '' : ' '}${text}` : text)}
              />
              <ComposerSubmit
                data-testid="composer-submit"
                aria-label={submitLabel}
                title={submitLabel}
                className="size-8 rounded-lg bg-primary text-primary-foreground hover:bg-astra-2 disabled:bg-secondary disabled:text-muted-foreground"
                hasText={Boolean(draft.trim())}
                supportsAttachments={policy.supportsAny}
                blocked={!canSend || hasPendingInteraction || isInterruptSettling || voiceBusy}
                status="ready"
              />
              {isBusy && (
                <StopGenerationButton
                  data-testid="run-composer-stop"
                  className="size-8 rounded-lg"
                  disabled={isInterruptSettling || !isStreaming}
                  // A response that runs can be stopped whatever else is on its way.
                  status={isStreaming ? 'streaming' : 'submitted'}
                  isStopping={isInterruptSettling}
                  onStop={() => { void wrappedStopGeneration(); }}
                  variant="secondary"
                />
              )}
            </div>
          </PromptInputFooter>
          </PromptInput>
        </div>
        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Positioner
            anchor={composerAnchorRef}
            side="top"
            align="start"
            sideOffset={8}
            collisionPadding={8}
            className="isolate z-50"
          >
            {/* The reader is typing the command in the textarea, so the menu
                takes focus at neither end: `initialFocus` on open,
                `finalFocus` on close. The positioner above publishes
                `--anchor-width`, which inherits into the popup. */}
            <PopoverPrimitive.Popup
              ref={slashPopupRef}
              data-testid="slash-command-menu"
              initialFocus={false}
              finalFocus={false}
              className="z-50 max-h-[min(34rem,60vh)] w-(--anchor-width) min-w-0 overflow-y-auto overscroll-contain rounded-lg border border-border bg-popover text-popover-foreground shadow-lg outline-hidden ring-1 ring-foreground/10 data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0"
            >
              {filteredSlashCommands.map((cmd, i) => (
                <div
                  key={cmd.name}
                  data-testid="slash-command-option"
                  data-command-name={cmd.name}
                  data-slash-active={i === slashPopupIndex ? 'true' : undefined}
                  title={cmd.description ? `${cmd.name} ${cmd.description}` : cmd.name}
                  className={`flex cursor-pointer flex-col gap-1 px-3 py-2.5 text-sm transition-colors ${i === slashPopupIndex ? 'bg-accent text-foreground' : 'text-muted-foreground hover:bg-accent/50'}`}
                  onMouseDown={(e) => { e.preventDefault(); acceptSlashCommand(cmd.name); }}
                >
                  <span data-testid="slash-command-name" className="block min-w-0 truncate font-mono text-xs font-semibold text-foreground">{cmd.name}</span>
                  {cmd.description && (
                    <span data-testid="slash-command-description" className="block min-w-0 overflow-hidden text-xs leading-5 text-muted-foreground [display:-webkit-box] [-webkit-box-orient:vertical] [-webkit-line-clamp:3]">
                      {cmd.description}
                    </span>
                  )}
                </div>
              ))}
            </PopoverPrimitive.Popup>
          </PopoverPrimitive.Positioner>
        </PopoverPrimitive.Portal>
      </PopoverPrimitive.Root>
    </ReadingColumn>
  );
}
