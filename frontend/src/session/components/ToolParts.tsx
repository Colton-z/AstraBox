import React, { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { diffLines } from 'diff';
import type { DynamicToolUIPart } from 'ai';
import { Tool, ToolContent, ToolInput, ToolOutput } from '@/components/ai-elements/tool';
import { CollapsibleTrigger } from '@/components/ui/collapsible';
import { Plan, PlanHeader, PlanTitle, PlanContent, PlanTrigger } from '@/components/ai-elements/plan';
import { Queue, QueueList, QueueItem, QueueItemIndicator, QueueItemContent } from '@/components/ai-elements/queue';
import { Task, TaskTrigger, TaskContent, TaskItem, TaskItemFile } from '@/components/ai-elements/task';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  ArrowRightIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  CircleIcon,
  ClockIcon,
  WrenchIcon,
  XCircleIcon,
} from 'lucide-react';
import { cn } from '@/lib/utils';
import { useSubagentNavigation } from './subagentNavigation';
import {
  toolIcon,
  formatToolInputBody,
  localizeDisplayText,
  summarizeInlineValue,
} from '../../utils/format';
import { getToolStateLabelKey } from '../toolState';
import { formatOutput, parseTodoString } from '../utils/chatHelpers';

function getToolInput(dp: DynamicToolUIPart): Record<string, unknown> {
  return (typeof dp.input === 'object' && dp.input !== null ? dp.input : {}) as Record<string, unknown>;
}

function getToolApprovalApproved(dp: DynamicToolUIPart): boolean | null {
  const approval = (dp as { approval?: { approved?: boolean } }).approval;
  return typeof approval?.approved === 'boolean' ? approval.approved : null;
}

function getToolDisplayLabelKey(
  dp: DynamicToolUIPart,
  isPending: boolean,
  isActiveTurn: boolean,
): string {
  return getToolStateLabelKey({
    state: dp.state,
    providerExecuted: dp.providerExecuted === true,
    isPending,
    isActiveTurn,
    approvalApproved: getToolApprovalApproved(dp),
  });
}

function ToolStateBadge({ label }: { label: string }) {
  return (
    <Badge variant="secondary" className="shrink-0 text-xs">
      {label}
    </Badge>
  );
}

// What the state means, in the palette §7 assigns it: waiting is citrine,
// settled is mint, refused is plasma, failed is crimson. `approval-responded`
// is deliberately unpainted — it is a step on the way to one of the others,
// not a resting state a reader has to pick out.
const TOOL_STATE_ICON: Record<DynamicToolUIPart['state'], React.ReactNode> = {
  'approval-requested': <ClockIcon className="size-4 text-citrine-fg" />,
  'approval-responded': <CheckCircleIcon className="size-4" />,
  'input-available': <ClockIcon className="size-4 animate-pulse" />,
  'input-streaming': <CircleIcon className="size-4" />,
  'output-available': <CheckCircleIcon className="size-4 text-mint-fg" />,
  'output-denied': <XCircleIcon className="size-4 text-plasma-fg" />,
  'output-error': <XCircleIcon className="size-4 text-crimson-fg" />,
};

/**
 * The tool card's header row, with a status the vendored header cannot say.
 *
 * `ToolHeader` prints the raw part state in English. What belongs on the card
 * is the label `getToolStateLabelKey` derives — which reads `providerExecuted`,
 * whether the turn is still live, and how an approval was answered, so it
 * separates cases the state alone runs together — and it is translated.
 *
 * The row is composed from the same primitives the vendored header uses rather
 * than edited into it, which is how a product decision survives the next
 * re-vendor (docs/maintainers/upstream-drift-ledger.md). The chevron turns on
 * `data-open`, the attribute the collapsible sets.
 */
