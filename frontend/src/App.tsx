import { createContext, lazy, Suspense, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, Outlet, useNavigate, useLocation, useSearchParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import i18n from '@/i18n';
import type { TFunction } from 'i18next';
import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query';
import { USER_CURRENT_QUERY_KEY } from '@/lib/queryClient';
import { keepsLastRead } from './hooks/useKeepCurrent';
import { useAutoLoadMore } from './hooks/useAutoLoadMore';
import { Archive, Bell, Bot, Check, Hammer, LoaderCircle, MoreHorizontal, Pencil } from 'lucide-react';
import { toast } from 'sonner';

import {
  archiveSession,
  getCurrentUser,
  listSessionsPage,
  renameSession,
} from './api';
import type {
  SessionListPage,
  SessionRecord,
  UserInfo,
} from './types';

import {
  sessionOperationalStatusLabel,
  isTransparentlyRecoverableAgentSession,
} from './utils/format';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar';
import { AppShell, AppTopbar, BrandBlock, ErrorNote, PageShell, RAIL_ROW_ACTIVE, SurfaceNav, TruncatingRow } from '@/components/shell';
import { AgentHome } from './components/AgentHome';
import { StatusPill, toneForSession } from './components/AstraConsole';
import { SessionTitleInput } from './session/components/SessionTitleInput';
import { AssistantRail } from './assistant/AssistantRail';
import { AssistantPanelHost } from './assistant/AssistantPanelHost';
import { UserMenu } from './components/UserMenu';
import { cn } from '@/lib/utils';
import { isUnread, useNotificationPermission, useReplyNotifications } from '@/lib/replyNotifications';

const ArtifactGallery = lazy(() => import('./artifacts/ArtifactPages').then((m) => ({ default: m.ArtifactGallery })));
const ArtifactPage = lazy(() => import('./artifacts/ArtifactPages').then((m) => ({ default: m.ArtifactPage })));
const AgentPage = lazy(() => import('./components/AgentPage').then((m) => ({ default: m.AgentPage })));
const SessionPage = lazy(() => import('./session/SessionPage').then((m) => ({ default: m.SessionPage })));
const AssistantMainRoute = lazy(() => import('./assistant/AssistantMainRoute').then((m) => ({ default: m.AssistantMainRoute })));

export type WorkspaceShellContextValue = {
  refreshOverview: () => Promise<void>;
  onAgentConversationCreated: (sessionId: string) => void;
  knownSessionCount: number | null;
};

const WorkspaceShellContext = createContext<WorkspaceShellContextValue>({
  refreshOverview: async () => {},
  onAgentConversationCreated: () => {},
  knownSessionCount: null,
});

export function useWorkspaceShellContext(): WorkspaceShellContextValue {
  return useContext(WorkspaceShellContext);
}

type ArchivePhase = 'pending' | 'success';

const ARCHIVE_EXIT_ANIMATION_MS = 260;
const RAIL_REFRESH_INTERVAL_MS = 10_000;

function waitForArchiveExitAnimation(): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ARCHIVE_EXIT_ANIMATION_MS);
  });
}

function sourceIcon(s: SessionRecord) {
  if (s.source_type === 'agent' || s.agent_id) return Bot;
  return Hammer;
}

// An untitled conversation is named the way its own header names it.
function sessionDisplayName(s: SessionRecord): string {
  return s.title || i18n.t('chat:page.session_title_fallback', { id: s.session_id.slice(0, 8) });
}

// A conversation of a deleted Agent takes no further message, so its row reads
// terminated, as its header does (session/sessionRunStatus.ts).
function sessionAgentIsGone(s: SessionRecord): boolean {
  return s.agent_state === 'DELETING' || s.agent_state === 'DELETED';
}

function sessionStatusLabel(s: SessionRecord, t: TFunction): string {
  if (sessionAgentIsGone(s)) return t('chat:status.terminated');
  // Keep the conversation list consistent with the detail header: a per-session
  // agent_chat whose sandbox is gone but re-borrows on the next message reads ready,
  // not hibernating / recovery required (see isTransparentlyRecoverableAgentSession).
  if (isTransparentlyRecoverableAgentSession(s)) return t('shell:status_ready');
  return sessionOperationalStatusLabel(s);
}

