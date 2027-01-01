import { skillSourceLabel } from '@/types';
import { Link } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';

import { EmptyState } from '@/components/shell';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Badge } from '@/components/ui/badge';
import { listAssistantConnectors, listConnectors } from '../api';
import { useExtensionProvider } from '@/hooks/useExtensionProvider';

import { getAssistant } from './api';

function Names({ label, names }: { label: string; names: string[] }) {
  if (names.length === 0) return null;
  return (
    <div className="flex w-full min-w-0 flex-col items-center gap-1.5">
      <span className="t-eyebrow text-muted-foreground">{label}</span>
      <ul className="flex w-full flex-wrap justify-center gap-1.5">
        {names.map((name) => (
          <li key={name} className="max-w-full">
            <Badge variant="secondary" className="h-auto max-w-full py-0.5 text-center font-normal break-all whitespace-normal">
              {name}
            </Badge>
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * An Assistant's main conversation before its first message.
 *
 * What it can work with is whatever this deployment and its owner set up, so
 * that is what the page lists, read from the Assistant and the connector
 * catalog: the apps connected for it, the ones the owner could connect, and
 * the Skills and tools it has, its own and inherited. Nothing here suggests
 * an app the deployment does not offer, nor a Skill the defaults select from
 * an extension catalog the deployment does not run.
 */
export function AssistantWelcome({ assistantId }: { assistantId: string }) {
  const { t } = useTranslation();
  const assistant = useQuery({
    queryKey: ['assistant', assistantId],
    queryFn: () => getAssistant(assistantId),
  });
  const connectors = useQuery({
    queryKey: ['connectors'],
    queryFn: listConnectors,
  });
  const enabled = useQuery({
    queryKey: ['assistant-connectors', assistantId],
    queryFn: () => listAssistantConnectors(assistantId),
  });
  const extensionProvider = useExtensionProvider();

  const record = assistant.data;
  const on = new Set(enabled.data ?? []);
  const catalog = connectors.data ?? [];
  const connected = catalog
    .filter((c) => c.status === 'connected' && on.has(c.connector_id))
    .map((c) => c.name);
  const connectable = catalog
    .filter((c) => c.available && c.status !== 'connected')
    .map((c) => c.name);
  const unique = (names: string[]) => Array.from(new Set(names));
  const skills = unique([
    ...(record?.inherited?.skills ?? []).map(skillSourceLabel),
    // Undefined until read, null without a catalog: listed only once a catalog is known to run.
    ...(extensionProvider.provider ? record?.inherited?.catalog_skills ?? [] : []).map(skillSourceLabel),
    ...(record?.skills ?? []).map(skillSourceLabel),
  ]);
  const tools = unique([
    ...(record?.inherited?.mcp_servers ?? []),
    ...Object.keys(record?.mcp_servers ?? {}),
  ]);
  const error = (
    assistant.error ?? connectors.error ?? enabled.error ?? extensionProvider.error
  ) as Error | undefined;
  const name = record?.display_name ?? '';

  return (
    <div className="relative min-h-0 flex-1 overflow-y-auto pb-[env(safe-area-inset-bottom)]" role="log" data-testid="assistant-welcome">
      <EmptyState
        icon={(
          <Avatar className="size-8">
            <AvatarFallback className="font-semibold">
              {Array.from(name.trim())[0]?.toUpperCase() ?? ''}
            </AvatarFallback>
          </Avatar>
        )}
        title={name || t('common:loading')}
        hint={error ? error.message : t('chat:assistant_welcome.hint')}
        action={(
          <div className="flex flex-col gap-4">
            <Names label={t('chat:assistant_welcome.connected')} names={connected} />
            <Names label={t('chat:assistant_welcome.skills')} names={skills} />
            <Names label={t('chat:assistant_welcome.tools')} names={tools} />
            {connectable.length > 0 && (
              <div className="flex flex-col items-center gap-1.5">
                <Names label={t('chat:assistant_welcome.connectable')} names={connectable} />
                <Link to="/connections" className="text-13 text-primary underline-offset-4 hover:underline">
                  {t('chat:assistant_welcome.open_connections')}
                </Link>
              </div>
            )}
          </div>
        )}
      >
        <div className="bg-starfield pointer-events-none absolute inset-0 opacity-50" aria-hidden />
      </EmptyState>
    </div>
  );
}
