import type React from 'react';
import { useCallback, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Popover as PopoverPrimitive, PopoverContent as PopoverContentPrimitive } from '@ui-sdk/react/popover';
import {
  PromptInput,
  PromptInputTextarea,
  PromptInputFooter,
  PromptInputButton,
  PromptInputSubmit,
} from '@/components/ai-elements/prompt-input';
import {
  AttachmentChip,
  AttachmentStrip,
} from './ConversationPrimitives';
import { ErrorNote, ReadingColumn } from '@/components/shell';
import { Button } from '@/components/ui/button';
import { PaperclipIcon, XIcon } from 'lucide-react';
import {
  attachmentKind,
  formatAttachmentBytes,
  inferFileMediaType,
  readPastedFiles,
  validateIncomingFiles,
  type ComposerAttachmentError,
} from '../composerAttachments';
import { useObjectUrl } from '@/hooks/useObjectUrl';
import type { PermissionMode, SessionModelOption } from '../../types';
import type { DisplaySlashCommand } from '../slashCommands';
import { PermissionModeStripInline } from './PermissionModeStrip';
import { ModelPickerPill } from './ModelPickerPill';
import { StopGenerationButton } from './StopGenerationButton';
import { ComposerSpeechInput } from './ComposerSpeechInput';
import type { SpeechInputState } from '@/components/voice/SpeechInput';

/** A file the composer holds for the next message. */
interface ComposerFile {
  id: number;
  file: File;
  /** What the file is, read from its name when the browser gave no type. */
  mediaType: string;
}

function formatAttachmentError(err: ComposerAttachmentError, t: TFunction): string {
  switch (err.code) {
    case 'too_large':
      return t('chat:composer.attachment_error_too_large', {
        name: err.filename,
        limit: formatAttachmentBytes(err.limitBytes),
      });
    case 'too_many':
      return t('chat:composer.attachment_error_count_limit', {
        limit: err.limitCount,
      });
  }
}

function hasDraggedFiles(dataTransfer: DataTransfer | null): boolean {
  if (!dataTransfer) return false;
  if (dataTransfer.files && dataTransfer.files.length > 0) return true;
  return Array.from(dataTransfer.types ?? []).includes('Files');
}

