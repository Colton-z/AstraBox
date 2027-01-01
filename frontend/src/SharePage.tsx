import { ArtifactNavigationProvider } from '@/artifacts/navigation';
import { useMemo } from 'react';
import { useParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Download, FileText, Lock } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { ErrorNote } from '@/components/shell/ErrorNote';
import { MessageList } from '@/session/components/MessageList';
import { useSessionHistory } from '@/session/hooks/useSessionHistory';
import { TranscriptAccessContext, sharedTranscriptAccess } from '@/session/TranscriptAccess';
import {
  buildSharedFileDownloadUrl,
  getSharedSession,
  listSharedFiles,
  type SharedSession,
} from '@/api';

// Read-only conversation view reached through /share/:token. The token is the
// viewer credential; owner authentication is required only to create or revoke
// it. Chat rendering is reused without send or lifecycle controls.
export default function SharePage() {
  const { token = '' } = useParams();
  const access = useMemo(() => sharedTranscriptAccess(token), [token]);
  return (
    <TranscriptAccessContext.Provider value={access}>
      <ArtifactNavigationProvider readOnlyTranscript><SharedConversation key={token} token={token} /></ArtifactNavigationProvider>
    </TranscriptAccessContext.Provider>
  );
}

function SharedConversation({ token }: { token: string }) {
  const { t } = useTranslation();
  const history = useSessionHistory(token);
  const sessionQuery = useQuery<SharedSession>({
    queryKey: ['shared-session', token],
    queryFn: () => getSharedSession(token),
    retry: false,
  });
  const session = sessionQuery.data ?? null;
  const loading = sessionQuery.isPending;
  const error = sessionQuery.error ? (sessionQuery.error as Error).message : '';
  const sharedFiles = useQuery({
    queryKey: ['shared-files', token],
    queryFn: () => listSharedFiles(token),
    enabled: Boolean(session?.share_allow_download),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const files = sharedFiles.data?.entries.filter((file) => file.kind === 'file') ?? [];

  const messages = history.messages;

  const title = useMemo(
    () => String(session?.title || '').trim() || t('misc:share.title_fallback'),
    [session, t],
  );

  if (loading || (!history.loadedOnce && history.loading)) {
    return (
      <div className="flex h-dvh items-center justify-center pt-[max(1rem,env(safe-area-inset-top))] pb-[max(1rem,env(safe-area-inset-bottom))] pl-[max(1rem,env(safe-area-inset-left))] pr-[max(1rem,env(safe-area-inset-right))] text-sm text-muted-foreground">
        {t('common:loading')}
      </div>
    );
  }
  if (error || history.error || !session) {
    return (
      <div className="flex h-dvh flex-col items-center justify-center gap-3 pt-[max(1.5rem,env(safe-area-inset-top))] pb-[max(1.5rem,env(safe-area-inset-bottom))] pl-[max(1.5rem,env(safe-area-inset-left))] pr-[max(1.5rem,env(safe-area-inset-right))] text-center">
        <Lock className="size-8 text-muted-foreground" />
        <div className="text-base font-medium">{t('misc:share.cannot_open')}</div>
        <p className="max-w-sm break-words text-sm text-muted-foreground">
          {error || history.error || t('misc:share.link_invalid')}
        </p>
      </div>
    );
  }

  const downloadable = Boolean(session.share_allow_download);

  return (
    <div className="flex h-dvh flex-col bg-background text-foreground">
      <header className="flex shrink-0 items-center justify-between gap-3 border-b pt-[max(0.625rem,env(safe-area-inset-top))] pb-2.5 pl-[max(0.75rem,env(safe-area-inset-left))] pr-[max(0.75rem,env(safe-area-inset-right))] sm:gap-4 sm:py-3 sm:pl-[max(1.5rem,env(safe-area-inset-left))] sm:pr-[max(1.5rem,env(safe-area-inset-right))]">
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="t-h2-tight min-w-0 truncate text-15 tracking-[-0.01em]">{title}</h1>
            <span className="shrink-0 rounded bg-muted px-1.5 py-0.5 text-10 text-muted-foreground">{t('misc:share.readonly_badge')}</span>
          </div>
          <p className="truncate text-xs text-muted-foreground">{t('misc:share.readonly_notice')}</p>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <main className={downloadable ? 'flex min-h-0 min-w-0 flex-1 flex-col' : 'flex min-h-0 min-w-0 flex-1 flex-col pb-[env(safe-area-inset-bottom)]'}>
          {messages.length === 0 ? (
            <div className="px-4 py-20 text-center text-sm text-muted-foreground">{t('misc:share.no_messages')}</div>
          ) : (
            <MessageList
              messages={messages}
              firstItemIndex={100_000 - messages.length}
              hasMore={history.hasMore}
              loadingMore={history.loadingMore}
              loadMoreError={history.loadMoreError}
              scrollToBottomKey=""
              onLoadOlder={history.loadOlder}
            />
          )}
        </main>

        {downloadable && (
          <aside
            aria-label={t('common:files')}
            className="max-h-48 shrink-0 overflow-y-auto overscroll-contain border-t pt-4 pb-[max(1rem,env(safe-area-inset-bottom))] pl-[max(1rem,env(safe-area-inset-left))] pr-[max(1rem,env(safe-area-inset-right))] lg:max-h-none lg:w-72 lg:border-l lg:border-t-0 lg:p-4 lg:pb-[max(1rem,env(safe-area-inset-bottom))]"
          >
            <div className="mb-3 flex items-center gap-2 text-sm font-medium">
              <FileText className="size-4" />
              {t('common:files')}
            </div>
            {sharedFiles.error ? (
              <div className="space-y-3">
                <ErrorNote title={t('misc:share.files_failed')}>{sharedFiles.error.message}</ErrorNote>
                <Button variant="outline" size="sm" className="h-10 sm:h-7" disabled={sharedFiles.isFetching}
                  onClick={() => { void sharedFiles.refetch(); }}>
                  {t('common:retry')}
                </Button>
              </div>
            ) : sharedFiles.isFetching || !sharedFiles.data ? (
              <p role="status" className="text-sm text-muted-foreground">{t('misc:share.files_loading')}</p>
            ) : files.length === 0 ? (
              <p className="text-sm text-muted-foreground">{t('misc:share.no_files')}</p>
            ) : (
              <ul className="space-y-1">
                {files.map((f) => (
                  <li key={f.path}>
                    <a
                      href={buildSharedFileDownloadUrl(token, f.path)}
                      className="flex min-h-10 items-center justify-between gap-2 rounded-md px-2 py-2 text-xs hover:bg-muted lg:min-h-0 lg:py-1.5"
                    >
                      <span className="min-w-0 truncate">{f.name}</span>
                      <Download className="size-3.5 shrink-0 text-muted-foreground" />
                    </a>
                  </li>
                ))}
              </ul>
            )}
          </aside>
        )}
      </div>
    </div>
  );
}
