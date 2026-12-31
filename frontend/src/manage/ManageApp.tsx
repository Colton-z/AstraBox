import { lazy, Suspense, useEffect, useRef } from 'react';
import { Link, Outlet, useLocation } from '@/router/navigation';
import {
  Activity,
  ArrowLeft,
  Bot,
  Box,
  Boxes,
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
import { useQuery } from '@tanstack/react-query';
import { USER_CURRENT_QUERY_KEY } from '@/lib/queryClient';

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
} from '@/components/shell';
import { UserMenu } from '@/components/UserMenu';
import { adminNavigationSummary, getCurrentUser } from '@/api';
import { useAssistantsAvailable } from '@/assistant/AssistantRail';
import type { AdminIntegratedService, AdminNavigationSummary, UserInfo } from '@/types';
import { useAdminIntegrations } from '@/hooks/useAdminIntegrations';
import { useIsMobile } from '@/hooks/use-mobile';
import { useOptionalAuthProbe } from '@/hooks/useAuthProbe';
import { keepsLastRead } from '@/hooks/useKeepCurrent';

const AgentsListPage = lazy(() => import('./AgentsListPage'));
const AgentCategoriesPage = lazy(() => import('./AgentCategoriesPage'));
const AgentCreatePage = lazy(() => import('./AgentCreatePage'));
const DeploymentCreatePage = lazy(() => import('./DeploymentCreatePage'));
const AssistantCreatePage = lazy(() => import('./AssistantCreatePage'));
const AssistantDefaultsPage = lazy(() => import('./AssistantDefaultsPage'));
const EnvironmentPage = lazy(() => import('./EnvironmentPage'));
const RuntimeProfileCreatePage = lazy(() => import('./RuntimeProfileCreatePage'));
const AgentDetailPage = lazy(() => import('./AgentDetailPage'));
const DeploymentsListPage = lazy(() => import('./DeploymentsListPage'));
const DeploymentDetailPage = lazy(() => import('./DeploymentDetailPage'));
const AssistantsListPage = lazy(() => import('./AssistantsListPage'));
const AssistantDetailPage = lazy(() => import('./AssistantDetailPage'));
const SessionsListPage = lazy(() => import('./SessionsListPage'));
const SessionDetailPage = lazy(() => import('./SessionDetailPage'));
const AgentSessionsPage = lazy(() => import('./AgentSessionsPage'));
const RuntimeProfilesListPage = lazy(() => import('./RuntimeProfilesListPage'));
const RuntimeProfileDetailPage = lazy(() => import('./RuntimeProfileDetailPage'));
const CredentialsListPage = lazy(() => import('./CredentialsListPage'));
const CredentialVaultPage = lazy(() => import('./CredentialVaultPage'));
const ConnectorsPage = lazy(() => import('./ConnectorsPage'));
const SandboxesListPage = lazy(() => import('./SandboxesListPage'));
const SandboxDetailPage = lazy(() => import('./SandboxDetailPage'));
const SystemPage = lazy(() => import('./SystemPage'));
const ErrorsListPage = lazy(() => import('./ErrorsListPage'));
const LogsPage = lazy(() => import('./LogsPage'));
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
  const { unavailable: assistantsUnavailable } = useAssistantsAvailable();

  const summary = useQuery<AdminNavigationSummary>({
    queryKey: [MANAGE_NAV_SUMMARY_KEY],
    queryFn: adminNavigationSummary,
    enabled: isAdmin,
  });
  // Moving between pages is the reader's own gesture, and the counts they
  // land next to should be as current as the page they land on: a record
  // created on the page just left is otherwise not counted until reload.
  const revalidateSummary = summary.refetch;
  const countedAt = useRef(pathname);
  useEffect(() => {
    if (!isAdmin || countedAt.current === pathname) return;
    countedAt.current = pathname;
    void revalidateSummary();
  }, [isAdmin, pathname, revalidateSummary]);
  // An open list publishes the total from the same response that rendered its
  // rows. Inactive collections use one count-only summary instead of loading
  // three catalogs (and one otherwise unused Session row) on every shell mount.
  const agents = useQuery<ManageNavCount>({
    queryKey: [MANAGE_NAV_COUNT_KEYS.agents],
    queryFn: () => null,
    enabled: false,
    staleTime: Infinity,
  });
  const runtime_profiles = useQuery<ManageNavCount>({
    queryKey: [MANAGE_NAV_COUNT_KEYS.runtime_profiles],
    queryFn: () => null,
    enabled: false,
    staleTime: Infinity,
  });
  const sessions = useQuery<ManageNavCount>({
    queryKey: [MANAGE_NAV_COUNT_KEYS.sessions],
    queryFn: () => null,
    enabled: false,
    staleTime: Infinity,
  });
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
        <SidebarGroup key={group.titleKey} className="pl-[max(0.5rem,env(safe-area-inset-left))] md:pl-2">
          {/* `console-nav-section` is a stable selector for the three section
              labels. SidebarGroupLabel and `t-eyebrow` own their visual style;
              no private CSS rule should target this selector. */}
          <SidebarGroupLabel className="console-nav-section t-eyebrow h-7 px-2.5">
            {t(group.titleKey)}
          </SidebarGroupLabel>
          <SidebarGroupContent>
            <SidebarMenu className="gap-0.5">
              {group.items
                .filter((item) => (isAdmin || !item.adminOnly) && !(assistantsUnavailable && item.to === '/manage/assistants'))
                .map((item) => {
                const Icon = item.icon;
                const count = item.count ? counts[item.count] : undefined;
                const label = item.integrationName
                  ? `${item.integrationName} ${t(item.labelKey)}`
                  : t(item.labelKey);
                const content = (
                  <>
                    <Icon />
                    <span className="truncate">{label}</span>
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
                      render={(props) => item.external
                        ? <a {...(props as React.ComponentProps<"a">)} href={item.to} target="_blank" rel="noreferrer" />
                        : <Link {...(props as React.ComponentProps<"a">)} to={item.to} />}
                      isActive={!item.external && pathname.startsWith(item.match)}
                      tooltip={label}
                      className={`${RAIL_ROW_ACTIVE} min-h-10 md:min-h-8${count != null ? ' pr-8' : ''}`}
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
export function ManageSidebarFooter() {
  const auth = useOptionalAuthProbe();
  const probeUser = auth?.probe?.mode === 'signed-in' ? auth.probe.user : undefined;
  const fallbackUser: UserInfo | undefined = probeUser
    ? {
        user_id: probeUser.user_id,
        display_name: probeUser.display_name ?? null,
        email: probeUser.email ?? null,
        avatar_url: probeUser.avatar_url ?? null,
        roles: probeUser.roles ?? [],
        is_admin: probeUser.is_admin ?? Boolean(probeUser.roles?.includes('admin')),
        is_guest: false,
      }
    : undefined;
  const { data: userInfo } = useQuery<UserInfo>({
    queryKey: USER_CURRENT_QUERY_KEY,
    queryFn: getCurrentUser,
    placeholderData: fallbackUser,
  });
  return <UserMenu userInfo={userInfo ?? fallbackUser} />;
}

export function ManageShell({ children }: { children?: React.ReactNode }) {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const isMobile = useIsMobile();
  const current = NAV_GROUPS.flatMap((g) => g.items).find((item) =>
    pathname.startsWith(item.match),
  );
  const recordId = current
    ? decodeURIComponent(pathname.slice(current.match.length).replace(/^\//, '').split('/')[0] || '')
    : '';

  return (
    <RecordCrumbProvider>
      {(recordLabel) => {
        const crumbs = isMobile && recordId && current
          ? [
              { label: t(current.labelKey), to: current.to },
              { label: recordLabel ?? recordId },
            ]
          : [
              { label: t('manage:nav.console_eyebrow'), to: '/manage' },
              {
                label: current ? t(current.labelKey) : '',
                to: recordId && current ? current.to : undefined,
              },
              ...(recordId ? [{ label: recordLabel ?? recordId }] : []),
            ];
        return (
    <AppShell
      className="pb-[env(safe-area-inset-bottom)]"
      sidebarLabel={t('shell:primary_navigation')}
      skipLabel={t('shell:skip_to_content')}
      sidebarHeader={
        <div className="flex flex-col gap-4 pl-[env(safe-area-inset-left)] md:pl-0">
          <BrandBlock />
          <SidebarMenu className="gap-0.5">
            <SidebarMenuItem>
              <SidebarMenuButton
                data-testid="back-to-workspace"
                render={(props) => <Link {...(props as React.ComponentProps<"a">)} to="/" />}
                tooltip={t('shell:back_to_workspace')}
                className={`${RAIL_ROW_ACTIVE} min-h-10 md:min-h-8`}
              >
                <ArrowLeft />
                <span>{t('shell:back_to_workspace')}</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </div>
      }
      sidebarContent={<ManageSidebar />}
      sidebarFooter={<ManageSidebarFooter />}
      topbar={
        <AppTopbar
          trailLabel={t('shell:breadcrumb_navigation')}
          className="h-auto min-h-12 py-1 pt-[max(0.25rem,env(safe-area-inset-top))] pr-[max(0.75rem,env(safe-area-inset-right))] pl-[max(0.75rem,env(safe-area-inset-left))] sm:h-14 sm:min-h-14 sm:px-gutter sm:py-0 [&_a]:max-w-[38vw] [&_ol]:gap-1.5 sm:[&_a]:max-w-none sm:[&_ol]:gap-2"
          crumbs={crumbs}
        />
      }
    >
      {children}
    </AppShell>
        );
      }}
    </RecordCrumbProvider>
  );
}

export default function ManageApp() {
  return (
    <ManageShell>
      <Suspense fallback={<div className="flex h-full items-center justify-center p-8 text-sm text-muted-foreground" role="status">Loading…</div>}>
        <Outlet />
      </Suspense>
    </ManageShell>
  );
}