export function ToolPartHeader({
  state,
  toolName,
  label,
  unfinished = false,
}: {
  state: DynamicToolUIPart['state'];
  toolName: string;
  label: string;
  /** The call never returned and its response has ended: no state of its own is current. */
  unfinished?: boolean;
}) {
  return (
    <CollapsibleTrigger
      aria-label={`${toolName} ${label}`}
      className="flex w-full min-w-0 items-center justify-between gap-2 p-3 sm:gap-4"
    >
      <div className="flex min-w-0 items-center gap-2">
        <WrenchIcon className="size-4 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium text-sm">{toolName}</span>
        <span className="flex shrink-0 items-center gap-1.5">
          {unfinished ? <CircleIcon className="size-4 text-muted-foreground" /> : TOOL_STATE_ICON[state]}
          <ToolStateBadge label={label} />
        </span>
      </div>
      <ChevronDownIcon className="size-4 shrink-0 text-muted-foreground transition-transform group-data-open:rotate-180" />
    </CollapsibleTrigger>
  );
}

export function ToolPartCard({
  dp,
  isPending,
  isActiveTurn,
}: {
  dp: DynamicToolUIPart;
  isPending: boolean;
  isActiveTurn: boolean;
}) {
  if (dp.toolName === 'Edit' || dp.toolName === 'Write') {
    return <FileChangePartCard dp={dp} isPending={isPending} isActiveTurn={isActiveTurn} />;
  }
  if (dp.toolName === 'TodoWrite') {
    return <TodoWritePartCard dp={dp} isPending={isPending} isActiveTurn={isActiveTurn} />;
  }
  if (dp.toolName === 'ExitPlanMode') {
    return <ExitPlanModePartCard dp={dp} isPending={isPending} isActiveTurn={isActiveTurn} />;
  }
  return <GenericToolPartCard dp={dp} isPending={isPending} isActiveTurn={isActiveTurn} />;
}

function GenericToolPartCard({
  dp,
  isPending,
  isActiveTurn,
}: {
  dp: DynamicToolUIPart;
  isPending: boolean;
  isActiveTurn: boolean;
}) {
  const { t } = useTranslation();
  const labelKey = getToolDisplayLabelKey(dp, isPending, isActiveTurn);
  const label = t(labelKey);
  const navigation = useSubagentNavigation();
  const childRuns = navigation.agents.filter((agent) => agent.toolCallIds.includes(dp.toolCallId));
  const toolBorder = isPending
    ? 'border-citrine/45'
    : dp.state === 'output-error' || dp.state === 'output-denied'
      ? 'border-destructive/40'
      : undefined;

  // `mb-0`: the kit's Tool carries `mb-4`, which would stack onto the `gap-2.5`
  // MessageContent lays between parts and leave a trailing gap under a message
  // that ends in a tool card. Spacing here is the parent's gap alone
  // (`docs/frontend-design.md` §0).
  return (
    <Tool data-tool-call-id={dp.toolCallId} className={cn('mb-0 bg-card/40 transition-colors', toolBorder)}>
      <ToolPartHeader
        state={dp.state}
        toolName={dp.toolName}
        label={label}
        unfinished={labelKey === 'chat:tool_state.unfinished'}
      />
      <ToolContent className="min-w-0 max-w-full overflow-x-hidden p-3 sm:p-4">
        <ToolInput input={dp.input} />
        {(dp.state === 'output-available' || dp.state === 'output-error') && (
          <ToolOutput output={dp.output} errorText={dp.errorText} />
        )}
        {childRuns.map((child) => (
          <div key={child.childRunId} className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-t border-border bg-muted/30 px-3 py-1.5">
            <span className="font-mono text-10 text-muted-foreground">
              subagent <span className="rounded bg-muted px-1">{child.childRunId.slice(0, 8)}</span>
            </span>
            <Button
              size="sm"
              variant="ghost"
              className="h-8 gap-1 text-xs sm:h-7"
              onClick={() => navigation.openSubagent(child.childRunId)}
            >
              {t('chat:tool.open_in_agents')}
              <ArrowRightIcon className="size-3" />
            </Button>
          </div>
        ))}
      </ToolContent>
    </Tool>
  );
}