function ComposerAttachmentChip({
  attachment,
  onRemove,
}: {
  attachment: ComposerFile;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  const { file, mediaType } = attachment;
  const isImage = attachmentKind(mediaType) === 'image';
  const preview = useObjectUrl(isImage ? file : null);
  return (
    <AttachmentChip
      filename={file.name}
      mediaType={mediaType}
      isImage={isImage}
      imageSrc={preview}
      isDocument={mediaType === 'application/pdf' || mediaType.startsWith('text/')}
      sizeLabel={isImage ? null : formatAttachmentBytes(file.size)}
      removeLabel={t('chat:composer.remove_attachment')}
      onRemove={onRemove}
    />
  );
}

function ComposerTextarea({
  onFilesIncoming,
  onRemoveLast,
  onKeyDown,
  ...props
}: React.ComponentProps<typeof PromptInputTextarea> & {
  onFilesIncoming: (files: File[]) => void;
  /** Backspace in an empty draft takes back the last attachment. */
  onRemoveLast: () => boolean;
}) {
  return (
    <PromptInputTextarea
      {...props}
      onKeyDown={(event) => {
        if (event.key === 'Backspace' && event.currentTarget.value === '' && onRemoveLast()) {
          event.preventDefault();
          return;
        }
        onKeyDown?.(event);
      }}
      onPaste={(event) => {
        const files = readPastedFiles(event.clipboardData);
        if (files.length === 0) return;
        // Copying a slide puts its words on the clipboard beside its picture.
        // Taking the picture must not cancel the paste that carries the
        // words: the textarea is controlled, so the default insertion is what
        // puts them in the draft. Pre-empt it only when it has nothing to
        // insert.
        if (!event.clipboardData.getData('text/plain')) {
          event.preventDefault();
        }
        onFilesIncoming(files);
      }}
    />
  );
}

function ComposerSubmit({
  hasText,
  hasAttachments,
  blocked,
  ...props
}: React.ComponentProps<typeof PromptInputSubmit> & {
  hasText: boolean;
  hasAttachments: boolean;
  blocked: boolean;
}) {
  // An attachment on its own is a message; requiring text would make it
  // unsendable without a caption.
  return <PromptInputSubmit {...props} disabled={!(hasText || hasAttachments) || blocked} />;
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
  modelPicker,
}: {
  userAction?: React.ReactNode;
  sessionId: string;
  hasSlashCommands: boolean;
  showSlashPopup: boolean;
  slashPopupRef: React.MutableRefObject<HTMLDivElement | null>;
  filteredSlashCommands: DisplaySlashCommand[];
  slashPopupIndex: number;
  acceptSlashCommand: (cmd: string) => void;
  submitText: (rawText: string, files?: File[]) => void;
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
  modelPicker?: {
    currentModel: string | null;
    defaultModel: string | null;
    models: SessionModelOption[];
    allowCustom: boolean;
    modelsError: string | null;
    modelsLoading: boolean;
    canSwitch: boolean;
    isBusy: boolean;
    switching: boolean;
    onSelect: (modelName: string) => Promise<void>;
    onOpen?: () => void;
  };
}) {
  const { t } = useTranslation();
  const [voiceState, setVoiceState] = useState<SpeechInputState>('idle');
  const voiceBusy = voiceState !== 'idle';
  const isBusy = isStreaming || isSubmitted;
  const [composerAnchor, setComposerAnchor] = useState<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const nextAttachmentIdRef = useRef(0);
  const [attachments, setAttachmentsState] = useState<ComposerFile[]>([]);
  // Adds can arrive faster than a render (a drop, then a paste): each is
  // counted against what the composer already took, not what it last showed.
  const attachmentsRef = useRef(attachments);
  const setAttachments = useCallback((next: ComposerFile[]) => {
    attachmentsRef.current = next;
    setAttachmentsState(next);
  }, []);
  const [dragActive, setDragActive] = useState(false);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);

  const handleIncomingFiles = useCallback(
    (incoming: File[]) => {
      if (incoming.length === 0) return;
      const { accepted, errors } = validateIncomingFiles(incoming, attachmentsRef.current.length);
      if (accepted.length > 0) {
        setAttachments([
          ...attachmentsRef.current,
          ...accepted.map((file) => ({
            id: nextAttachmentIdRef.current++,
            file,
            mediaType: inferFileMediaType(file),
          })),
        ]);
      }
      if (errors.length > 0) {
        setAttachmentError(formatAttachmentError(errors[0], t));
      } else {
        setAttachmentError(null);
      }
    },
    [setAttachments, t],
  );

  const removeAttachment = useCallback((id: number) => {
    setAttachments(attachmentsRef.current.filter((attachment) => attachment.id !== id));
    setAttachmentError(null);
  }, [setAttachments]);

  const removeLastAttachment = useCallback((): boolean => {
    const last = attachmentsRef.current.at(-1);
    if (!last) return false;
    removeAttachment(last.id);
    return true;
  }, [removeAttachment]);

  const handleDragEnterCapture = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      if (!canSend || hasPendingInteraction || !hasDraggedFiles(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      setDragActive(true);
    },
    [canSend, hasPendingInteraction],
  );

  const handleDragOverCapture = useCallback(
    (event: React.DragEvent<HTMLDivElement>) => {
      if (!canSend || hasPendingInteraction || !hasDraggedFiles(event.dataTransfer)) {
        return;
      }
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
      if (!dragActive) {
        setDragActive(true);
      }
    },
    [canSend, dragActive, hasPendingInteraction],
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
    <ReadingColumn className="pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-2 sm:pb-4">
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
      <PopoverPrimitive open={showSlashPopup}>
        <div
          ref={setComposerAnchor}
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
              {t('chat:composer.drop_to_attach')}
            </div>
          )}
          <PromptInput
            onSubmitCapture={(event) => {
              if (voiceBusy) { event.preventDefault(); event.stopPropagation(); }
            }}
            className="rounded-xl border border-border bg-card shadow-none transition-colors duration-150 focus-within:border-primary/60 has-[textarea:focus]:border-primary/60 [&>[data-slot=input-group]]:has-disabled:opacity-100"
            onSubmit={(msg) => {
              // The files go as they are: the send uploads them, so nothing
              // here reads them into memory.
              const files = attachmentsRef.current.map((attachment) => attachment.file);
              setAttachmentError(null);
              setAttachments([]);
              submitText(msg.text, files);
            }}
          >
          {attachments.length > 0 && (
            <AttachmentStrip data-testid="composer-attachments-strip">
              {attachments.map((attachment) => (
                <ComposerAttachmentChip
                  key={attachment.id}
                  attachment={attachment}
                  onRemove={() => removeAttachment(attachment.id)}
                />
              ))}
            </AttachmentStrip>
          )}
          <ComposerTextarea
            onFilesIncoming={handleIncomingFiles}
            onRemoveLast={removeLastAttachment}
            data-testid="composer-prompt"
            className="min-h-[52px] text-base leading-relaxed placeholder:text-muted-foreground/70 sm:text-sm"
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
            className="hidden"
            onChange={handleFileInputChange}
          />
          {voiceState === 'failed' && (
            <p role="status" className="w-full px-3 py-1 text-sm text-muted-foreground">
              {t('chat:voice.retained')}
            </p>
          )}
          <PromptInputFooter className="flex-wrap items-end justify-between gap-1.5 px-2 py-1.5 sm:flex-nowrap sm:items-center sm:gap-2">
            <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5 sm:gap-2">
              {showPermissionMode && (
                <PermissionModeStripInline
                  permissionMode={permissionMode}
                  permissionModes={permissionModes}
                  canChange={canChangePermissionMode}
                  modeSwitching={modeSwitching}
                  onSelect={selectPermissionMode}
                />
              )}
              {modelPicker && (
                <ModelPickerPill
                  currentModel={modelPicker.currentModel}
                  defaultModel={modelPicker.defaultModel}
                  models={modelPicker.models}
                  allowCustom={modelPicker.allowCustom}
                  modelsError={modelPicker.modelsError}
                  modelsLoading={modelPicker.modelsLoading}
                  canSwitch={modelPicker.canSwitch}
                  isBusy={modelPicker.isBusy}
                  switching={modelPicker.switching}
                  onSelect={modelPicker.onSelect}
                  onOpen={modelPicker.onOpen}
                />
              )}
              {canSend && hasSlashCommands && (
                <PromptInputButton
                  data-testid="composer-command-menu-trigger"
                  aria-label={t('chat:composer.commands')}
                  title={t('chat:composer.commands')}
                  className="h-8 min-w-8 sm:h-7 sm:min-w-7"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={(event) => {
                    setDraft('/');
                    const form = event.currentTarget.closest('form');
                    window.requestAnimationFrame(() => form?.querySelector('textarea')?.focus());
                  }}
                >
                  <span aria-hidden="true" className="font-mono text-sm font-semibold">/</span>
                  <span className="hidden sm:inline">{t('chat:composer.commands')}</span>
                </PromptInputButton>
              )}
              {canSend && (
                <PromptInputButton
                  data-testid="composer-attach-button"
                  aria-label={t('chat:composer.attach_file')}
                  title={t('chat:composer.attach_file')}
                  className="size-8 sm:size-7"
                  disabled={hasPendingInteraction}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <PaperclipIcon className="size-4" />
                </PromptInputButton>
              )}
              {canSend && (
                <span className="hidden text-11 text-muted-foreground sm:inline">
                  {t('chat:composer.shortcut_hint')}
                </span>
              )}
            </div>
            <div className="ml-auto flex shrink-0 items-center gap-1.5 sm:gap-1">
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
                className="size-9 rounded-lg bg-primary text-primary-foreground hover:bg-astra-2 disabled:bg-secondary disabled:text-muted-foreground sm:size-8"
                hasText={Boolean(draft.trim())}
                hasAttachments={attachments.length > 0}
                blocked={!canSend || hasPendingInteraction || isInterruptSettling || voiceBusy}
                status="ready"
              />
              {isBusy && (
                <StopGenerationButton
                  data-testid="run-composer-stop"
                  className="size-9 rounded-lg sm:size-8"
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
        <PopoverContentPrimitive
          ref={slashPopupRef}
          data-testid="slash-command-menu"
          anchor={composerAnchor ?? undefined}
          side="top"
          align="start"
          sideOffset={8}
          collisionPadding={8}
          initialFocus="none"
          finalFocus="none"
          className="z-50 max-h-[min(34rem,50dvh)] w-(--anchor-width) max-w-[calc(100vw-1.5rem)] min-w-0 overflow-y-auto overscroll-contain rounded-lg border border-border bg-popover text-popover-foreground shadow-lg outline-hidden ring-1 ring-foreground/10 data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0 sm:max-h-[min(34rem,60vh)]"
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
        </PopoverContentPrimitive>
      </PopoverPrimitive>
    </ReadingColumn>
  );
}