// An ended conversation asks nothing of its owner, and the name of the Agent it
// ran is what its row is still read for, so it is marked by a dot whose label
// is its accessible name and tooltip, not by a word that takes the name's width.
function sessionHasEnded(s: SessionRecord): boolean {
  return sessionAgentIsGone(s) || s.state === 'TERMINATED' || s.state === 'DELETED';
}

// Ready is what nearly every row is; only a row that departs from it is marked
// (docs/frontend-design.md §2), so the line's width goes to the Agent's name.
function sessionIsPlainlyReady(s: SessionRecord): boolean {
  return isTransparentlyRecoverableAgentSession(s) || s.state === 'READY';
}

function formatShortTime(iso: string | null | undefined, t: TFunction): string {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    const now = new Date();
    const diffMs = now.getTime() - d.getTime();
    const diffMin = Math.floor(diffMs / 60000);
    if (diffMin < 1) return t('shell:time_just_now');
    if (diffMin < 60) return t('shell:time_minutes_ago', { count: diffMin });
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return t('shell:time_hours_ago', { count: diffHr });
    const diffDay = Math.floor(diffHr / 24);
    if (diffDay < 7) return t('shell:time_days_ago', { count: diffDay });
    return d.toLocaleDateString(undefined, { month: 'numeric', day: 'numeric' });
  } catch {
    return '';
  }
}

