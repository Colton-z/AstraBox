import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from '@/router/navigation';
import { MoreHorizontal, PanelRight } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { SidebarTrigger } from '@/components/ui/sidebar';
import { Ellipsis } from '@/components/shell';
import { RunId, StatusPill, type PillTone } from '../../components/AstraConsole';
import { localizeDisplayText } from '../../utils/format';
import { renameSession } from '../../api';
import type { SessionRecord } from '../../types';
import { ShareDialog } from './ShareDialog';
import { SessionTitleInput } from './SessionTitleInput';
import { InlineEditableTitle } from './ConversationPrimitives';
import { AssistantProfile } from '../../assistant/AssistantProfile';

// Top page-chrome header: run id / model badge / title / status pill, the
// runtime-unavailable + last-error hints beneath it, and the terminate / end
// conversation / recover actions.
export function SessionHeader({
  session,
  headerIsLive,
  headerTone,
  headerStatusLabel,
  headerRunState,
  showRuntimeUnavailableBanner,
  showSessionLastError,
  isAssistantConversation,
  isAgentChat,
  isTerminated,
  lifecycleState,
  terminateLoading,
  handleEndConversation,
  handleTerminate,
  showRecoverButton,
  handleRecover,
  showActivateButton = false,
  isActivating = false,
  handleActivate,
  showWorkspaceToggle = false,
  workspaceBadgeCount = 0,
  onOpenWorkspace,
  displayModel,
}: {
  session: SessionRecord;
  headerIsLive: boolean;
  headerTone: PillTone;
  headerStatusLabel: string;
  headerRunState: string;
  showRuntimeUnavailableBanner: boolean;
  showSessionLastError: boolean;
  isAssistantConversation: boolean;
  isAgentChat: boolean;
  isTerminated: boolean;
  lifecycleState: string;
  terminateLoading: boolean;
  handleEndConversation: () => void;
  handleTerminate: () => void;
  showRecoverButton: boolean;
  handleRecover: () => void;
  showActivateButton?: boolean;
  isActivating?: boolean;
  handleActivate?: () => void;
  showWorkspaceToggle?: boolean;
  workspaceBadgeCount?: number;
  onOpenWorkspace?: () => void;
  displayModel?: string | null;
}) {
  const activeModel = displayModel ?? session.model_name;
  const { t } = useTranslation();
  const [renaming, setRenaming] = useState(false);
  // A title just saved shows until a read of the session carries it; the
  // rename's session notice is what asks for that read.
  const [savedTitle, setSavedTitle] = useState<string | null>(null);
  useEffect(() => {
    setSavedTitle(null);
  }, [session.title]);
  const title = savedTitle ?? session.title;
  const displayTitle = title || t('chat:page.session_title_fallback', { id: session.session_id.slice(0, 8) });
  const rename = async (next: string) => {
    setRenaming(false);
    setSavedTitle(next);
    try {
      await renameSession(session.session_id, next);
    } catch (err) {
      setSavedTitle(null);
      toast.error(t('shell:session_rename_failed'), { description: (err as Error).message });
    }
  };
  // This view renders no top bar, so the document title is set from the one
  // name it does show; without it every conversation shares one browser tab
  // label and one history entry.
  const pageName = title || session.session_id.slice(0, 8);
  useEffect(() => {
    document.title = pageName ? `${pageName} · AstraBox` : 'AstraBox';
  }, [pageName]);
  const showEndOrTerminate = isAssistantConversation || !isAgentChat;
  const endDisabled = isTerminated || lifecycleState === 'deleted' || terminateLoading;
  const showLifecycleAction = showRecoverButton || (showActivateButton && Boolean(handleActivate));
  return (
    <header className="flex shrink-0 flex-wrap items-center justify-between gap-x-2 gap-y-2 border-b border-border px-3 py-2 sm:flex-nowrap sm:gap-3 sm:px-4 sm:py-2.5">
      {/* The rail's only control lives in `AppShell`'s top bar, and this
          view replaces that bar rather than sitting under it — so without
          this the sidebar cannot be collapsed from the one screen a
          conversation is read on. */}
      <div className="flex min-w-0 flex-1 items-center gap-2 sm:gap-2.5">
        <SidebarTrigger className="-ml-1 size-9 shrink-0 text-muted-foreground hover:text-foreground sm:size-7" />
        <div className="h-4 w-px shrink-0 bg-border" />
        <div className="min-w-0 flex-1">
          <div className="mb-0.5 flex min-w-0 items-center gap-1.5 overflow-hidden sm:mb-1 sm:gap-2.5">
            {/* The level above this conversation, and the way back to it: a
                generated title says what was asked, not which Agent answers. A
                deleted Agent has no page to go back to, so it is named only. */}
            {session.agent_id && session.agent_name && (
              session.agent_state === 'DELETING' || session.agent_state === 'DELETED' ? (
                <span data-testid="session-agent" className="inline-block max-w-32 truncate text-12 text-muted-foreground sm:max-w-48">
                  {session.agent_name}
                </span>
              ) : (
                <Link
                  data-testid="session-agent"
                  to={`/agents/${encodeURIComponent(session.agent_id)}`}
                  className="inline-block max-w-32 truncate rounded-sm text-12 text-muted-foreground transition-colors hover:text-foreground hover:underline sm:max-w-48"
                >
                  {session.agent_name}
                </Link>
              )
            )}
            <span className="hidden sm:inline-flex">
              <RunId id={session.session_id} live={headerIsLive} />
            </span>
            {activeModel && (
              <span
                data-testid="session-header-model"
                title={activeModel}
                className="t-mono inline-flex min-w-0 max-w-36 items-center overflow-hidden rounded-md border border-border px-1.5 py-0.5 text-10 leading-tight text-muted-foreground sm:max-w-56"
              >
                <span className="block truncate">{activeModel}</span>
              </span>
            )}
          </div>
          <div className="flex min-w-0 items-center gap-1.5 sm:gap-2">
            {renaming ? (
              <SessionTitleInput
                title={displayTitle}
                onSubmit={(next) => { void rename(next); }}
                onCancel={() => setRenaming(false)}
                className="h-9 w-80 max-w-full text-base sm:h-7 sm:text-15 md:text-15"
              />
            ) : (
              <InlineEditableTitle
                title={displayTitle}
                tooltip={t('shell:session_rename')}
                onEdit={() => setRenaming(true)}
              />
            )}
            <StatusPill tone={headerTone} state={headerRunState} className="shrink-0">{headerStatusLabel}</StatusPill>
          </div>
          {showRuntimeUnavailableBanner && <p className="mt-1 text-11 text-citrine-fg">{t('chat:status.runtime_disconnected')}</p>}
          {/* The deployment's own words, marked as quoted: `last_error` carries
              raw exception text and wire spellings straight from the API, and
              the rules about how this product writes do not reach text it did
              not write (§8). */}
          {showSessionLastError && (
            <p data-slot="verbatim" className="mt-1 max-w-full break-words text-xs text-destructive sm:max-w-md">
              <Ellipsis>{localizeDisplayText(String(session.last_error ?? ''))}</Ellipsis>
            </p>
          )}
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1 sm:gap-1.5">
        {isAssistantConversation && session.assistant_id && (
          <AssistantProfile assistantId={session.assistant_id} />
        )}
        <ShareDialog sessionId={session.session_id} />
        {showWorkspaceToggle && onOpenWorkspace && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            data-testid="session-workspace-toggle"
            aria-label={t('chat:header.open_workspace')}
            title={t('chat:header.open_workspace')}
            className="h-9 min-w-9 gap-1.5 px-2 sm:h-7 sm:min-w-0 sm:px-2.5"
            onClick={onOpenWorkspace}
          >
            <PanelRight className="size-4" />
            <span className="hidden sm:inline">{t('chat:header.open_workspace')}</span>
            {workspaceBadgeCount > 0 && (
              <span className="rounded bg-muted px-1 py-0.5 text-10 leading-none tabular-nums text-foreground">
                {workspaceBadgeCount}
              </span>
            )}
          </Button>
        )}
        {/* One size for every action in this strip, taken from the band rather
            than written per button: `sm` is what the share trigger beside them
            and the retry banner under them already stand at (§9). */}
        {isAssistantConversation ? (
          <Button variant="outline" size="sm" className="hidden sm:inline-flex" onClick={handleEndConversation} disabled={endDisabled}>
            {terminateLoading ? t('chat:header.ending') : t('chat:header.end_conversation')}
          </Button>
        ) : !isAgentChat && (
          <Button variant="outline" size="sm" className="hidden sm:inline-flex" onClick={handleTerminate} disabled={endDisabled}>
            {terminateLoading ? t('chat:header.terminating') : t('chat:header.terminate')}
          </Button>
        )}
        {showEndOrTerminate && (
          <DropdownMenu>
            <DropdownMenuTrigger
              render={(props) => (
                <Button
                  {...(props as React.ComponentProps<typeof Button>)}
                  type="button"
                  variant="ghost"
                  size="icon-sm"
                  className={cn("size-9 sm:hidden", props.className)}
                  aria-label={t('chat:header.more_actions')}
                />
              )}
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" collisionPadding={12} className="min-w-44 max-w-[calc(100vw-1.5rem)]">
              {activeModel && (
                <>
                  <div className="px-2 py-1.5 text-11 text-muted-foreground">
                    <div className="t-mono truncate">{activeModel}</div>
                    <div className="t-mono truncate opacity-75">{session.session_id.slice(0, 8)}</div>
                  </div>
                  <DropdownMenuSeparator />
                </>
              )}
              <DropdownMenuItem
                className="min-h-10 sm:min-h-0"
                disabled={endDisabled}
                onSelect={isAssistantConversation ? handleEndConversation : handleTerminate}
              >
                {isAssistantConversation
                  ? (terminateLoading ? t('chat:header.ending') : t('chat:header.end_conversation'))
                  : (terminateLoading ? t('chat:header.terminating') : t('chat:header.terminate'))}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {showLifecycleAction && (
        <div className="flex w-full shrink-0 items-center justify-end gap-1.5 sm:w-auto">
          {showRecoverButton && (
            <Button data-testid="session-recover" size="sm" className="h-9 flex-1 hover:bg-astra-2 sm:h-7 sm:flex-none" onClick={handleRecover}>
              {t('chat:header.recover_session')}
            </Button>
          )}
          {!showRecoverButton && showActivateButton && handleActivate && (
            <Button
              data-testid="session-activate"
              variant="outline"
              size="sm"
              className="h-9 flex-1 sm:h-7 sm:flex-none"
              onClick={handleActivate}
              disabled={isActivating}
            >
              {isActivating ? t('chat:header.activating_session') : t('chat:header.activate_session')}
            </Button>
          )}
        </div>
      )}
    </header>
  );
}