function FileChangePartCard({
  dp,
  isPending,
  isActiveTurn,
}: {
  dp: DynamicToolUIPart;
  isPending: boolean;
  isActiveTurn: boolean;
}) {
  const { t } = useTranslation();
  const input = getToolInput(dp);
  const isEdit = dp.toolName === 'Edit';
  const filePath = String(input.file_path ?? input.path ?? 'unknown');
  const shortPath = filePath.split('/').slice(-3).join('/');
  const isDenied = dp.state === 'output-denied' || getToolApprovalApproved(dp) === false;
  const hasError = dp.state === 'output-error';
  const label = t(getToolDisplayLabelKey(dp, isPending, isActiveTurn));

  const oldStr = isEdit ? String(input.old_string ?? '') : '';
  const newStr = isEdit ? String(input.new_string ?? '') : String(input.content ?? '');

  const diffResult = useMemo(() => {
    if (isEdit && oldStr && newStr) return diffLines(oldStr, newStr);
    if (!isEdit && newStr) return diffLines('', newStr);
    return [];
  }, [isEdit, oldStr, newStr]);

  const linesAdded = diffResult.filter(p => p.added).reduce((s, p) => s + (p.count ?? 0), 0);
  const linesRemoved = diffResult.filter(p => p.removed).reduce((s, p) => s + (p.count ?? 0), 0);

  return (
    <Task data-tool-call-id={dp.toolCallId} defaultOpen={isPending}>
      <TaskTrigger title={shortPath}>
        <div className="flex w-full min-w-0 cursor-pointer flex-wrap items-center gap-x-2 gap-y-1 text-sm sm:flex-nowrap">
          <span className="shrink-0">
            {isPending ? '\u23F3' : hasError || isDenied ? <span className="text-destructive">{'\u2717'}</span> : dp.state === 'output-available' ? <span className="text-mint-fg">{'\u2713'}</span> : '\u25CB'}
          </span>
          <TaskItemFile className="min-w-0 truncate">{shortPath}</TaskItemFile>
          {/* Gains and losses take the palette's completed and failed hues;
              "New" takes none, because it is a fact about the file rather than
              a run state, and §7 keeps the status hues for run states. */}
          <span className="flex shrink-0 items-center gap-1 text-xs">
            {linesAdded > 0 && <span className="text-mint-fg">+{linesAdded}</span>}
            {linesRemoved > 0 && <span className="text-crimson-fg">-{linesRemoved}</span>}
            {!isEdit && <span className="rounded-full border bg-muted px-1.5 text-10 text-muted-foreground">{t('chat:tool.new_file')}</span>}
          </span>
          <ToolStateBadge label={label} />
          {/* The group is the collapsible trigger, which marks itself
              `data-open`. Radix's `data-[state=open]` matches nothing on it. */}
          <ChevronDownIcon className="ml-auto size-4 shrink-0 text-muted-foreground transition-transform group-data-open:rotate-180" />
        </div>
      </TaskTrigger>
      <TaskContent>
        {diffResult.length > 0 && (
          <div
            data-slot="verbatim"
            className="min-w-0 max-w-full overflow-x-auto rounded-md border border-border bg-muted/30 font-mono text-xs leading-5"
          >
            {diffResult.map((part, i) => {
              const lines = part.value.replace(/\n$/, '').split('\n');
              return lines.map((line, j) => (
                <div
                  key={`${i}-${j}`}
                  className={`flex min-w-0 ${part.added ? 'bg-mint/10 text-mint-fg' : part.removed ? 'bg-crimson/10 text-crimson-fg' : 'text-muted-foreground'}`}
                >
                  <span className="select-none w-5 shrink-0 text-center opacity-50">{part.added ? '+' : part.removed ? '-' : ' '}</span>
                  <span className="min-w-0 flex-1 whitespace-pre-wrap break-all px-1">{line}</span>
                </div>
              ));
            })}
          </div>
        )}
        {dp.state === 'output-available' && dp.output !== undefined && (
          <TaskItem>
            <pre className="mt-1 max-w-full overflow-x-auto whitespace-pre-wrap break-words rounded-md bg-muted/50 p-2 text-xs text-muted-foreground">{localizeDisplayText(formatOutput(dp.output))}</pre>
          </TaskItem>
        )}
        {dp.state === 'output-error' && dp.errorText && (
          <TaskItem>
            <pre className="mt-1 max-w-full overflow-x-auto whitespace-pre-wrap break-words rounded-md bg-destructive/10 p-2 text-xs text-destructive">{localizeDisplayText(String(dp.errorText))}</pre>
          </TaskItem>
        )}
      </TaskContent>
    </Task>
  );
}

