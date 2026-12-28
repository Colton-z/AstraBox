import { useEffect, useRef } from 'react';
import { Routes, Route, Navigate, Link, useLocation } from 'react-router-dom';
import {
  Activity,
  Bot,
  Box,
  Boxes,
  CircleUserRound,
  Container,
  ExternalLink,
  Gauge,
  KeyRound,
  Network,
  Plug,
  ScrollText,
  Shapes,
  ShieldCheck,
  SlidersHorizontal,
  TriangleAlert,
  Users,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useTheme } from 'next-themes';
import useSWR from 'swr';

import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar';
import {
  AppShell,
  AppTopbar,
  BrandBlock,
  ErrorNote,
  RAIL_ROW_ACTIVE,
  SurfaceNav,
} from '@/components/shell';
import { UserMenu } from '@/components/UserMenu';
import { adminNavigationSummary } from '@/api';
import type { AdminIntegratedService, AdminNavigationSummary } from '@/types';
import { useAdminIntegrations } from '@/hooks/useAdminIntegrations';
import { keepsLastRead } from '@/hooks/useKeepCurrent';

import AgentsListPage from './AgentsListPage';
import AgentCategoriesPage from './AgentCategoriesPage';
import AgentCreatePage from './AgentCreatePage';
import DeploymentCreatePage from './DeploymentCreatePage';
import AssistantCreatePage from './AssistantCreatePage';
import AssistantDefaultsPage from './AssistantDefaultsPage';
import EnvironmentPage from './EnvironmentPage';
import RuntimeProfileCreatePage from './RuntimeProfileCreatePage';
import AgentDetailPage from './AgentDetailPage';
import DeploymentsListPage from './DeploymentsListPage';
import ApiKeysPage from './ApiKeysPage';
import McpTokensPage from './McpTokensPage';
import ModelAccountsPage from './ModelAccountsPage';
import DeploymentDetailPage from './DeploymentDetailPage';
import AssistantsListPage from './AssistantsListPage';
import AssistantDetailPage from './AssistantDetailPage';
import SessionsListPage from './SessionsListPage';
import SessionDetailPage from './SessionDetailPage';
import AgentSessionsPage from './AgentSessionsPage';
import RuntimeProfilesListPage from './RuntimeProfilesListPage';
import RuntimeProfileDetailPage from './RuntimeProfileDetailPage';
import CredentialsListPage from './CredentialsListPage';
import CredentialVaultPage from './CredentialVaultPage';
import ConnectorsPage from './ConnectorsPage';
import SandboxesListPage from './SandboxesListPage';
import SandboxDetailPage from './SandboxDetailPage';
import SystemPage from './SystemPage';
import ErrorsListPage from './ErrorsListPage';
import LogsPage from './LogsPage';
import { RecordCrumbProvider } from './console';
import {
  MANAGE_NAV_COUNT_KEYS,
  MANAGE_NAV_SUMMARY_KEY,
  type ManageNavCount,
} from './navCounts';

type NavCounts = { agents?: number; sessions?: number; runtime_profiles?: number };

/**
 * The rail, grouped by what the reader came to do.
 *
 * Ten items under one heading is a list, not a structure: an operator hunting
 * "why did that run fail" must scan the same ten as one authoring an agent.
 * Three core groups follow the order work actually moves — set it up, watch it
 * run, check the deployment itself. A fourth group appears only when the
 * backend says an integrated service has a browser management surface.
 *
 * The last group reads the running process rather than the database, which is
 * why it carries no counts: there is nothing stored to count. Sandboxes carry
 * none either — the backend pages its inventory, and one page's length is not
 * the total, so a number here would be a fabricated one.
 */
type NavItem = {
  to: string;
  labelKey: string;
  icon: LucideIcon;
  match: string;
  /** Opens a capability owned by an integrated service rather than a React route. */
  external?: boolean;
  /** Provider name supplied by the deployment capability contract. */
  integrationName?: string;
  /** Which quiet count to show, for the resources that have one to show. */
  count?: keyof NavCounts;
  /**
   * Shown only to platform administrators for instance-wide operations.
   */
  adminOnly?: boolean;
};

