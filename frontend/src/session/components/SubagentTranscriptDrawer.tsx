import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Message, MessageContent } from '@/components/ai-elements/message';
import type { ContentBlock } from '@/types';
import { blocksToSDKParts } from '../childRunTranscript';
import { PartRenderer } from './MessageParts';
import { cn } from '@/lib/utils';
import { BotIcon, XIcon } from 'lucide-react';
import { ErrorNote } from '@/components/shell';
import {
  getSessionChildRunMessages,
  type ChildRunTranscriptMessage,
} from '@/api';
import {
  subagentDisplayStatus,
  type SubagentEntry,
} from '../hooks/useSubagentRegistry';
import { AgentRow, shortSubagentId } from './TasksPanel';
import { useSubagentNavigation } from './subagentNavigation';
import { keepsLastRead } from '@/hooks/useKeepCurrent';

interface SubagentTranscriptDrawerProps {
  sessionId: string;
  refreshRevision: number;
  childRunId: string | null;
  entry: SubagentEntry | undefined;
  onClose: () => void;
  readMessages?: typeof getSessionChildRunMessages;
  onStopChildRun?: (childRunId: string) => Promise<void>;
}

export function SubagentTranscriptDrawer({
  sessionId,
  refreshRevision,
  childRunId,
  entry,
  onClose,
  readMessages = getSessionChildRunMessages,
  onStopChildRun,
}: SubagentTranscriptDrawerProps) {
  const { t } = useTranslation();
  const { agents, openSubagent } = useSubagentNavigation();
  const children = agents.filter((agent) => agent.parentChildRunId === childRunId);
  const open = Boolean(childRunId);
  const [transcript, setTranscript] = useState<ChildRunTranscriptMessage[]>([]);
  const [transcriptError, setTranscriptError] = useState<string | null>(null);
  const [stopPending, setStopPending] = useState(false);
  const [stopError, setStopError] = useState<string | null>(null);
  const requestGeneration = useRef(0);
  const loadedTranscript = useRef(false);
  const inFlightRef = useRef<Promise<void> | null>(null);
  const refreshTranscript = useCallback(async (manual = false) => {
    const selectedChildRunId = String(childRunId ?? '').trim();
    if (!selectedChildRunId) return;
    if (!manual && inFlightRef.current) return inFlightRef.current;
    const generation = ++requestGeneration.current;
    let pending: Promise<void> | null = null;
    pending = (async () => {
      try {
        const page = await readMessages(sessionId, selectedChildRunId);
        if (generation !== requestGeneration.current) return;
        setTranscript(page.messages);
        loadedTranscript.current = true;
        setTranscriptError(null);
      } catch (error) {
        if (generation !== requestGeneration.current) return;
        if (!keepsLastRead(error, { background: !manual }, loadedTranscript.current)) {
          setTranscriptError(error instanceof Error ? error.message : String(error));
        }
      } finally {
        if (inFlightRef.current === pending) {
          inFlightRef.current = null;
        }
      }
    })();
    inFlightRef.current = pending;
    return pending;
  }, [childRunId, readMessages, sessionId]);

  useEffect(() => {
    requestGeneration.current += 1;
    loadedTranscript.current = false;
    setTranscript([]);
    setTranscriptError(null);
    setStopPending(false);
    setStopError(null);
  }, [childRunId, sessionId]);

  useEffect(() => {
    if (!open) return;
    void refreshTranscript();
  }, [entry?.active, open, refreshRevision, refreshTranscript]);

  useEffect(() => {
    if (!open) return;
    const reconnect = () => { void refreshTranscript(); };
    window.addEventListener('online', reconnect);
    return () => window.removeEventListener('online', reconnect);
  }, [open, refreshTranscript]);

  // SSE (`data-subagent` / `data-transcript-changed`) bumps `refreshRevision`;
  // keep a slow visible-only fallback for non-SSE contexts (e.g. admin views).
  useEffect(() => {
    if (!open || !entry?.active) return;
    let cancelled = false;
    let timer: number | undefined;
    const poll = async () => {
      if (cancelled) return;
      if (document.visibilityState === 'visible' && navigator.onLine !== false) {
        await refreshTranscript();
      }
      if (cancelled) return;
      timer = window.setTimeout(() => { void poll(); }, 15000);
    };
    const onVisibility = () => {
      if (!cancelled && document.visibilityState === 'visible' && navigator.onLine !== false) {
        void refreshTranscript();
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    timer = window.setTimeout(() => { void poll(); }, 15000);
    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', onVisibility);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [entry?.active, open, refreshTranscript]);

  const messages = useMemo(() => {
    // Results may arrive in a later message. The shared converter pairs them
    // only against this child's records, never the root or a sibling's tools.
    const typedTranscript = transcript.map((message) => ({
      ...message, content: message.content as unknown as ContentBlock[],
    }));
    const blocks = typedTranscript.flatMap((message) => message.content);
    const converted = typedTranscript.map((message, index) => ({
      id: message.message_id ?? String(index),
      role: message.role,
      parts: blocksToSDKParts(message.content, blocks)
        .filter((part) => part.type !== 'text' || part.text.trim().length > 0),
    })).filter((message) => message.parts.length > 0);
    if (converted.length > 0) return converted;
    const summary = entry?.summary?.trim();
    if (!summary) return converted;
    return [{
      id: 'lifecycle-summary',
      role: 'assistant' as const,
      parts: blocksToSDKParts([{ type: 'text', text: summary }]),
    }];
  }, [entry?.summary, transcript]);

  const handleStop = useCallback(async () => {
    const selectedChildRunId = String(childRunId ?? '').trim();
    if (!selectedChildRunId || !onStopChildRun || stopPending) return;
    setStopPending(true);
    setStopError(null);
    try {
      await onStopChildRun(selectedChildRunId);
    } catch (error) {
      setStopError(error instanceof Error ? error.message : String(error));
    } finally {
      setStopPending(false);
    }
  }, [childRunId, onStopChildRun, stopPending]);

  if (!open) return null;

  const title = entry?.description?.trim() || `Subagent ${shortSubagentId(childRunId ?? '')}`;
  const status = entry ? subagentDisplayStatus(entry) : '';

  /*
    Overlay the transcript so inspecting a child does not narrow the main
    reading column. Position against the transcript rather than the viewport
    to keep the composer usable. A portalled SheetOverlay would intercept
    clicks on the composer even when its controls remained visible.
  */
  return (
    <div
      data-testid="subagent-transcript-drawer"
      className={cn(
        'absolute inset-y-0 right-0 z-30 flex w-full flex-col border-l border-border bg-background shadow-xl sm:w-3/4 lg:w-1/2 lg:min-w-[min(20rem,100%)]',
        'animate-in slide-in-from-right',
      )}
      role="dialog"
      aria-label={t('chat:subagent.transcript_aria')}
    >
      <header className="flex min-w-0 shrink-0 items-start justify-between gap-2 border-b border-border p-3">
        <div className="flex min-w-0 flex-1 items-start gap-2">
          <BotIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              <span className="min-w-0 break-words text-sm font-semibold" title={title}>
                {title}
              </span>
              <span className="shrink-0 rounded bg-muted px-1 font-mono text-10 text-muted-foreground">
                {shortSubagentId(childRunId ?? '')}
              </span>
              {status && (
                <Badge variant={entry?.active ? 'default' : 'outline'} className="h-5 shrink-0 text-10">
                  {status}
                </Badge>
              )}
            </div>
            {entry?.taskType && (
              <p className="mt-0.5 text-xs text-muted-foreground" data-testid="subagent-task-type">
                {entry.taskType}
              </p>
            )}
            {entry?.summary && (
              <p className="mt-0.5 line-clamp-2 break-words text-xs text-muted-foreground" title={entry.summary}>
                {entry.summary}
              </p>
            )}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {entry?.operations.includes('stop') && childRunId && onStopChildRun && (
            <Button
              variant="outline"
              size="sm"
              className="h-9 text-xs sm:h-7"
              disabled={stopPending}
              onClick={() => { void handleStop(); }}
              aria-label={t('chat:subagent.stop_aria')}
              data-testid="subagent-stop-button"
            >
              {stopPending ? t('chat:subagent.stopping') : t('chat:subagent.stop')}
            </Button>
          )}
          {/* Both handles, for two different readers: `aria-label` names the
              control for anyone using the console, and the testid names it for
              a test. Locating this button by its label made three specs fail
              together the day the label's wording changed. */}
          <Button
            variant="ghost"
            size="icon"
            className="size-9 sm:size-8"
            onClick={onClose}
            aria-label={t('chat:subagent.close_aria')}
            data-testid="subagent-close-button"
          >
            <XIcon className="size-4" />
          </Button>
        </div>
      </header>

      {/* Use a plain overflow-y-auto wrapper instead of Radix ScrollArea —
          ScrollArea's viewport allows horizontal overflow, which lets long
          single-line JSON in ToolInput push the inner CodeBlock past the
          drawer's right edge. A `min-w-0 overflow-x-hidden` container
          properly constrains width down the flex chain. */}
      <div className="min-h-0 min-w-0 flex-1 overflow-y-auto overflow-x-hidden">
        {/* A gap column, not `space-y-3`: Tailwind v4 emits `space-y` under
            `:where()`, so any child with its own margin utility outranks it —
            and `ThinkingPartCard` carries `mb-0` to cancel the kit's `mb-4`.
            The main pane's `MessageContent` spaces its parts with `gap` for
            the same reason (docs/frontend-design.md §0). */}
        <div
          data-testid="subagent-transcript-column"
          className="flex min-w-0 max-w-full flex-col gap-3 overflow-x-hidden p-3"
        >
          {stopError && (
            <ErrorNote>{t('chat:subagent.stop_failed')}: {stopError}</ErrorNote>
          )}
          {children.length > 0 && (
            <nav aria-label={t('chat:subagent.children')} data-testid="subagent-child-navigation"
              className="flex min-w-0 flex-col gap-2">
              <p className="text-xs text-muted-foreground">{t('chat:subagent.children')}</p>
              {children.map((child) => (
                <AgentRow key={child.childRunId} entry={child} selected={false} onSelect={openSubagent} />
              ))}
            </nav>
          )}
          {transcriptError ? (
            <ErrorNote>
              <div>{t('chat:subagent.transcript_failed')}: {transcriptError}</div>
              <Button
                variant="outline"
                size="sm"
                className="mt-2"
                onClick={() => { void refreshTranscript(true); }}
              >
                {t('chat:subagent.retry')}
              </Button>
            </ErrorNote>
          ) : messages.length === 0 && children.length === 0 ? (
            <p className="text-center text-xs text-muted-foreground">
              {entry?.active
                ? t('chat:subagent.waiting_output')
                : t('chat:subagent.no_transcript')}
            </p>
          ) : (
            messages.map((message) => (
              <Message key={`${childRunId}:${message.id}`} from={message.role}
                data-role={message.role} className="min-w-0 max-w-full">
                <MessageContent className="w-full min-w-0 max-w-full gap-3 overflow-hidden">
                  {message.parts.map((part, index) => (
                    <div key={part.type === 'dynamic-tool' ? part.toolCallId : `${part.type}:${index}`}
                      className="min-w-0 max-w-full overflow-x-auto break-words">
                      <PartRenderer part={part} isActiveTurn={entry?.active === true}
                        isUser={message.role === 'user'} />
                    </div>
                  ))}
                </MessageContent>
              </Message>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