function TodoWritePartCard({
  dp,
}: {
  dp: DynamicToolUIPart;
  isPending: boolean;
  isActiveTurn: boolean;
}) {
  const { t } = useTranslation();
  const input = getToolInput(dp);
  const todos = parseTodoString(input.todos);
  if (todos.length === 0) return null;

  return (
    <Queue data-tool-call-id={dp.toolCallId}>
      {/* QueueList is the `<ul>` the QueueItem `<li>` rows require; without it
          the list items had no list to belong to. The inner row div stays:
          QueueItem is flex-col, and these three cells sit on one line. */}
      {/* `my-0`: QueueList's `mt-2 -mb-1` is the gap under a QueueSection
          header, and this card has no header for it to leave room below. */}
      <QueueList className="my-0">
        {todos.map((todo, index) => {
          const status = String(todo.status ?? 'pending');
          const content = summarizeInlineValue(todo.content) || t('chat:tool.todo_item', { index: index + 1 });
          const completed = status === 'completed';
          return (
            <QueueItem key={`${content}:${index}`}>
              <div className="flex min-w-0 items-center gap-2">
                <QueueItemIndicator completed={completed} />
                <QueueItemContent completed={completed}>{content}</QueueItemContent>
                {status === 'in_progress' && (
                  <span className="text-xs text-citrine-fg shrink-0">{t('chat:tool.in_progress')}</span>
                )}
              </div>
            </QueueItem>
          );
        })}
      </QueueList>
    </Queue>
  );
}

function ExitPlanModePartCard({
  dp,
  isPending,
  isActiveTurn,
}: {
  dp: DynamicToolUIPart;
  isPending: boolean;
  isActiveTurn: boolean;
}) {
  const { t } = useTranslation();
  const input = getToolInput(dp);
  const plan = String(input.plan ?? '').trim();
  const title = String(input.title ?? 'Plan').trim();
  const label = t(getToolDisplayLabelKey(dp, isPending, isActiveTurn));

  return (
    <Plan data-tool-call-id={dp.toolCallId} isStreaming={isPending} defaultOpen={isPending}>
      <PlanHeader className="flex-wrap gap-2 sm:flex-nowrap">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <PlanTitle className="min-w-0 break-words">{title || t('chat:tool.execution_plan')}</PlanTitle>
          <ToolStateBadge label={label} />
        </div>
        {/* The vendored trigger names itself "Toggle plan" in English; an
            aria-label on the button is what a reader's screen reader takes
            instead, so the name arrives in their language. */}
        <PlanTrigger aria-label={t('misc:plan.toggle')} />
      </PlanHeader>
      <PlanContent>
        {plan && (
          <div className="whitespace-pre-wrap break-words rounded-md bg-muted/50 p-3 text-sm text-muted-foreground">
            {plan}
          </div>
        )}
        {dp.state === 'output-available' && dp.output !== undefined && (
          <div className="mt-2 text-xs text-muted-foreground">
            {localizeDisplayText(formatOutput(dp.output))}
          </div>
        )}
      </PlanContent>
    </Plan>
  );
}