const NAV_GROUPS: { titleKey: string; items: NavItem[] }[] = [
  {
    titleKey: 'manage:nav.group_configure',
    items: [
      { to: '/manage/agents', labelKey: 'manage:nav.agents', icon: Bot, match: '/manage/agents', count: 'agents' as const },
      { to: '/manage/agent-categories', labelKey: 'manage:nav.agent_categories', icon: Shapes, match: '/manage/agent-categories', adminOnly: true },
      { to: '/manage/assistants', labelKey: 'manage:nav.assistants', icon: Users, match: '/manage/assistants' },
      { to: '/manage/assistant-defaults', labelKey: 'manage:nav.assistant_defaults', icon: SlidersHorizontal, match: '/manage/assistant-defaults', adminOnly: true },
      { to: '/manage/environment', labelKey: 'manage:nav.environment', icon: Boxes, match: '/manage/environment', adminOnly: true },
      { to: '/manage/runtime-profiles', labelKey: 'manage:nav.runtime_profiles', icon: Box, match: '/manage/runtime-profiles', count: 'runtime_profiles' as const, adminOnly: true },
      { to: '/manage/credentials', labelKey: 'manage:nav.credentials', icon: KeyRound, match: '/manage/credentials', adminOnly: true },
      { to: '/manage/connectors', labelKey: 'manage:nav.connectors', icon: Plug, match: '/manage/connectors', adminOnly: true },
      { to: '/manage/deployments', labelKey: 'manage:nav.deployments', icon: Boxes, match: '/manage/deployments' },
      { to: '/manage/api-keys', labelKey: 'manage:nav.api_keys', icon: KeyRound, match: '/manage/api-keys' },
      { to: '/manage/mcp-tokens', labelKey: 'manage:nav.mcp_tokens', icon: Plug, match: '/manage/mcp-tokens' },
      { to: '/manage/model-accounts', labelKey: 'manage:nav.model_accounts', icon: CircleUserRound, match: '/manage/model-accounts' },
    ],
  },
  {
    titleKey: 'manage:nav.group_operate',
    items: [
      { to: '/manage/sessions', labelKey: 'manage:nav.sessions', icon: Activity, match: '/manage/sessions', count: 'sessions' as const },
      { to: '/manage/sandboxes', labelKey: 'manage:nav.sandboxes', icon: Container, match: '/manage/sandboxes', adminOnly: true },
    ],
  },
  {
    titleKey: 'manage:nav.group_system',
    items: [
      { to: '/manage/system', labelKey: 'manage:nav.system', icon: Gauge, match: '/manage/system', adminOnly: true },
      { to: '/manage/errors', labelKey: 'manage:nav.errors', icon: TriangleAlert, match: '/manage/errors', adminOnly: true },
      { to: '/manage/logs', labelKey: 'manage:nav.logs', icon: ScrollText, match: '/manage/logs', adminOnly: true },
    ],
  },
];

const INTEGRATION_NAV: Record<AdminIntegratedService['category'], Pick<NavItem, 'labelKey' | 'icon'>> = {
  identity: { labelKey: 'manage:nav.integration_identity', icon: ShieldCheck },
  api_access: { labelKey: 'manage:nav.integration_api_access', icon: KeyRound },
  model_gateway: { labelKey: 'manage:nav.integration_model_gateway', icon: Network },
};

