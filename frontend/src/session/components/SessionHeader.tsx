import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { SidebarTrigger } from '@/components/ui/sidebar';
import { Ellipsis } from '@/components/shell';
import { RunId, StatusPill, type PillTone } from '../../components/AstraConsole';
import { localizeDisplayText } from '../../utils/format';
import { renameSession } from '../../api';
import type { SessionRecord } from '../../types';
import { ShareDialog } from './ShareDialog';
import { SessionTitleInput } from './SessionTitleInput';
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
}) {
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
  return (
    <header className="flex items-center justify-between gap-3 border-b border-border px-4 py-2.5 shrink-0">
      {/* The rail's only control lives in `AppShell`'s top bar, and this
          view replaces that bar rather than sitting under it — so without
          this the sidebar cannot be collapsed from the one screen a
          conversation is read on. */}
      <div className="flex min-w-0 items-center gap-2.5">
        <SidebarTrigger className="-ml-1 shrink-0 text-muted-foreground hover:text-foreground" />
        <div className="h-4 w-px shrink-0 bg-border" />
        <div className="min-w-0">
          <div className="mb-1 flex items-center gap-2.5">
            {/* The level above this conversation, and the way back to it: a
                generated title says what was asked, not which Agent answers. A
                deleted Agent has no page to go back to, so it is named only. */}
            {session.agent_id && session.agent_name && (
              session.agent_state === 'DELETING' || session.agent_state === 'DELETED' ? (
                <span data-testid="session-agent" className="max-w-48 truncate text-12 text-muted-foreground">
                  {session.agent_name}
                </span>
              ) : (
                <Link
                  data-testid="session-agent"
                  to={`/agents/${encodeURIComponent(session.agent_id)}`}
                  className="max-w-48 truncate rounded-sm text-12 text-muted-foreground transition-colors hover:text-foreground hover:underline"
                >
                  {session.agent_name}
                </Link>
              )
            )}
            <RunId id={session.session_id} live={headerIsLive} />
            {session.model_name && (
              <span className="t-mono rounded-md border border-border px-1.5 py-0.5 text-10 text-muted-foreground">
                {session.model_name}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2 min-w-0">
            {renaming ? (
              <SessionTitleInput
                title={displayTitle}
                onSubmit={(next) => { void rename(next); }}
                onCancel={() => setRenaming(false)}
                className="w-80 max-w-full text-15 md:text-15"
              />
            ) : (
              <h1 className="t-h2-tight -mx-1 min-w-0 text-15 tracking-[-0.01em]">
                <button
                  type="button"
                  title={t('shell:session_rename')}
                  className="block max-w-full truncate rounded-md px-1 text-left transition-colors hover:bg-muted"
                  onClick={() => setRenaming(true)}
                >
                  {displayTitle}
                </button>
              </h1>
            )}
            <StatusPill tone={headerTone} state={headerRunState}>{headerStatusLabel}</StatusPill>
          </div>
          {showRuntimeUnavailableBanner && <p className="mt-1 text-11 text-citrine-fg">{t('chat:status.runtime_disconnected')}</p>}
          {/* The deployment's own words, marked as quoted: `last_error` carries
              raw exception text and wire spellings straight from the API, and
              the rules about how this product writes do not reach text it did
              not write (§8). */}
          {showSessionLastError && (
            <p data-slot="verbatim" className="mt-1 max-w-md text-xs text-destructive">
              <Ellipsis>{localizeDisplayText(String(session.last_error ?? ''))}</Ellipsis>
            </p>
          )}
        </div>
      </div>
      <div className="flex items-center gap-1.5 shrink-0">
        {isAssistantConversation && session.assistant_id && (
          <AssistantProfile assistantId={session.assistant_id} />
        )}
        <ShareDialog sessionId={session.session_id} />
        {/* One size for every action in this strip, taken from the band rather
            than written per button: `sm` is what the share trigger beside them
            and the retry banner under them already stand at (§9). */}
        {isAssistantConversation ? (
          <Button variant="outline" size="sm" onClick={handleEndConversation} disabled={isTerminated || lifecycleState === 'deleted' || terminateLoading}>
            {terminateLoading ? t('chat:header.ending') : t('chat:header.end_conversation')}
          </Button>
        ) : !isAgentChat && (
          <Button variant="outline" size="sm" onClick={handleTerminate} disabled={isTerminated || lifecycleState === 'deleted' || terminateLoading}>
            {terminateLoading ? t('chat:header.terminating') : t('chat:header.terminate')}
          </Button>
        )}
        {showRecoverButton && <Button data-testid="session-recover" size="sm" className="hover:bg-astra-2" onClick={handleRecover}>{t('chat:header.recover_session')}</Button>}
        {!showRecoverButton && showActivateButton && handleActivate && (
          <Button
            data-testid="session-activate"
            variant="outline"
            size="sm"
            onClick={handleActivate}
            disabled={isActivating}
          >
            {isActivating ? t('chat:header.activating_session') : t('chat:header.activate_session')}
          </Button>
        )}
      </div>
    </header>
  );
}
