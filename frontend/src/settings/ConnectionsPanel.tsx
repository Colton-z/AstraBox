import { useCallback } from 'react';
import { useSearchParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Blocks, BookOpenText, Cpu, KeyRound, Plug } from 'lucide-react';

import { getCurrentUser } from '@/api';
import { USER_CURRENT_QUERY_KEY } from '@/lib/queryClient';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import type { UserInfo } from '@/types';
import { ApiKeysTab } from '@/connections/ApiKeysTab';
import { McpTab } from '@/connections/McpTab';
import { ModelsTab } from '@/connections/ModelsTab';
import { PluginsTab } from '@/connections/PluginsTab';
import { SkillsTab } from '@/connections/SkillsTab';

export const CONNECTIONS_TABS = ['models', 'mcp', 'skills', 'plugins', 'api-keys'] as const;
export type ConnectionsHubTab = (typeof CONNECTIONS_TABS)[number];

export function resolveConnectionsTab(
  requestedTab: string | null | undefined,
  connectedParam: string | null | undefined,
): ConnectionsHubTab {
  if (requestedTab && (CONNECTIONS_TABS as readonly string[]).includes(requestedTab)) {
    return requestedTab as ConnectionsHubTab;
  }
  // Returning from a work-app OAuth consent lands directly on MCP connections.
  if (connectedParam) return 'mcp';
  return 'models';
}

/**
 * Self-serve connections hub body (BYOK models, MCP apps & credentials, Skills,
 * and scoped API keys), without AppTopbar or PageShell so it embeds cleanly
 * inside the unified Settings modal and the legacy standalone ConnectionsPage.
 */
export function ConnectionsPanel({
  activeTab: controlledTab,
  onTabChange,
  compactHeading = false,
}: {
  activeTab?: string | null;
  onTabChange?: (next: ConnectionsHubTab) => void;
  compactHeading?: boolean;
}) {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const userQuery = useQuery<UserInfo>({
    queryKey: USER_CURRENT_QUERY_KEY,
    queryFn: getCurrentUser,
  });
  const isAdmin = userQuery.data?.is_admin === true;

  const activeTab = resolveConnectionsTab(
    controlledTab !== undefined ? controlledTab : params.get('tab'),
    params.get('connected'),
  );

  const handleTabChange = useCallback(
    (next: unknown) => {
      if (typeof next !== 'string' || !(CONNECTIONS_TABS as readonly string[]).includes(next)) return;
      const tab = next as ConnectionsHubTab;
      if (onTabChange) {
        onTabChange(tab);
        return;
      }
      setParams(
        (prev) => {
          const updated = new URLSearchParams(prev);
          updated.set('tab', tab);
          if (tab !== 'mcp') updated.delete('connected');
          return updated;
        },
        { replace: true },
      );
    },
    [onTabChange, setParams],
  );

  return (
    <div className="flex min-w-0 flex-1 flex-col gap-4">
      <div className="min-w-0 space-y-1">
        {compactHeading ? (
          <p className="t-copy-sm text-muted-foreground">{t('misc:connections.hub_intro')}</p>
        ) : (
          <>
            <h1 className="t-h1-tight text-2xl">{t('misc:connections.hub_title')}</h1>
            <p className="t-copy text-muted-foreground">{t('misc:connections.hub_intro')}</p>
          </>
        )}
      </div>

      <Tabs
        value={activeTab}
        onValueChange={handleTabChange}
        className="flex min-w-0 flex-1 flex-col gap-4"
      >
        <div className="min-w-0 max-w-full overflow-x-auto border-b border-border pb-px">
          <TabsList
            variant="line"
            className="h-auto w-max min-w-full justify-start gap-1 sm:w-auto sm:min-w-0"
            aria-label={t('misc:connections.hub_tabs_label')}
          >
            <TabsTrigger
              value="models"
              data-testid="tab-models"
              className="min-h-11 flex-none shrink-0 px-3 py-2 text-xs md:min-h-0 sm:text-sm"
            >
              <Cpu className="hidden size-4 sm:block" aria-hidden />
              {t('misc:connections.tabs.models')}
            </TabsTrigger>
            <TabsTrigger
              value="mcp"
              data-testid="tab-mcp"
              className="min-h-11 flex-none shrink-0 px-3 py-2 text-xs md:min-h-0 sm:text-sm"
            >
              <Plug className="hidden size-4 sm:block" aria-hidden />
              {t('misc:connections.tabs.mcp')}
            </TabsTrigger>
            <TabsTrigger
              value="skills"
              data-testid="tab-skills"
              className="min-h-11 flex-none shrink-0 px-3 py-2 text-xs md:min-h-0 sm:text-sm"
            >
              <BookOpenText className="hidden size-4 sm:block" aria-hidden />
              {t('misc:connections.tabs.skills')}
            </TabsTrigger>
            <TabsTrigger
              value="plugins"
              data-testid="tab-plugins"
              className="min-h-11 flex-none shrink-0 px-3 py-2 text-xs md:min-h-0 sm:text-sm"
            >
              <Blocks className="hidden size-4 sm:block" aria-hidden />
              {t('misc:connections.tabs.plugins')}
            </TabsTrigger>
            <TabsTrigger
              value="api-keys"
              data-testid="tab-api-keys"
              className="min-h-11 flex-none shrink-0 px-3 py-2 text-xs md:min-h-0 sm:text-sm"
            >
              <KeyRound className="hidden size-4 sm:block" aria-hidden />
              {t('misc:connections.tabs.api_keys')}
            </TabsTrigger>
          </TabsList>
        </div>

        <TabsContent value="models" className="min-w-0">
          <ModelsTab isAdmin={isAdmin} />
        </TabsContent>
        <TabsContent value="mcp" className="min-w-0">
          <McpTab />
        </TabsContent>
        <TabsContent value="skills" className="min-w-0">
          <SkillsTab />
        </TabsContent>
        <TabsContent value="plugins" className="min-w-0">
          <PluginsTab />
        </TabsContent>
        <TabsContent value="api-keys" className="min-w-0">
          <ApiKeysTab isAdmin={isAdmin} />
        </TabsContent>
      </Tabs>
    </div>
  );
}