export function ManageSidebar() {
  const { pathname } = useLocation();
  const { t } = useTranslation();
  const { isAdmin, data: integrations, error: integrationsError } = useAdminIntegrations();

  const summary = useSWR<AdminNavigationSummary>(
    isAdmin ? MANAGE_NAV_SUMMARY_KEY : null,
    adminNavigationSummary,
  );
  // Moving between pages is the reader's own gesture, and the counts they
  // land next to should be as current as the page they land on: a record
  // created on the page just left is otherwise not counted until reload.
  const revalidateSummary = summary.mutate;
  const countedAt = useRef(pathname);
  useEffect(() => {
    if (!isAdmin || countedAt.current === pathname) return;
    countedAt.current = pathname;
    void revalidateSummary();
  }, [isAdmin, pathname, revalidateSummary]);
  // An open list publishes the total from the same response that rendered its
  // rows. Inactive collections use one count-only summary instead of loading
  // three catalogs (and one otherwise unused Session row) on every shell mount.
  const agents = useSWR<ManageNavCount>(MANAGE_NAV_COUNT_KEYS.agents, null);
  const runtime_profiles = useSWR<ManageNavCount>(MANAGE_NAV_COUNT_KEYS.runtime_profiles, null);
  const sessions = useSWR<ManageNavCount>(MANAGE_NAV_COUNT_KEYS.sessions, null);
  // SWR retains the last totals during failed background revalidation.
  const inactive = isAdmin ? summary.data : undefined;
  const counts: NavCounts = {
    agents: pathname === '/manage/agents'
      ? agents.error ? undefined : agents.data ?? undefined
      : inactive?.agents,
    runtime_profiles: pathname === '/manage/runtime-profiles'
      ? runtime_profiles.error ? undefined : runtime_profiles.data ?? undefined
      : inactive?.runtime_profiles,
    sessions: pathname === '/manage/sessions'
      ? sessions.error ? undefined : sessions.data ?? undefined
      : inactive?.sessions,
  };

  const integrationItems: NavItem[] = (integrations?.services ?? []).map((integration) => ({
    to: integration.admin_url,
    match: '',
    external: true,
    integrationName: integration.name,
    ...INTEGRATION_NAV[integration.category],
  }));
  const groups = integrationItems.length
    ? [
        ...NAV_GROUPS.slice(0, -1),
        { titleKey: 'manage:nav.group_integrations', items: integrationItems },
        NAV_GROUPS[NAV_GROUPS.length - 1],
      ]
    : NAV_GROUPS;

  return (
    <>
      {/* The shared sidebar group primitives keep section alignment,
          typography and row spacing consistent with the application rail.
          Reimplementing that chrome here would create a second styling source. */}
      {groups.map((group) => (
        <SidebarGroup key={group.titleKey}>
          {/* `console-nav-section` is a stable selector for the three section
              labels. SidebarGroupLabel and `t-eyebrow` own their visual style;
              no private CSS rule should target this selector. */}
          <SidebarGroupLabel className="console-nav-section t-eyebrow h-7 px-2.5">
            {t(group.titleKey)}
          </SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu className="gap-0.5">
              {group.items.filter((item) => isAdmin || !item.adminOnly).map((item) => {
                const Icon = item.icon;
                const count = item.count ? counts[item.count] : undefined;
                const label = item.integrationName
                  ? `${item.integrationName} ${t(item.labelKey)}`
                  : t(item.labelKey);
                const content = (
                  <>
                    <Icon />
                    <span>{label}</span>
                    {item.external ? (
                      <>
                        <ExternalLink className="ml-auto size-3 text-muted-foreground" />
                        <span className="sr-only">{t('manage:nav.opens_new_tab')}</span>
                      </>
                    ) : null}
                  </>
                );
                return (
                  <SidebarMenuItem key={item.to}>
                    <SidebarMenuButton
                      render={item.external
                        ? <a href={item.to} target="_blank" rel="noreferrer" />
                        : <Link to={item.to} />}
                      isActive={!item.external && pathname.startsWith(item.match)}
                      tooltip={label}
                      className={RAIL_ROW_ACTIVE}
                    >
                      {content}
                    </SidebarMenuButton>
                    {count != null && (
                      <SidebarMenuBadge className="tabular-nums">{count}</SidebarMenuBadge>
                    )}
                  </SidebarMenuItem>
                );
              })}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      ))}
      {integrationsError && !keepsLastRead(integrationsError, { background: true }, integrations !== undefined) ? (
        <ErrorNote className="mx-2.5 mb-2">
          {t('manage:nav.integrations_unavailable')}
        </ErrorNote>
      ) : null}
    </>
  );
}

/** The user menu, in the shell's footer slot. */
function ManageSidebarFooter() {
  const { theme, setTheme } = useTheme();

  return (
    // SurfaceNav owns application/console switching at the top of both shells.
    // The footer is reserved for UserMenu so peer navigation does not
    // masquerade as a breadcrumb or appear only at the bottom of the rail.
    <div className="flex items-center justify-end gap-2">
      <UserMenu compact theme={theme} setTheme={setTheme} />
    </div>
  );
}

