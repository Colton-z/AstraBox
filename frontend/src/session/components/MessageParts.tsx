import React, { useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { UIMessage as SDKUIMessage, DynamicToolUIPart } from 'ai';
import { ChevronDownIcon, FileIcon, FileTextIcon, ListTreeIcon } from 'lucide-react';
/*
  Product conversation primitives own width, clipping, and markdown table
  scrolling. Keeping everything here on `MarkdownContent` (`MarkdownProse`)
  preserves a single renderer that applies `localizeDisplayText` to vendor text.
*/
import { Image } from '@/components/ai-elements/image';
import {
  ConversationBubble,
  ConversationBubbleBody,
  MarkdownProse,
} from './ConversationPrimitives';
import { ResponsePending } from './ResponsePending';
import { Reasoning, ReasoningTrigger } from '@/components/ai-elements/reasoning';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { cn } from '@/lib/utils';
import { useTranscriptAccess } from '../TranscriptAccess';
import type { HistoricalQuestionnaireInteraction, ProcessDetails, ProcessSummaryState } from '../../types';
import { QuestionnaireHistoryCard } from '@/components/composer/QuestionnaireHistoryCard';
import { localizeDisplayText, toolPreview } from '../../utils/format';
import { filterSupersededSingletonInteractionParts } from '../toolState';
import { formatAttachmentBytes } from '../composerAttachments';
import {
  inputMetadata,
  isLocalAttachment,
  isOpenResponse,
  messageAttachments,
  responseMetadata,
  type LocalAttachment,
  type MessageAttachment,
} from '../sessionMessages';
import { useObjectUrl } from '@/hooks/useObjectUrl';
import { LazyProcessBlock, ProcessSummaryCache, useProcessOpen } from './LazyProcessBlock';
import { cardArtifacts } from '@/artifacts/marker';
import { ConnectionRequestCard } from '@/connections/ConnectionRequestCard';
import { ArtifactToolCard } from '@/artifacts/ArtifactToolCard';
import { ToolPartCard } from './ToolParts';
import { ApiRetryNote, RawEventCard, ResponseFailureCard, ResultPartCard } from './ResultCards';
import type { ApiRetryData } from './ResultCards';
import { UserMessageStatus } from './UserMessageStatus';

type MessagePart = SDKUIMessage['parts'][number];

/** Consecutive parts a single disclosure stands for, in source order. */
interface PartGroup {
  key: number;
  process: boolean;
  parts: MessagePart[];
  /** Adjacent text shares one Markdown document; source parts remain intact. */
  text?: string;
}

// What a reader acts on or reads as the turn's outcome. These never join a
// process group, and when a whole turn folds they stay outside its header.
const STANDALONE_DATA_PARTS = new Set([
  'data-raw-event',
  'data-result',
  'data-api-retry',
  'data-process-block',
  'data-interaction',
  'data-input-consumed',
  // A platform tool's card is what that call showed the reader.
  'data-tool-card',
]);
// The outcome and the decisions inside a turn. A group holding one of these is
// never folded behind the turn's own header, whichever side of the last tool
// call it sits on. A folded header is not one of them: it is already a fold.
const ALERT_DATA_PARTS = new Set([
  'data-raw-event',
  'data-result',
  'data-api-retry',
  'data-interaction',
  'data-input-consumed',
]);
const FAILED_TOOL_STATES = new Set(['output-error', 'output-denied']);
const UNFINISHED_TOOL_STATES = new Set([
  'input-streaming',
  'input-available',
  'approval-requested',
  'approval-responded',
]);
// The verb for the tools a reader watches most. Anything else falls back to
// `running_tool`, which names the tool rather than guessing at what it does.
const PROCESS_ACTION_KEYS: Record<string, string> = {
  Read: 'chat:process.action.read',
  Write: 'chat:process.action.write',
  Edit: 'chat:process.action.edit',
  Bash: 'chat:process.action.bash',
  Glob: 'chat:process.action.glob',
  Grep: 'chat:process.action.grep',
};
const TURN_COLLAPSE_SETTLE_MS = 1000;
const PROCESS_SUMMARY_POLL_MS = 1000;

function toolApprovalApproved(part: DynamicToolUIPart): boolean | null {
  const approval = (part as { approval?: { approved?: boolean } }).approval;
  return typeof approval?.approved === 'boolean' ? approval.approved : null;
}

/**
 * Is this part work the reader can look through afterwards, rather than read?
 *
 * Thinking and a tool call that ran to an answer are process. A tool waiting on
 * this reader, or one that ended denied or in error, is not: those are the
 * places a turn needs a decision or an explanation, and folding them away puts
 * the one thing the reader has to see behind a disclosure.
 */
function isProcessPart(
  part: MessagePart,
  pendingToolCallId?: string,
  settled = false,
): boolean {
  if (part.type === 'reasoning') return true;
  if (part.type !== 'dynamic-tool') return false;
  const dp = part as DynamicToolUIPart;
  // Once the turn has ended, a call that never returned is not work that ran:
  // it is the call the stop landed on, and the durable projection leaves it
  // outside the fold for the same reason it leaves an errored one there.
  if (settled && UNFINISHED_TOOL_STATES.has(dp.state)) return false;
  return dp.toolCallId !== pendingToolCallId
    && dp.state !== 'approval-requested'
    && !FAILED_TOOL_STATES.has(dp.state)
    && !(dp.state === 'approval-responded' && toolApprovalApproved(dp) === false);
}

/**
 * Split one assistant message's visible parts into disclosure groups.
 *
 * A step boundary and the data parts the console carries alongside a turn join
 * whichever group is open: neither is something a reader looks at on its own,
 * and letting one start a group would cut a run of work in half.
 */
export function groupAssistantProcess(
  parts: MessagePart[],
  pendingToolCallId?: string,
  settled = false,
): PartGroup[] {
  const groups: PartGroup[] = [];
  const formToolIds = new Set(parts.flatMap((part) => {
    if (part.type !== 'data-interaction') return [];
    const interaction = part.data as HistoricalQuestionnaireInteraction | undefined;
    return interaction?.presentation === 'form' && interaction.status && interaction.tool_call_id ? [interaction.tool_call_id] : [];
  }));
  parts.forEach((part, index) => {
    // The structured form is this tool call's presentation, not a second card.
    if (part.type === 'dynamic-tool' && formToolIds.has(part.toolCallId)) return;
    if (
      part.type === 'step-start'
      || (part.type.startsWith('data-') && !STANDALONE_DATA_PARTS.has(part.type))
    ) {
      groups[groups.length - 1]?.parts.push(part);
      return;
    }
    const previous = groups[groups.length - 1];
    if (part.type === 'text' && previous?.text !== undefined && previous.parts.at(-1)?.type === 'text') {
      previous.parts.push(part);
      previous.text += part.text;
      return;
    }
    // Blank text does not start a visible group, but prefixes inside a text
    // run above retain their whitespace and Markdown syntax.
    if (part.type === 'text' && !part.text.trim()) return;
    const process = isProcessPart(part, pendingToolCallId, settled);
    if (process && previous?.process) previous.parts.push(part);
    else groups.push({ key: index, process, parts: [part], ...(!process && part.type === 'text' ? { text: part.text } : {}) });
  });
  return groups;
}

interface PartGroupRenderContext {
  groupOwnerId: string;
  pendingToolCallId?: string;
  isActiveTurn: boolean;
  isStreaming?: boolean;
  lastVisiblePart?: MessagePart;
  sessionId?: string;
  /**
   * Which groups the reader has opened, by group key. Held by the owner of
   * the parts rather than by each group: the turn's fold re-parents every
   * group when it lands, which remounts them, and a group that kept its own
   * state would come back closed under a reader who had just opened it.
   */
  openGroups: Record<number, boolean>;
  setGroupOpen: (key: number, open: boolean) => void;
  /** User text carries no `assistant-text` hook; the renderer keys it off this. */
  isUser?: boolean;
}

function PartGroupRenderer({
  group,
  running,
  context,
}: {
  group: PartGroup;
  running: boolean;
  context: PartGroupRenderContext;
}) {
  if (group.text !== undefined) {
    return <MarkdownContent text={group.text} testid={context.isUser ? undefined : 'assistant-text'} />;
  }
  const rendered = group.parts.map((part, index) => (
    <PartRenderer
      key={`${context.groupOwnerId}-${group.key}-part-${index}`}
      part={part}
      pendingToolCallId={context.pendingToolCallId}
      isActiveTurn={context.isActiveTurn}
      isStreaming={context.isStreaming && part === context.lastVisiblePart}
      isUser={context.isUser}
      sessionId={context.sessionId}
    />
  ));
  if (!group.process) return <>{rendered}</>;
  return (
    <AssistantProcess
      parts={group.parts}
      running={running}
      open={context.openGroups[group.key] ?? false}
      onOpenChange={(open) => context.setGroupOpen(group.key, open)}
    >
      {rendered}
    </AssistantProcess>
  );
}

/** Reader-owned open state for a message's process groups, keyed by group. */
function useOpenGroups(): [Record<number, boolean>, (key: number, open: boolean) => void] {
  const [openGroups, setOpenGroups] = useState<Record<number, boolean>>({});
  const setGroupOpen = useCallback((key: number, open: boolean) => {
    setOpenGroups((current) => (current[key] === open ? current : { ...current, [key]: open }));
  }, []);
  return [openGroups, setGroupOpen];
}

/**
 * One assistant message's parts, grouped and rendered.
 *
 * The bubble below renders through this, and so does a folded header once its
 * blocks are fetched — the work a reader opens has to look like the work they
 * did not fold, or the same tool call reads as two different things depending
 * on which side of a disclosure it is on. It renders parts only: the message
 * chrome belongs to whoever owns the row.
 */
export function AssistantMessageParts({
  parts,
  partOwnerId,
  foldProcess,
  pendingToolCallId,
  isActiveTurn = false,
  isStreaming,
  sessionId,
}: {
  parts: MessagePart[];
  partOwnerId: string;
  foldProcess: boolean;
  pendingToolCallId?: string;
  isActiveTurn?: boolean;
  isStreaming?: boolean;
  sessionId?: string;
}) {
  const groups = useMemo(
    () => groupAssistantProcess(parts, pendingToolCallId),
    [parts, pendingToolCallId],
  );
  const [openGroups, setGroupOpen] = useOpenGroups();
  return (
    <>
      {groups.map((group, index) => (
        <PartGroupRenderer
          key={`${partOwnerId}-group-${group.key}`}
          group={foldProcess ? group : { ...group, process: false }}
          running={Boolean(isStreaming && index === groups.length - 1 && !pendingToolCallId)}
          context={{
            groupOwnerId: partOwnerId,
            pendingToolCallId,
            isActiveTurn,
            isStreaming,
            lastVisiblePart: parts[parts.length - 1],
            sessionId,
            openGroups,
            setGroupOpen,
          }}
        />
      ))}
    </>
  );
}

export function MessageBubble({
  message,
  pendingToolCallId,
  isStreaming,
  sessionId,
  includedInResponse,
  responseSegment,
  replacesPending,
  failureSuperseded,
}: {
  message: SDKUIMessage;
  pendingToolCallId?: string;
  isStreaming?: boolean;
  sessionId?: string;
  includedInResponse?: string;
  responseSegment?: 'preceding' | 'last';
  /** The reply took the place of the pending line, so it does not enter again. */
  replacesPending?: boolean;
  failureSuperseded?: boolean;
}) {
  const { t } = useTranslation();
  // A response that has not ended is still the runtime's: running, or paused
  // at an interaction.
  const isActiveTurn = responseSegment !== 'preceding' && isOpenResponse(message);
  const visibleParts = filterSupersededSingletonInteractionParts(message.parts, pendingToolCallId);
  const partOwnerId = message.id;

  const isUser = message.role === 'user';
  const attachments = useMemo(() => messageAttachments(message), [message]);
  const settled = !isUser && !isStreaming && !isActiveTurn;
  const groups = useMemo(
    () => (isUser
      ? [{ key: 0, process: false, parts: visibleParts }]
      : groupAssistantProcess(visibleParts, pendingToolCallId, settled)),
    [isUser, visibleParts, pendingToolCallId, settled],
  );

  // How the response ended is the runtime's recorded outcome: it stops short
  // when it failed or was cancelled (how a stop completes).
  const response = isUser ? null : responseMetadata(message);
  const outcome = response?.outcome;
  const interruptedEnd = outcome === 'failed' || outcome === 'cancelled';
  // A reloaded record arrives already folded: the server put a
  // `data-process-block` where the work was, and that part renders its own
  // header. Folding the record again would put one header inside another.
  const serverFolded = visibleParts.some((part) => part.type === 'data-process-block');
  const normalEnd = !interruptedEnd && !isStreaming && !isActiveTurn;

  const lastToolGroup = groups.findLastIndex(
    (group) => group.parts.some((part) => part.type === 'dynamic-tool'),
  );
  const hasConclusion = groups.slice(lastToolGroup + 1).some(
    (group) => group.parts.some((part) => part.type === 'text' && part.text.trim()),
  );
  // A tool that failed is folded away only when the answer below it accounts
  // for it: the model went on and said something afterwards. On an interrupted
  // turn nothing came after, so the failure is the last thing that happened and
  // stays where the reader can see it. A call that never returned — the one a
  // stop landed on, or one still waiting on an answer — stays outside on every
  // kind of end: the fold only ever applies to a settled turn, and the durable
  // projection leaves a call without a result outside for the same reason.
  const isAlertPart = (part: MessagePart) => ALERT_DATA_PARTS.has(part.type)
    || (
      part.type === 'dynamic-tool'
      && (
        UNFINISHED_TOOL_STATES.has((part as DynamicToolUIPart).state)
        || (
          !(normalEnd && hasConclusion)
          && (
            FAILED_TOOL_STATES.has((part as DynamicToolUIPart).state)
            || ((part as DynamicToolUIPart).state === 'approval-responded'
              && toolApprovalApproved(part as DynamicToolUIPart) === false)
          )
        )
      )
    );
  const hasPendingPart = visibleParts.some((part) => part.type === 'dynamic-tool'
    && ((part as DynamicToolUIPart).toolCallId === pendingToolCallId
      || (part as DynamicToolUIPart).state === 'approval-requested'));
  const processGroups = groups.filter(
    (group, index) => index <= lastToolGroup && !group.parts.some(isAlertPart),
  );
  const outsideGroups = groups.filter(
    (group, index) => index > lastToolGroup || group.parts.some(isAlertPart),
  );
  const canCollapseTurn = message.role === 'assistant'
    && !responseSegment
    && !serverFolded
    && !visibleParts.some((part) => part.type === 'data-input-consumed')
    && !isStreaming
    && !hasPendingPart
    && lastToolGroup >= 0
    && processGroups.length > 0
    && ((normalEnd && hasConclusion) || interruptedEnd);
  const stoppedByUser = outcome === 'cancelled';
  const hasTools = visibleParts.some((part) => part.type === 'dynamic-tool');

  // A turn settles one part at a time, so the shape that decides the fold is
  // final only a moment after the last part lands. Waiting stops the answer
  // from being rearranged under a reader who is already reading it.
  const [collapseReady, setCollapseReady] = useState(canCollapseTurn);
  useEffect(() => {
    if (!canCollapseTurn) {
      setCollapseReady(false);
      return;
    }
    const timer = window.setTimeout(() => setCollapseReady(true), TURN_COLLAPSE_SETTLE_MS);
    return () => window.clearTimeout(timer);
  }, [canCollapseTurn]);

  // The label, remembered per response beyond this row's own life: the list
  // virtualizes, so a settled turn scrolled out of view and back is a fresh
  // component, and asking again would repaint a header that already has its
  // label as "summarising" until the same answer came back.
  const summaryCache = useContext(ProcessSummaryCache);
  const { generateSummary } = useTranscriptAccess();
  const [summary, setSummary] = useState<ProcessSummaryState | null>(
    () => summaryCache?.get(message.id) ?? null,
  );
  useEffect(() => {
    if (!canCollapseTurn || !sessionId || !hasTools || !generateSummary) return;
    const known = summaryCache?.get(message.id);
    if (known && known.status !== 'generating') {
      setSummary(known);
      return;
    }
    let cancelled = false;
    let timer: number | undefined;
    let attempt = 0;
    const schedule = () => {
      if (cancelled) return;
      const delay = Math.min(PROCESS_SUMMARY_POLL_MS * 2 ** Math.min(attempt, 3), 8000);
      timer = window.setTimeout(() => { void ask(); }, delay);
    };
    const ask = async () => {
      if (cancelled) return;
      if (document.visibilityState !== 'visible' || navigator.onLine === false) {
        schedule();
        return;
      }
      attempt += 1;
      try {
        const state = await generateSummary(sessionId, message.id);
        if (cancelled) return;
        setSummary(state);
        summaryCache?.set(message.id, state);
        if (state.status === 'generating') {
          schedule();
        }
      } catch {
        // A label the deployment could not write is not a failure of the turn,
        // and the work behind the header is intact either way. The header keeps
        // its generic title rather than carrying an error into the transcript.
        if (!cancelled) setSummary({ status: 'failed' });
      }
    };
    const onWake = () => {
      if (!cancelled && document.visibilityState === 'visible' && navigator.onLine !== false) {
        if (timer !== undefined) window.clearTimeout(timer);
        void ask();
      }
    };
    document.addEventListener('visibilitychange', onWake);
    window.addEventListener('online', onWake);
    setSummary({ status: 'generating' });
    void ask();
    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', onWake);
      window.removeEventListener('online', onWake);
      window.clearTimeout(timer);
    };
  }, [canCollapseTurn, sessionId, hasTools, message.id, summaryCache, generateSummary]);

  const [openGroups, setGroupOpen] = useOpenGroups();
  const renderGroup = (group: PartGroup, index: number) => (
    <PartGroupRenderer
      key={`${partOwnerId}-group-${group.key}`}
      group={group}
      running={Boolean(isStreaming && index === groups.length - 1 && !pendingToolCallId)}
      context={{
        groupOwnerId: partOwnerId,
        pendingToolCallId,
        isActiveTurn,
        isStreaming,
        lastVisiblePart: visibleParts[visibleParts.length - 1],
        sessionId,
        openGroups,
        setGroupOpen,
        isUser,
      }}
    />
  );

  return (
    <ConversationBubble
      from={message.role}
      data-testid={isUser ? 'user-message' : 'assistant-message'}
      data-streaming={!isUser && isStreaming ? 'true' : undefined}
      className={cn(!replacesPending && 'astra-enter')}
    >
      <ConversationBubbleBody from={message.role}>
        {canCollapseTurn && collapseReady ? (
          <>
            <AssistantTurnProcess responseId={message.id} summary={summary}>
              {processGroups.map(renderGroup)}
            </AssistantTurnProcess>
            {outsideGroups.map(renderGroup)}
          </>
        ) : groups.map(renderGroup)}
        {attachments.length > 0 && (
          <UserMessageAttachments attachments={attachments} sessionId={sessionId} />
        )}
        {/*
          A cancelled response says so beneath its work, whichever side folded
          it: this page, or the server for a reloaded record. It says so even
          with nothing to fold: a response stopped before its first token, or
          one that only wrote text, has no header to carry the line, and
          without it the reader cannot tell the stop took.
        */}
        {stoppedByUser && responseSegment !== 'preceding'
          && (canCollapseTurn ? collapseReady : (serverFolded || settled))
          && (
          <div role="status" className="text-sm text-muted-foreground">
            {t('chat:process.stopped')}
          </div>
        )}
        {/* A failed response carries the runtime's report of why. */}
        {outcome === 'failed' && settled && responseSegment !== 'preceding' && <ResponseFailureCard error={response?.error?.message} />}
        {/*
          Imported history the source never recorded an ending for. It is
          neither a success nor a failure, so it gets neither a result nor a
          failure card: only this line, so a short reply is not read as whole.
        */}
        {response?.history_import?.completion === 'unknown' && responseSegment !== 'preceding' && (
          <div data-testid="history-no-recorded-ending" className="text-sm text-muted-foreground">
            {t('chat:message.imported_without_ending')}
          </div>
        )}
        {/*
          What the response is doing now, said once and in one place from its
          first frame to its last. A response waiting on the reader says so on
          the card that asks, not here.
        */}
        {isStreaming && !pendingToolCallId && (
          <ResponsePending testId="assistant-process-activity" label={liveActivity(visibleParts, t)} />
        )}
      </ConversationBubbleBody>
      {/* A schedule delivered this input, not the person typing it. */}
      {isUser && inputMetadata(message).source === 'schedule' && (
        <p data-testid="scheduled-input" className="text-xs text-muted-foreground">
          {t('chat:message.scheduled')}
        </p>
      )}
      {isUser && (
        <UserMessageStatus
          message={message}
          includedInResponse={includedInResponse}
          failureSuperseded={failureSuperseded}
        />
      )}
    </ConversationBubble>
  );
}

