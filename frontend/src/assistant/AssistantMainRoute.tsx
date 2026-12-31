import { useEffect, useState } from 'react';
import { useNavigate, useParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import { AppTopbar, ErrorNote, PageShell } from '@/components/shell';
import { isModelAccountPromptError } from '@/components/model/modelAccountPrompt';
import { ASSISTANTS_RAIL_QUERY_KEY } from '@/lib/queryClient';
import { assistantOpensPanel } from '@/manage/assistantConfig';

import { getAssistant, listAssistants, openMainConversation } from './api';
import { useShowAssistantPanel } from './AssistantPanelHost';
import { useAssistantsAvailable } from './AssistantRail';

/**
 * Open the Assistant's native page when its runtime declares one, shown by
 * `AssistantPanelHost`. A runtime without a native page opens the platform main
 * conversation, where scheduled and proactive work reports. `/assistants`
 * opens the user's primary (or first) Assistant, or sends them to create one.
 */
export function AssistantMainRoute({ onOpened }: { onOpened: () => void }) {
  const { t } = useTranslation();
  const { assistantId: routeId = '' } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { available, unavailable } = useAssistantsAvailable();
  const rail = useQuery({
    queryKey: ASSISTANTS_RAIL_QUERY_KEY,
    queryFn: listAssistants,
    enabled: !routeId && available,
  });
  const picked = !routeId && rail.data?.length
    ? (rail.data.find((a) => a.primary) ?? rail.data[0])
    : undefined;
  const assistantId = routeId || picked?.assistant_id || '';
  const held = picked?.assistant_id === assistantId ? picked : undefined;
  const read = useQuery({
    queryKey: ['assistant', assistantId],
    queryFn: () => getAssistant(assistantId),
    enabled: Boolean(assistantId && !held),
  });
  const record = held ?? read.data;
  const opensPanel = record ? assistantOpensPanel(record) : undefined;
  const [error, setError] = useState('');
  const showPanel = useShowAssistantPanel();
  const panelRecord = routeId && opensPanel && record ? record : null;

  useEffect(() => {
    if (panelRecord) showPanel(panelRecord);
  }, [panelRecord, showPanel]);

  useEffect(() => {
    if (routeId) return;
    if (unavailable) {
      navigate('/agents', { replace: true });
      return;
    }
    if (available && Array.isArray(rail.data) && rail.data.length === 0) {
      navigate('/manage/assistants/new', { replace: true });
    }
  }, [available, navigate, rail.data, routeId, unavailable]);

  useEffect(() => {
    if (!routeId && opensPanel && assistantId) {
      navigate(`/assistants/${encodeURIComponent(assistantId)}`, { replace: true });
    }
  }, [assistantId, navigate, opensPanel, routeId]);

  useEffect(() => {
    if (!assistantId || opensPanel !== false) return undefined;
    let cancelled = false;
    setError('');
    openMainConversation(assistantId)
      .then((conversation) => {
        if (cancelled) return;
        void qc.invalidateQueries({ queryKey: ASSISTANTS_RAIL_QUERY_KEY });
        onOpened();
        navigate(`/sessions/${encodeURIComponent(conversation.session_id)}`, { replace: true });
      })
      .catch((cause: Error) => {
        if (!cancelled && !isModelAccountPromptError(cause)) setError(cause.message);
      });
    return () => { cancelled = true; };
  }, [assistantId, navigate, onOpened, opensPanel, qc]);

  if (panelRecord) {
    // The host shows the page, and keeps it loaded when the route moves on.
    return null;
  }

  const failure = error || (read.error as Error | undefined)?.message || '';
  return (
    <div className="flex h-full min-h-0 flex-col">
      <AppTopbar crumbs={[{ label: t('shell:tab_agents') }]} trailLabel={t('shell:breadcrumb_navigation')} />
      <PageShell measure="narrow">
        {failure ? (
          <ErrorNote title={t('shell:assistant_open_failed')}>{failure}</ErrorNote>
        ) : (
          <p className="text-sm text-muted-foreground" role="status">{t('common:loading')}</p>
        )}
      </PageShell>
    </div>
  );
}