export function WorkspaceShell({
  children,
  renderOutlet = false,
}: {
  children?: React.ReactNode | ((ctx: {
    refreshOverview: () => Promise<void>;
    onAgentConversationCreated: (sessionId: string) => void;
    knownSessionCount: number | null;
  }) => React.ReactNode);
  renderOutlet?: boolean;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();

  const qc = useQueryClient();
  const sessionsQuery = useInfiniteQuery<SessionListPage, Error, InfiniteData<SessionListPage>, readonly ['sessions'], string | null>({
    queryKey: ['sessions'] as const,
    initialPageParam: null,
    queryFn: ({ pageParam }) => listSessionsPage(pageParam),
    getNextPageParam: (previousPage) => (previousPage.has_more ? (previousPage.next_cursor ?? undefined) : undefined),
    // Conversations are created, run and archived by channels, schedules and
    // other devices as well as by this tab, so the rail follows them. It
    // follows them in a hidden tab too: that is when a reply the owner did
    // not wait for has to reach them as a notification.
    refetchInterval: RAIL_REFRESH_INTERVAL_MS,
    refetchIntervalInBackground: true,
  });
  const sessionPages = sessionsQuery.data?.pages ?? [];
  const sessionsError = sessionsQuery.error ?? undefined;
  const sessionsLoading = sessionsQuery.isLoading;
  const hasMoreSessions = Boolean(sessionsQuery.hasNextPage);
  const loadingMoreSessions = sessionsQuery.isFetchingNextPage;
  const refetchSessions = sessionsQuery.refetch;
  const fetchNextSessionsPage = sessionsQuery.fetchNextPage;
  const userQuery = useQuery<UserInfo>({
    queryKey: USER_CURRENT_QUERY_KEY,
    queryFn: getCurrentUser,
  });
  const userInfo = userQuery.data;
  const userInfoError = userQuery.error ?? undefined;

  useEffect(() => {
    const handleProfileUpdated = () => {
      void qc.invalidateQueries({ queryKey: USER_CURRENT_QUERY_KEY });
    };
    window.addEventListener('astrabox:profile-updated', handleProfileUpdated);
    return () => {
      window.removeEventListener('astrabox:profile-updated', handleProfileUpdated);
    };
  }, [qc]);

  const routeLoading = false;
  const [archivePhases, setArchivePhases] = useState<Record<string, ArchivePhase>>({});
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null);
  const [actionError, setActionError] = useState('');
  const sessions = useMemo(
    () => sessionPages.flatMap((page) => page.sessions),
    [sessionPages],
  );
  // An Assistant's conversations belong to its row in the Assistants
  // section: the main one is the row itself and the earlier ones open under
  // it, so this list holds Agent conversations only.
  const railSessions = useMemo(
    () => sessions.filter((s) => s.session_kind !== 'assistant_chat'),
    [sessions],
  );
  const sessionsReady = !sessionsLoading
    && !sessionsError
    && sessionPages.length > 0
    && !(sessions.length === 0 && hasMoreSessions);
  const knownSessionCount = sessionsReady ? sessions.length : null;
  const activeSessionId = location.pathname.startsWith('/sessions/')
    ? decodeURIComponent(location.pathname.slice('/sessions/'.length).split('/')[0] ?? '')
    : null;
  const notifications = useNotificationPermission();
  const openSession = useCallback((sessionId: string) => navigate(`/sessions/${sessionId}`), [navigate]);
  useReplyNotifications(sessions, activeSessionId, {
    title: sessionDisplayName,
    body: t('shell:new_reply'),
    open: openSession,
  });
  const error = useMemo(() => {
    if (actionError) return actionError;
    const railError = keepsLastRead(sessionsError, { background: true }, sessionPages.length > 0)
      ? null : sessionsError;
    const identityError = keepsLastRead(userInfoError, { background: true }, userInfo !== undefined)
      ? null : userInfoError;
    const readError = railError ?? identityError;
    return readError ? (readError as Error).message : '';
  }, [actionError, sessionPages, sessionsError, userInfo, userInfoError]);


  // The rail's periodic refresh re-reads every page it holds, so a failed page
  // is retried there rather than by the sentinel.
  const loadMoreSessionsRef = useAutoLoadMore<HTMLDivElement>(
    hasMoreSessions && !sessionsLoading && !loadingMoreSessions && !sessionsError,
    () => { void fetchNextSessionsPage(); },
  );

  const refreshOverview = useCallback(async () => {
    await Promise.allSettled([refetchSessions()]);
  }, [refetchSessions]);

  const onAgentConversationCreated = (sessionId: string) => {
    void refreshOverview();
    navigate(`/sessions/${sessionId}`);
  };

  const stopRenaming = () => {
    setRenamingSessionId(null);
  };

  // The row shows the new title at once; the list's next read is the server's
  // answer, so a refused title goes back to the stored one.
  const rename = async (sessionId: string, title: string) => {
    stopRenaming();
    qc.setQueryData<InfiniteData<SessionListPage>>(['sessions'], (current) => {
      if (!current) return current;
      return {
        ...current,
        pages: current.pages.map((page) => ({
          ...page,
          sessions: page.sessions.map((item) => (item.session_id === sessionId ? { ...item, title } : item)),
        })),
      };
    });
    try {
      await renameSession(sessionId, title);
    } catch (err) {
      toast.error(t('shell:session_rename_failed'), { description: (err as Error).message });
    }
    void qc.invalidateQueries({ queryKey: ['sessions'] });
  };

  const archive = async (session: SessionRecord) => {
    const sessionId = session.session_id;
    if (archivePhases[sessionId]) return;
    setArchivePhases((current) => ({ ...current, [sessionId]: 'pending' }));
    setActionError('');
    try {
      await archiveSession(sessionId);
      setArchivePhases((current) => ({ ...current, [sessionId]: 'success' }));
      if (location.pathname === `/sessions/${sessionId}`) {
        navigate('/');
      }
      await waitForArchiveExitAnimation();
      qc.setQueryData<InfiniteData<SessionListPage>>(['sessions'], (current) => {
        if (!current) return current;
        return {
          ...current,
          pages: current.pages.map((page) => ({
            ...page,
            sessions: page.sessions.filter((item) => item.session_id !== sessionId),
          })),
        };
      });
      void qc.invalidateQueries({ queryKey: ['sessions'] });
    } catch (err) {
      setActionError((err as Error).message);
    } finally {
      setArchivePhases((current) => {
        const next = { ...current };
        delete next[sessionId];
        return next;
      });
    }
  };

  // The session view carries its own header, so it takes no top bar. Keeping
  // that decision here rather than inside the bar is what lets AppShell treat
  // the bar as a slot instead of a special case.
  const isSession = location.pathname.startsWith('/sessions/');
  const crumb = t('shell:tab_agents');

  return (
    <AppShell
      sidebarLabel={t('shell:primary_navigation')}
      skipLabel={t('shell:skip_to_content')}
      mobileCloseLabel={t('common:close')}
      sidebarHeader={
        <>
          <BrandBlock />
          <SurfaceNav />
        </>
      }
      sidebarContent={
        <>
        <AssistantRail sessions={sessions} activeSessionId={activeSessionId} />
        <SidebarGroup data-testid="sessions-page">
            <SidebarGroupLabel className="t-eyebrow h-auto min-h-10 px-2.5 md:h-7 md:min-h-0">
              {t('shell:sessions_group')}
              {/* No count until one is known. A deep link into a conversation
                  renders its transcript while this list is still in flight, and
                  a badge reading 0 beside a loading row asserts an answer the
                  page does not have — next to a session the reader is looking
                  at. */}
              {!sessionsLoading && (
                <SidebarMenuBadge className="top-4.5 right-4 tabular-nums md:top-3 md:right-3">{railSessions.length}</SidebarMenuBadge>
              )}
              {notifications.permission === 'default' && (
                <Tooltip>
                  <TooltipTrigger
                    render={(props) => (
                      <button
                        {...props}
                        type="button"
                        className={cn(
                          "ml-auto mr-9 flex size-9 items-center justify-center rounded p-0.5 text-sidebar-foreground/55 hover:text-sidebar-foreground md:mr-6 md:size-auto",
                          props.className,
                        )}
                        aria-label={t('shell:notifications_enable')}
                        onClick={(event) => {
                          notifications.request();
                          props.onClick?.(event);
                        }}
                      />
                    )}
                  >
                    <Bell className="size-3.5" />
                  </TooltipTrigger>
                  <TooltipContent>{t('shell:notifications_enable')}</TooltipContent>
                </Tooltip>
              )}
            </SidebarGroupLabel>
            <SidebarGroupContent>
              {/* A rounded fill needs room to read as its own object: at gap-0
                  each row's bottom edge is the next row's top edge, so two
                  filled rows merge into one shape with pinched corners. */}
              <SidebarMenu className="gap-0.5" data-testid="sessions-table">
                {railSessions.map((s) => {
                  const Icon = sourceIcon(s);
                  const isActive = location.pathname === `/sessions/${s.session_id}`;
                  const unread = !isActive && isUnread(s);
                  const archivePhase = archivePhases[s.session_id];
                  const ArchiveStateIcon = archivePhase === 'pending' ? LoaderCircle : Check;
                  const actionLabel = archivePhase === 'pending'
                    ? t('shell:session_archiving')
                    : archivePhase === 'success'
                      ? t('shell:session_archived')
                      : t('shell:session_more_actions');
                  const renaming = renamingSessionId === s.session_id;
                  return (
                    <SidebarMenuItem
                      key={s.session_id}
                      data-testid="session-row"
                      data-session-id={s.session_id}
                      data-unread={unread || undefined}
                      className={cn(
                        'max-h-16 overflow-hidden transition-[max-height,opacity,transform] duration-200 ease-out',
                        archivePhase === 'success' && 'max-h-0 -translate-x-1 opacity-0',
                      )}
                    >
                      {/* The field takes the link's place: inside a link, every
                          click on the text being edited would open the
                          conversation. */}
                      {renaming ? (
                        <div className="flex items-center gap-2 p-1.5">
                          <Icon className="size-4 shrink-0 text-sidebar-foreground/55" />
                          <SessionTitleInput
                            title={sessionDisplayName(s)}
                            onSubmit={(title) => { void rename(s.session_id, title); }}
                            onCancel={stopRenaming}
                          />
                        </div>
                      ) : (
                      /* Selected reads the same here as in every other rail —
                         RAIL_ROW_ACTIVE owns that, and owns why. */
                      <SidebarMenuButton
                        render={(props) => <Link {...(props as React.ComponentProps<"a">)} to={`/sessions/${s.session_id}`} />}
                        isActive={isActive}
                        tooltip={sessionDisplayName(s)}
                        aria-label={sessionDisplayName(s)}
                        className={cn(
                          // Two lines and a top-aligned icon is the only thing
                          // this row needs that a one-line rail row does not.
                          // Both insets come from the kit — the right one from
                          // `group-has-data-[sidebar=menu-action]` — because a
                          // hand-set `pl-3` puts this rail's rows 4px off the
                          // console's.
                          'h-auto items-start py-2 transition-colors duration-150 group-has-data-[sidebar=menu-action]/menu-item:pr-11 md:group-has-data-[sidebar=menu-action]/menu-item:pr-8 group-data-[collapsible=icon]:items-center',
                          RAIL_ROW_ACTIVE,
                        )}
                      >
                        <Icon className="mt-0.5 size-4 shrink-0 text-sidebar-foreground/55 group-data-[collapsible=icon]:mt-0" />
                        {/*
                          The explicit track is load-bearing. Without it the
                          grid's implicit track takes its minimum from its
                          content, and the meta line below — whose badge does
                          not wrap — pushes it to 227px inside a 159px button.
                          The title then solves its truncation against 227px
                          and paints the ellipsis 68px outside the visible
                          area, so a long status silently cuts the title while a
                          short one truncates it properly.
                        */}
                        <span className="grid min-w-0 flex-1 grid-cols-[minmax(0,1fr)] gap-1 text-left leading-tight group-data-[collapsible=icon]:hidden">
                          <span className="flex min-w-0 items-center gap-1.5">
                            {unread && (
                              <span
                                className="size-1.5 shrink-0 rounded-full bg-primary"
                                role="img"
                                aria-label={t('shell:unread')}
                              />
                            )}
                            <span className={cn('truncate text-13', unread ? 'font-semibold' : 'font-medium')}>
                              {sessionDisplayName(s)}
                            </span>
                          </span>
                          {/*
                            A generated title says what was asked, not which
                            Agent answered, so this line names the Agent. A
                            status that asks for attention comes first and
                            matters more while it lasts, so the name gives way
                            before it does; the time keeps its width. A conversation of
                            no Agent shows its id instead, in mono because it is
                            what a reader pastes into a log query.
                          */}
                          {/* The time is not mono: mono on a relative time is
                              the "this is data" reading docs/frontend-design.md
                              §6 rules out, and tabular-nums is what lines
                              digits up. */}
                          {/* On the selected row the name and time sit on the
                              astra tint, where the muted grey measures 4.46:1;
                              they take the row's astra text step, as every
                              label on that tint does (styles.css, --astra-fg). */}
                          <TruncatingRow
                            className="gap-1.5"
                            trail={
                              <span className="text-10 tabular-nums text-muted-foreground in-data-active:text-astra-fg">
                                {formatShortTime(s.last_user_activity_at || s.created_at, t)}
                              </span>
                            }
                          >
                            <span className="flex min-w-0 items-center gap-1.5">
                              {sessionHasEnded(s) ? (
                                <span
                                  className="size-1.5 shrink-0 rounded-full bg-muted-foreground"
                                  role="img"
                                  aria-label={sessionStatusLabel(s, t)}
                                  title={sessionStatusLabel(s, t)}
                                />
                              ) : !sessionIsPlainlyReady(s) && (
                                // Not shrunk alongside the name: a proportional share of
                                // the shortfall, however small, ellipsises a short label.
                                <StatusPill tone={toneForSession(s)} state={s.state} truncate className="max-w-full shrink-0">
                                  {sessionStatusLabel(s, t)}
                                </StatusPill>
                              )}
                              {s.agent_name ? (
                                <span data-testid="session-row-agent" className="min-w-0 truncate text-10 text-muted-foreground in-data-active:text-astra-fg">
                                  {s.agent_name}
                                </span>
                              ) : (
                                <span className="t-mono min-w-0 truncate text-10 text-muted-foreground in-data-active:text-astra-fg">
                                  {s.session_id.slice(0, 8)}
                                </span>
                              )}
                            </span>
                          </TruncatingRow>
                        </span>
                      </SidebarMenuButton>
                      )}
                      {/* Kept mounted while the field is open, so the menu that
                          closed to open it still has the trigger it belongs to. */}
                      <DropdownMenu>
                        <DropdownMenuTrigger
                          disabled={Boolean(archivePhase)}
                          render={(props) => (
                            <SidebarMenuAction
                              {...(props as React.ComponentProps<typeof SidebarMenuAction>)}
                              showOnHover
                              aria-label={actionLabel}
                              className={cn(
                                'right-0.5 top-1/2 size-10 -translate-y-1/2 rounded-md bg-transparent text-sidebar-foreground/65 opacity-100 shadow-none transition-[opacity,transform,background-color,color] duration-150 ease-out hover:bg-sidebar-accent hover:text-sidebar-accent-foreground hover:shadow-none disabled:pointer-events-none disabled:opacity-100 md:right-1.5 md:size-6 md:text-sidebar-foreground/45 md:opacity-0 peer-data-[size=default]/menu-button:top-1/2 peer-data-[size=lg]/menu-button:top-1/2 peer-data-[size=sm]/menu-button:top-1/2',
                                archivePhase === 'pending' && 'opacity-100 text-muted-foreground',
                                archivePhase === 'success' && 'bg-transparent text-sidebar-accent-foreground opacity-100',
                                renaming && 'hidden',
                                props.className,
                              )}
                            />
                          )}
                        >
                          {archivePhase
                            ? <ArchiveStateIcon className={cn('size-3.5', archivePhase === 'pending' && 'animate-spin')} />
                            : <MoreHorizontal className="size-3.5" />}
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end" finalFocus={renaming ? 'none' : 'trigger'}>
                          <DropdownMenuItem
                            onSelect={() => {
                              setRenamingSessionId(s.session_id);
                            }}
                          >
                            <Pencil />
                            {t('shell:session_rename')}
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => { void archive(s); }}>
                            <Archive />
                            {t('shell:session_archive')}
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </SidebarMenuItem>
                  );
                })}
                {hasMoreSessions && (
                  <div
                    ref={loadMoreSessionsRef}
                    data-testid="sessions-load-more"
                    className="flex h-8 items-center justify-center px-2 text-xs text-muted-foreground"
                  >
                    {loadingMoreSessions && (
                      <span role="status" className="flex items-center gap-1.5 group-data-[collapsible=icon]:hidden">
                        <LoaderCircle className="size-3.5 animate-spin" />
                        {t('common:loading')}
                      </span>
                    )}
                  </div>
                )}
                {railSessions.length === 0 && !sessionsError && (
                  <div data-testid="sessions-empty-hero" className="px-2 py-4 text-center text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">
                    {sessionsLoading ? t('common:loading') : t('shell:session_empty')}
                  </div>
                )}
              </SidebarMenu>
            </SidebarGroupContent>
          </SidebarGroup>
        </>
      }
      sidebarFooter={<UserMenu userInfo={userInfo} />}
      topbar={isSession || location.pathname.startsWith('/agents/') || location.pathname.startsWith('/assistants') || location.pathname.startsWith('/artifacts') ? undefined : <AppTopbar crumbs={[{ label: crumb }]} trailLabel={t('shell:breadcrumb_navigation')} />}
      banner={
        error ? (
          /* The padding lives on this wrapper rather than as horizontal margin
             on `ErrorNote`, because `Alert` sets `w-full` and margins would
             push it past the right edge of the well. */
          <div className="pt-3 pl-[max(var(--gutter),env(safe-area-inset-left))] pr-[max(var(--gutter),env(safe-area-inset-right))] sm:px-4 sm:pt-4">
            <ErrorNote title={t('shell:request_failed')}>
              {error}
            </ErrorNote>
          </div>
        ) : undefined
      }
    >
        <AssistantPanelHost>
          <WorkspaceShellContext.Provider value={{ refreshOverview, onAgentConversationCreated, knownSessionCount }}>
            <Suspense fallback={<div className="flex h-full items-center justify-center text-sm text-muted-foreground">{t('common:loading')}</div>}>
              {typeof children === 'function'
                ? children({ refreshOverview, onAgentConversationCreated, knownSessionCount })
                : children ?? (renderOutlet ? <Outlet /> : null)}
            </Suspense>
          </WorkspaceShellContext.Provider>
        </AssistantPanelHost>
    </AppShell>
  );
}

export default function App() {
  return <WorkspaceShell renderOutlet />;
}

function ConnectionsRedirect() {
  const [params] = useSearchParams();
  const next = new URLSearchParams();
  next.set('settings', 'connections');
  const tab = params.get('tab');
  const connected = params.get('connected');
  if (tab) {
    next.set('tab', tab);
  } else if (connected) {
    next.set('tab', 'mcp');
  }
  if (connected) {
    next.set('connected', connected);
  }
  return <Navigate to={`/agents?${next.toString()}`} replace />;
}

function HomePage({
  onAgentConversationCreated,
  sessionCount,
}: {
  onAgentConversationCreated: (sessionId: string) => void;
  sessionCount: number | null;
}) {
  // `wide`, not `narrow`. The narrow measure is a line length — it exists so
  // prose does not run to 130 characters. This surface is a grid of cards to
  // scan, and a reading width leaves 512px of the window unused at 1920 and
  // half of it at 2560, while the cards stay 352px wide either way.
  return (
    <PageShell measure="wide">
      <AgentHome onConversationCreated={onAgentConversationCreated} sessionCount={sessionCount} />
    </PageShell>
  );
}