/** The title a folded process carries, whatever stage its label is at. */
function useProcessTitle(summary: ProcessSummaryState | null | undefined): string {
  const { t } = useTranslation();
  const text = String(summary?.summary ?? '').trim();
  if (text) return text;
  if (summary?.status === 'generating') return t('chat:process.summary_generating');
  return t('chat:process.title');
}

/**
 * The whole of one settled response's work, behind one header.
 *
 * The panel stays mounted while it is closed: the tool cards inside hold their
 * own open state, and remounting them would close every one a reader had
 * already opened whenever the header was shut.
 */
function AssistantTurnProcess({
  responseId,
  summary,
  children,
}: {
  responseId: string;
  summary: ProcessSummaryState | null;
  children: React.ReactNode;
}) {
  const title = useProcessTitle(summary);
  const [open, setOpen] = useProcessOpen(responseId);
  return (
    <Collapsible
      className="group w-full min-w-0 overflow-hidden rounded-[var(--radius)] border border-border bg-muted/30"
      data-testid="assistant-turn-process"
      open={open}
      onOpenChange={setOpen}
    >
      <CollapsibleTrigger
        data-testid="assistant-turn-process-trigger"
        className="ring-inward flex w-full items-center gap-2.5 p-3 text-left text-sm hover:bg-accent/40"
      >
        <span className="flex size-7 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground">
          <ListTreeIcon aria-hidden="true" className="size-4" />
        </span>
        <span className="min-w-0 flex-1 truncate font-medium text-muted-foreground">{title}</span>
        <ChevronDownIcon
          aria-hidden="true"
          className="size-4 shrink-0 text-muted-foreground transition-transform group-data-open:rotate-180"
        />
      </CollapsibleTrigger>
      <CollapsibleContent
        keepMounted
        data-testid="assistant-turn-process-panel"
        className="flex min-w-0 flex-col gap-2.5 border-t border-border px-3 py-3"
      >
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

/**
 * What a running response is doing now, in a few words.
 *
 * It names the call in flight, and between one call returning and the next
 * part arriving it keeps naming the call that just returned: nothing new is in
 * flight in that gap, and a line that empties and comes back reads as a
 * flicker on every step. It follows the latest part's TYPE, never a reasoning
 * part's done state: the translator closes each thinking fragment on its own,
 * so a model that thinks in bursts would otherwise switch the line on and off
 * between fragments of one continuous thought.
 */
function liveActivity(parts: MessagePart[], t: (key: string, options?: Record<string, unknown>) => string): string {
  const tools = parts.filter((part) => part.type === 'dynamic-tool') as DynamicToolUIPart[];
  const unfinished = tools.filter((part) => UNFINISHED_TOOL_STATES.has(part.state));
  const latest = parts.findLast(
    (part) => part.type === 'reasoning' || part.type === 'dynamic-tool' || part.type === 'text',
  );
  const current = unfinished[unfinished.length - 1]
    ?? (latest?.type === 'dynamic-tool' ? latest as DynamicToolUIPart : undefined);
  if (!current) {
    // Before its first part a response is thinking, the same as while it
    // reasons: one word for both, so a short thought before the answer does
    // not read as the line changing its mind.
    return latest?.type === 'text' ? t('chat:message.generating') : t('chat:process.thinking');
  }
  const input = typeof current.input === 'object' && current.input !== null
    ? current.input as Record<string, unknown>
    : {};
  const preview = toolPreview(current.toolName, input);
  const verb = current.state === 'input-streaming'
    ? t('chat:process.preparing', { tool: current.toolName })
    : t(PROCESS_ACTION_KEYS[current.toolName] ?? 'chat:process.running_tool', { tool: current.toolName });
  const more = unfinished.length > 1
    ? ` · ${t('chat:process.more_in_progress', { count: unfinished.length - 1 })}`
    : '';
  return `${verb}${preview ? ` · ${preview}` : ''}${more}`;
}

/**
 * One run of thinking and finished tool calls, behind one header.
 *
 * The header counts the work and says whether the run is still going. What the
 * model is doing at this moment is said once, on the response's own activity
 * line: a header that carried it too would hand it over at every boundary
 * between two runs, and each hand-over is a line that vanishes and reappears.
 */
function AssistantProcess({
  parts,
  running,
  open,
  onOpenChange,
  children,
}: {
  parts: MessagePart[];
  running: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const tools = parts.filter((part) => part.type === 'dynamic-tool') as DynamicToolUIPart[];
  const completed = tools.filter((part) => part.state === 'output-available').length;
  const count = running
    ? t('chat:process.completed_count', { count: completed })
    : tools.length
      ? t('chat:process.tool_calls', { count: tools.length })
      : t('chat:process.reasoning_only');

  return (
    <Collapsible
      className="group w-full min-w-0 overflow-hidden rounded-[var(--radius)] border border-border bg-muted/30"
      data-testid="assistant-process"
      data-running={running ? 'true' : undefined}
      open={open}
      onOpenChange={onOpenChange}
    >
      <CollapsibleTrigger
        data-testid="assistant-process-trigger"
        className="ring-inward flex w-full items-center gap-2.5 p-3 text-left text-sm hover:bg-accent/40"
      >
        <span
          className={cn(
            'flex size-7 shrink-0 items-center justify-center rounded-md',
            running ? 'bg-teal-tint text-teal-fg' : 'bg-muted text-muted-foreground',
          )}
        >
          <ListTreeIcon aria-hidden="true" className="size-4" />
        </span>
        <span className={cn('font-medium', running ? 'text-foreground' : 'text-muted-foreground')}>
          {running
            ? t('chat:process.working')
            : t(tools.length ? 'chat:process.tools_title' : 'chat:process.reasoning_title')}
        </span>
        <span className="ml-auto shrink-0 text-xs text-muted-foreground">{count}</span>
        <ChevronDownIcon
          aria-hidden="true"
          className="size-4 shrink-0 text-muted-foreground transition-transform group-data-open:rotate-180"
        />
      </CollapsibleTrigger>
      <CollapsibleContent
        keepMounted
        data-testid="assistant-process-panel"
        className="flex min-w-0 flex-col gap-2.5 border-t border-border px-3 py-3"
      >
        {children}
      </CollapsibleContent>
    </Collapsible>
  );
}

export function PartRenderer({
  part,
  pendingToolCallId,
  isActiveTurn,
  isStreaming,
  isUser,
  sessionId,
}: {
  part: SDKUIMessage['parts'][number];
  pendingToolCallId?: string;
  isActiveTurn: boolean;
  isStreaming?: boolean;
  isUser?: boolean;
  sessionId?: string;
}) {
  switch (part.type) {
    case 'text':
      if (!part.text) return null;
      // Assistant text carries a stable hook for e2e; user text and reasoning do not.
      return <MarkdownContent text={part.text} testid={isUser ? undefined : 'assistant-text'} />;
    case 'reasoning':
      // Native thinking blocks can contain no visible text. Hide settled
      // empty cards, but retain the activity indicator while streaming.
      if (!part.text?.trim() && !isStreaming) return null;
      return <ThinkingPartCard text={part.text} isStreaming={isStreaming} />;
    case 'dynamic-tool': {
      const dp = part as DynamicToolUIPart;
      const isPending = dp.toolCallId === pendingToolCallId;
      return <ToolPartCard dp={dp} isPending={isPending} isActiveTurn={isActiveTurn} />;
    }
    case 'step-start':
      return null;
    case 'file': {
      const file = part as {
        mediaType?: string;
        url?: string;
        filename?: string;
        sizeBytes?: number;
      };
      const mediaType = String(file.mediaType || '');
      if (mediaType.startsWith('image/')) {
        const prefix = `data:${mediaType};base64,`;
        const url = String(file.url || '');
        if (!url.startsWith(prefix)) return null;
        return <MessageImage mediaType={mediaType} base64={url.slice(prefix.length)} />;
      }
      const filename = String(file.filename || mediaType || 'attachment');
      return (
        <MessageFileAttachment
          filename={filename}
          mediaType={mediaType || 'application/octet-stream'}
          sizeBytes={file.sizeBytes}
        />
      );
    }
    default: {
      const anyPart = part as Record<string, unknown>;
      if (anyPart.type === 'data-input-consumed' && anyPart.data) {
        return <AdditionalInputReceipt data={anyPart.data as { inputId: string; content: string }} />;
      }
      if (anyPart.type === 'data-interaction' && anyPart.data) {
        const interaction = anyPart.data as HistoricalQuestionnaireInteraction;
        return interaction.presentation === 'form' && interaction.status ? <QuestionnaireHistoryCard interaction={interaction} /> : null;
      }
      if (typeof anyPart.type === 'string' && anyPart.type === 'data-process-block' && anyPart.data) {
        const details = anyPart.data as ProcessDetails;
        return (
          <LazyProcessBlock
            details={details}
            sessionId={sessionId}
            renderDetails={(messages) => messages.map((message) => (
              <AssistantMessageParts
                key={message.id}
                parts={message.parts}
                partOwnerId={message.id}
                foldProcess={details.summarize}
              />
            ))}
          />
        );
      }
      if (anyPart.type === 'data-tool-card' && anyPart.data) {
        const card = anyPart.data as { toolCallId?: string; kind?: string; connectorId?: string; name?: string };
        if (card.kind === 'connection_request' && card.connectorId && card.name) {
          return <ConnectionRequestCard connectorId={card.connectorId} name={card.name} />;
        }
        return <>{cardArtifacts(part).map((marker) => (
          <ArtifactToolCard
            key={`${marker.id}:${marker.version}`}
            marker={marker}
          />
        ))}</>;
      }
      if (typeof anyPart.type === 'string' && anyPart.type === 'data-result' && anyPart.data) {
        return <ResultPartCard data={anyPart.data as Record<string, unknown>} />;
      }
      if (anyPart.type === 'data-raw-event' && anyPart.data) {
        return <RawEventCard data={anyPart.data as Record<string, unknown>} />;
      }
      if (typeof anyPart.type === 'string' && anyPart.type === 'data-api-retry' && anyPart.data) {
        return <ApiRetryNote payload={anyPart.data as ApiRetryData} />;
      }
      return null;
    }
  }
}

function AdditionalInputReceipt({ data }: { data: { inputId: string; content: string } }) {
  const { t } = useTranslation();
  return (
    <div data-testid="additional-input-receipt" data-input-id={data.inputId} className="min-w-0 border-l-2 border-border pl-3 text-sm">
      <p className="text-muted-foreground">{t('chat:message.additional_input')}</p>
      <p className="whitespace-pre-wrap break-words">{data.content}</p>
    </div>
  );
}

/**
 * An image inside a message, on the elements kit's `Image`.
 *
 * `Image` takes the picture the way the durable block holds it — base64
 * plus a media type — and builds the data URL itself. Its props come
 * from the SDK's generated-file type, so it also names a `uint8Array` it
 * destructures and never reads; the bytes are in `base64`, and decoding them
 * a second time just to satisfy the name would be work nothing consumes.
 */
function MessageImage({ mediaType, base64 }: { mediaType: string; base64: string }) {
  const { t } = useTranslation();
  return (
    <Image
      data-testid="message-image"
      data-media-type={mediaType}
      base64={base64}
      mediaType={mediaType}
      uint8Array={EMPTY_IMAGE_BYTES}
      alt={t('chat:message.pasted_image')}
      className="max-h-80 border border-border object-contain"
    />
  );
}

const EMPTY_IMAGE_BYTES = new Uint8Array();

/**
 * The files a user message carries, after its words.
 *
 * A picture is drawn when its bytes cost nothing to read: this page holds
 * them (it is sending the message), or the store keeps them because the file
 * went inside the model message. Every other file is a chip that downloads
 * when the reader asks: it is read from the agent's workspace, and reading
 * that can wake a parked sandbox, so the page never fetches it on its own.
 */
function UserMessageAttachments({
  attachments,
  sessionId,
}: {
  attachments: readonly MessageAttachment[];
  sessionId?: string;
}) {
  const { attachmentUrl } = useTranscriptAccess();
  return (
    <>
      {attachments.map((attachment, index) => {
        if (isLocalAttachment(attachment)) {
          return <LocalMessageAttachment key={`local-${index}`} attachment={attachment} />;
        }
        const url = sessionId && attachmentUrl ? attachmentUrl(sessionId, attachment.attachment_id) : undefined;
        const title = attachment.path || undefined;
        if (attachment.sent_inline && attachment.kind === 'image' && url) {
          return (
            <MessageAttachmentImage
              key={attachment.attachment_id}
              src={url}
              name={attachment.name}
              mediaType={attachment.media_type}
              title={title}
            />
          );
        }
        return (
          <MessageFileAttachment
            key={attachment.attachment_id}
            filename={attachment.name}
            mediaType={attachment.media_type}
            sizeBytes={attachment.size}
            href={url}
            title={title}
          />
        );
      })}
    </>
  );
}

/** A file of a message on its way, drawn from the bytes the page holds, as history will draw it. */
function LocalMessageAttachment({ attachment }: { attachment: LocalAttachment }) {
  const isImage = attachment.kind === 'image';
  const src = useObjectUrl(isImage ? attachment.file : null);
  if (isImage) {
    return src
      ? <MessageAttachmentImage src={src} name={attachment.name} mediaType={attachment.media_type} />
      : null;
  }
  return (
    <MessageFileAttachment
      filename={attachment.name}
      mediaType={attachment.media_type}
      sizeBytes={attachment.size}
    />
  );
}

/** A picture a message carried, at a URL; drawn as `MessageImage` draws one held in the message. */
function MessageAttachmentImage({
  src,
  name,
  mediaType,
  title,
}: {
  src: string;
  name: string;
  mediaType: string;
  title?: string;
}) {
  return (
    <img
      data-testid="message-image"
      data-media-type={mediaType}
      src={src}
      alt={name}
      title={title}
      className="h-auto max-h-80 max-w-full overflow-hidden rounded-md border border-border object-contain"
    />
  );
}

function MessageFileAttachment({
  filename,
  mediaType,
  sizeBytes,
  href,
  title,
}: {
  filename: string;
  mediaType: string;
  sizeBytes?: number;
  /** Where the file downloads from, when the reader may read it. */
  href?: string;
  /** Where the agent's workspace keeps the file. */
  title?: string;
}) {
  const isDoc = mediaType === 'application/pdf' || mediaType.startsWith('text/');
  const sizeLabel = formatAttachmentBytes(sizeBytes);
  const content = (
    <>
      {isDoc ? (
        <FileTextIcon className="size-4 shrink-0 text-muted-foreground" />
      ) : (
        <FileIcon className="size-4 shrink-0 text-muted-foreground" />
      )}
      <span className="min-w-0 truncate font-medium">{filename}</span>
      {sizeLabel && (
        <span className="shrink-0 text-11 text-muted-foreground">{sizeLabel}</span>
      )}
    </>
  );
  const className = 'inline-flex min-w-0 max-w-full items-center gap-2 rounded-lg border border-border bg-muted/40 px-2.5 py-1.5 text-xs text-foreground';
  const attributes = {
    'data-testid': 'message-file-attachment',
    'data-filename': filename,
    'data-media-type': mediaType,
    title,
  };
  return href ? (
    <a
      {...attributes}
      href={href}
      download={filename}
      className={cn(className, 'transition-colors hover:bg-muted')}
    >
      {content}
    </a>
  ) : (
    <div {...attributes} className={className}>
      {content}
    </div>
  );
}

export const MarkdownContent = MarkdownProse;

/**
 * A thinking block, on the kit's `Reasoning`.
 *
 * The collapsible, the trigger with its shimmer and chevron, and the
 * open-while-streaming behaviour are upstream's. `getThinkingMessage` is the
 * seam it provides for the label, so this wrapper keeps the copy under `t()`
 * (docs/maintainers/upstream-drift-ledger.md — a product decision goes in a
 * wrapper, not into the vendored file).
 *
 * The label deliberately ignores the duration `Reasoning` measures. That
 * duration exists only for a browser that watched the block stream; this
 * transcript is durable, so the same message on reload would fall back to
 * upstream's "a few seconds" and a reader would see the line change under
 * them for a turn that had not.
 *
 * The panel is a plain `CollapsibleContent`, not `ReasoningContent`, which
 * renders Streamdown. One markdown renderer per transcript: everything else
 * here goes through `MarkdownContent` (react-markdown + rehype-highlight),
 * and that is the only path that applies `localizeDisplayText` to vendor text.
 * `CollapsibleContent` is the panel `ReasoningContent` wraps, so the trigger's
 * `aria-controls` still resolves (§10).
 */
export function ThinkingPartCard({ text, isStreaming }: { text: string; isStreaming?: boolean }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(Boolean(isStreaming));

  // Streaming opens a fragment once; the reader owns its later disclosure.
  useEffect(() => {
    if (isStreaming) setOpen(true);
  }, [isStreaming]);

  return (
    <Reasoning
      data-testid="reasoning-part"
      data-chars={text.trim().length}
      open={open}
      onOpenChange={setOpen}
      className={cn(
        'mb-0 overflow-hidden rounded-[var(--radius)] border bg-muted/60 transition-colors',
        isStreaming ? 'border-primary/40' : 'border-border',
      )}
    >
      <ReasoningTrigger
        className="ring-inward px-3 py-2 text-13 hover:bg-accent/40"
        getThinkingMessage={() => (
          <span className="flex flex-1 items-center gap-2 text-left">
            <span className="t-eyebrow">
              {t(isStreaming ? 'chat:message.thinking' : 'chat:message.thought_process')}
            </span>
          </span>
        )}
      />
      <CollapsibleContent className="border-t border-border">
        <div className="max-h-[400px] min-w-0 overflow-y-auto overflow-x-hidden px-3 py-2.5">
          <MarkdownContent text={text} />
        </div>
      </CollapsibleContent>
    </Reasoning>
  );
}