export default function ManageApp() {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  // The console sits one level deeper than the app, so its trail carries two
  // segments. Derived from the same table the rail renders, so a new section
  // cannot appear in one and be missing from the other.
  const current = NAV_GROUPS.flatMap((g) => g.items).find((item) =>
    pathname.startsWith(item.match),
  );
  // A record's own page adds itself to the trail, from its first render (see
  // RecordCrumbProvider). The URL segment is the last resort, not the answer:
  // it is readable for a record keyed by name and a bare UUID for one keyed by
  // id, and a page that reaches this fallback is not naming its segment.
  const recordId = current
    ? decodeURIComponent(pathname.slice(current.match.length).replace(/^\//, '').split('/')[0] || '')
    : '';

  return (
    <RecordCrumbProvider>
      {(recordLabel) => (
    <AppShell
      sidebarLabel={t('shell:primary_navigation')}
      skipLabel={t('shell:skip_to_content')}
      sidebarHeader={
        <>
          <BrandBlock />
          <SurfaceNav />
        </>
      }
      sidebarContent={<ManageSidebar />}
      sidebarFooter={<ManageSidebarFooter />}
      topbar={
        <AppTopbar
          trailLabel={t('shell:breadcrumb_navigation')}
          crumbs={[
            { label: t('manage:nav.console_eyebrow'), to: '/manage' },
            {
              label: current ? t(current.labelKey) : '',
              to: recordId && current ? current.to : undefined,
            },
            ...(recordId ? [{ label: recordLabel ?? recordId }] : []),
          ]}
        />
      }
    >
        <Routes>
          <Route index element={<Navigate to="/manage/agents" replace />} />
          <Route path="agents" element={<AgentsListPage />} />
          <Route path="agents/new" element={<AgentCreatePage />} />
          <Route path="agents/:agentId/sessions" element={<AgentSessionsPage />} />
          <Route path="agents/:agentId" element={<AgentDetailPage />} />
          <Route path="agent-categories" element={<AgentCategoriesPage />} />
          <Route path="deployments" element={<DeploymentsListPage />} />
          <Route path="api-keys" element={<ApiKeysPage />} />
          <Route path="mcp-tokens" element={<McpTokensPage />} />
          <Route path="model-accounts" element={<ModelAccountsPage />} />
          <Route path="deployments/new" element={<DeploymentCreatePage />} />
          <Route path="deployments/:deploymentId" element={<DeploymentDetailPage />} />
          <Route path="assistants" element={<AssistantsListPage />} />
          <Route path="assistants/new" element={<AssistantCreatePage />} />
          <Route path="assistants/:assistantId" element={<AssistantDetailPage />} />
          <Route path="assistant-defaults" element={<AssistantDefaultsPage />} />
          <Route path="environment" element={<EnvironmentPage />} />
          <Route path="sessions" element={<SessionsListPage />} />
          <Route path="sessions/:sessionId" element={<SessionDetailPage />} />
          <Route path="sandboxes" element={<SandboxesListPage />} />
          <Route path="sandboxes/:sandboxId" element={<SandboxDetailPage />} />
          <Route path="runtime-profiles" element={<RuntimeProfilesListPage />} />
          <Route path="runtime-profiles/new" element={<RuntimeProfileCreatePage />} />
          <Route path="runtime-profiles/:name" element={<RuntimeProfileDetailPage />} />
          <Route path="credentials" element={<CredentialsListPage />} />
          <Route path="credentials/:vaultId" element={<CredentialVaultPage />} />
          <Route path="connectors" element={<ConnectorsPage />} />
          <Route path="system" element={<SystemPage />} />
          <Route path="errors" element={<ErrorsListPage />} />
          <Route path="logs" element={<LogsPage />} />
          <Route path="*" element={<Navigate to="/manage/agents" replace />} />
        </Routes>
    </AppShell>
      )}
    </RecordCrumbProvider>
  );
}
