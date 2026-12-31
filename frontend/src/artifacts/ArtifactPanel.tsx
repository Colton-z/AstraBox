import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Button } from '@/components/ui/button';
import { ErrorNote } from '@/components/shell/ErrorNote';
import { ConsoleLoadMore } from '@/manage/console';
import { artifactsApi } from './api';
import { ArtifactViewer } from './ArtifactViewer';
export function ArtifactPanel({
  sessionId,
  assistantId,
  selectedId,
  onSelect,
  refreshSignal,
  assistantConversation = false,
}: {
  sessionId: string;
  assistantId?: string | null;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  refreshSignal: number;
  assistantConversation?: boolean;
}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [moreError, setMoreError] = useState('');
  const [loadingMore, setLoadingMore] = useState(false);
  const queryKey = useMemo(
    () => ['session-artifacts', sessionId, assistantId] as const,
    [sessionId, assistantId],
  );
  const { data, error, refetch } = useQuery({
    queryKey,
    queryFn: () =>
      artifactsApi.list(
        assistantId ? { assistant_id: assistantId } : { session_id: sessionId },
      ),
    enabled: !(assistantConversation && !assistantId),
  });
  useEffect(() => {
    if (refreshSignal) void refetch();
  }, [refreshSignal, refetch]);
  if (assistantConversation && !assistantId)
    return (
      <div className="p-3">
        <ErrorNote>{t('misc:artifacts.assistant_identity_missing')}</ErrorNote>
      </div>
    );
  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden">
      {error && (
        <div className="p-3">
          <ErrorNote>{error.message}</ErrorNote>
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            {t('common:retry')}
          </Button>
        </div>
      )}
      {!data && !error && (
        <div className="p-4 text-sm text-muted-foreground" role="status">
          {t('common:loading')}
        </div>
      )}
      {data && !data.items.length && !selectedId && (
        <p className="p-4 text-sm text-muted-foreground">
          {t('misc:artifacts.empty_conversation')}
        </p>
      )}
      {data && data.items.length > 0 && (
        <div className="flex max-h-40 min-w-0 shrink-0 flex-col gap-1 overflow-auto border-b border-border p-2">
          {data.items.map((artifact) => (
            <Button
              key={artifact.artifact_id}
              variant="ghost"
              size="sm"
              className={`min-h-9 w-full min-w-0 justify-start sm:min-h-7 ${selectedId === artifact.artifact_id ? 'bg-astra-tint text-astra-fg' : ''}`}
              onClick={() => onSelect(artifact.artifact_id)}
            >
              <span className="truncate">{artifact.title}</span>
            </Button>
          ))}
          <ConsoleLoadMore
            hasMore={data.has_more}
            loading={loadingMore}
            error={moreError}
            onLoadMore={() => {
              setLoadingMore(true);
              const cursor = data.next_cursor!;
              void artifactsApi
                .list({
                  ...(assistantId
                    ? { assistant_id: assistantId }
                    : { session_id: sessionId }),
                  cursor,
                })
                .then((page) => {
                  qc.setQueryData<typeof data>(queryKey, (current) =>
                    current
                      ? { ...page, items: [...current.items, ...page.items] }
                      : page,
                  );
                  setMoreError('');
                })
                .catch((failure) => setMoreError((failure as Error).message))
                .finally(() => setLoadingMore(false));
            }}
          />
        </div>
      )}
      {selectedId && (
        <ArtifactViewer key={selectedId} target={{ id: selectedId }} />
      )}
      {data?.items.length && !selectedId ? (
        <p className="p-4 text-sm text-muted-foreground">
          {t('misc:artifacts.choose')}
        </p>
      ) : null}
    </div>
  );
}
