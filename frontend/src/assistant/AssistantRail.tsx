import { useMemo, useState } from 'react';
import { Link, useMatch } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { ChevronRight, Plus } from 'lucide-react';

import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import {
  SidebarGroup,
  SidebarGroupAction,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarMenuSub,
  SidebarMenuSubButton,
  SidebarMenuSubItem,
} from '@/components/ui/sidebar';
import { ErrorNote, RAIL_ROW_ACTIVE } from '@/components/shell';
import { keepsLastRead } from '@/hooks/useKeepCurrent';
import { isUnread } from '@/lib/replyNotifications';
import { cn } from '@/lib/utils';
import { ASSISTANT_RUNTIME_PROFILES_QUERY_KEY, ASSISTANTS_RAIL_QUERY_KEY } from '@/lib/queryClient';
import { assistantOpensPanel } from '@/manage/assistantConfig';
import { ApiError, listAssistantRuntimeProfiles } from '../api';
import type { SessionRecord } from '../types';

import { listAssistants } from './api';
import type { AssistantRecord } from './types';

const RAIL_REFRESH_INTERVAL_MS = 30_000;

function initial(assistant: AssistantRecord): string {
  const icon = (assistant.icon ?? '').trim();
  if (icon) return icon;
  return Array.from(assistant.display_name.trim())[0]?.toUpperCase() ?? '?';
}

/** An untitled conversation is named by when it started, in the viewer's locale. */
function startedLabel(iso: string | null | undefined): string {
  const started = iso ? new Date(iso) : null;
  if (!started || Number.isNaN(started.getTime())) return '';
  return started.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

/**
 * Whether a deployment exposes Assistant runtimes, checked read-only without
 * auto-creating any Assistant record for the user.
 */
export function isAssistantsUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'ASSISTANT_DEFAULTS_UNAVAILABLE';
}

export function useAssistantRuntimeProfiles() {
  return useQuery({
    queryKey: ASSISTANT_RUNTIME_PROFILES_QUERY_KEY,
    queryFn: listAssistantRuntimeProfiles,
    refetchOnWindowFocus: false,
    retry: false,
  });
}

export function useAssistantsAvailable() {
  const profiles = useAssistantRuntimeProfiles();
  const available = Array.isArray(profiles.data) && profiles.data.length > 0;
  const unavailable = (Array.isArray(profiles.data) && profiles.data.length === 0)
    || isAssistantsUnavailable(profiles.error)
    || (profiles.error instanceof ApiError && (profiles.error.status === 401 || profiles.error.status === 403));
  return {
    profiles,
    available,
    unavailable,
    isLoading: profiles.isLoading,
  };
}

/** The caller's user-created Assistants, once an Assistant runtime is available. */
export function useRailAssistants() {
  const availability = useAssistantsAvailable();
  const list = useQuery({
    queryKey: ASSISTANTS_RAIL_QUERY_KEY,
    queryFn: listAssistants,
    enabled: availability.available,
    refetchInterval: RAIL_REFRESH_INTERVAL_MS,
  });
  return { availability, list };
}

/**
 * The caller's Assistants, at the top of the rail like people in a contact list.
 *
 * Assistants are created by the user rather than pre-provisioned by the
 * platform. When the deployment has at least one enabled Assistant
 * RuntimeProfile, the section offers a `+` button (and an empty-state create
 * link when none exist yet) pointing at `/manage/assistants/new`. When no
 * Assistant RuntimeProfile is configured (or for anonymous guests), the
 * section stays hidden.
 */
export function AssistantRail({
  sessions,
  activeSessionId,
}: {
  sessions: SessionRecord[];
  activeSessionId: string | null;
}) {
  const { t } = useTranslation();
  const { availability, list } = useRailAssistants();
  const openedAssistantId = useMatch('/assistants/:assistantId')?.params.assistantId ?? null;
  const { available, unavailable, profiles } = availability;
  const assistants = useMemo(() => {
    const rows = list.data ?? [];
    return [...rows].sort((a, b) => {
      if (Boolean(a.primary) !== Boolean(b.primary)) return a.primary ? -1 : 1;
      return String(a.created_at ?? '').localeCompare(String(b.created_at ?? ''));
    });
  }, [list.data]);
  const byId = useMemo(() => new Map(sessions.map((s) => [s.session_id, s])), [sessions]);
  const earlierById = useMemo(() => {
    const earlier = new Map<string, SessionRecord[]>();
    const mains = new Set(assistants.map((a) => a.main_session_id).filter(Boolean));
    for (const session of sessions) {
      if (session.session_kind !== 'assistant_chat' || !session.assistant_id) continue;
      if (mains.has(session.session_id)) continue;
      earlier.set(session.assistant_id, [...(earlier.get(session.assistant_id) ?? []), session]);
    }
    for (const rows of earlier.values()) {
      rows.sort((a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')));
    }
    return earlier;
  }, [assistants, sessions]);
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());

  if (unavailable || (!available && !list.data?.length && !profiles.error)) return null;
  // The list follows other devices and schedules in the background; a refresh
  // that fails while the rows are on screen keeps them, as the sessions list
  // does. A first read that fails is reported.
  const listError = keepsLastRead(list.error, { background: true }, list.data !== undefined)
    ? undefined : list.error;
  const profilesError = keepsLastRead(profiles.error, { background: true }, profiles.data !== undefined)
    ? undefined : profiles.error;
  const error = (profilesError ?? listError) as Error | undefined;

  return (
    <SidebarGroup data-testid="assistant-rail">
      <SidebarGroupLabel className="t-eyebrow h-auto min-h-10 px-2.5 md:h-7 md:min-h-0">{t('shell:assistants_group')}</SidebarGroupLabel>
      <SidebarGroupAction
        render={(props) => <Link {...(props as React.ComponentProps<"a">)} to="/manage/assistants/new" />}
        aria-label={t('shell:assistant_new')}
        title={t('shell:assistant_new')}
        className="top-1.5 right-2 size-9 md:top-2 md:right-3 md:size-5"
      >
        <Plus />
      </SidebarGroupAction>
      <SidebarGroupContent>
        <SidebarMenu className="gap-0.5">
          {assistants.map((assistant) => {
            const panel = assistantOpensPanel(assistant);
            const main = assistant.main_session_id ?? null;
            const isActive = panel
              ? openedAssistantId === assistant.assistant_id
              : main !== null && main === activeSessionId;
            const mainSession = main ? byId.get(main) : undefined;
            const unread = !isActive && mainSession !== undefined && isUnread(mainSession);
            const earlier = panel ? [] : earlierById.get(assistant.assistant_id) ?? [];
            const expanded = opened.has(assistant.assistant_id)
              || earlier.some((s) => s.session_id === activeSessionId);
            return (
              <SidebarMenuItem
                key={assistant.assistant_id}
                data-testid="assistant-row"
                data-assistant-id={assistant.assistant_id}
                data-unread={unread || undefined}
              >
                <SidebarMenuButton
                  render={(props) => <Link {...(props as React.ComponentProps<"a">)} to={`/assistants/${encodeURIComponent(assistant.assistant_id)}`} />}
                  isActive={isActive}
                  tooltip={assistant.display_name}
                  aria-label={assistant.display_name}
                  className={cn(
                    'min-h-10 transition-colors duration-150 group-has-data-[sidebar=menu-action]/menu-item:pr-10 md:min-h-8 md:group-has-data-[sidebar=menu-action]/menu-item:pr-8',
                    RAIL_ROW_ACTIVE,
                  )}
                >
                  <Avatar size="sm" className="size-5">
                    <AvatarFallback className="text-[11px] font-semibold">{initial(assistant)}</AvatarFallback>
                  </Avatar>
                  <span className={cn('truncate text-13', unread ? 'font-semibold' : 'font-medium')}>
                    {assistant.display_name}
                  </span>
                  {unread && (
                    <span
                      className="ml-auto size-1.5 shrink-0 rounded-full bg-primary group-data-[collapsible=icon]:hidden"
                      role="img"
                      aria-label={t('shell:unread')}
                    />
                  )}
                </SidebarMenuButton>
                {earlier.length > 0 && (
                  <SidebarMenuAction
                    data-testid="assistant-earlier-toggle"
                    aria-expanded={expanded}
                    aria-label={t('shell:assistant_earlier_conversations', { name: assistant.display_name })}
                    title={t('shell:assistant_earlier_conversations', { name: assistant.display_name })}
                    className="top-1/2 right-0.5 size-9 -translate-y-1/2 md:top-1.5 md:right-1 md:size-5 md:translate-y-0"
                    onClick={() => setOpened((current) => {
                      const next = new Set(current);
                      if (next.has(assistant.assistant_id)) next.delete(assistant.assistant_id);
                      else next.add(assistant.assistant_id);
                      return next;
                    })}
                  >
                    <ChevronRight className={cn('transition-transform duration-150', expanded && 'rotate-90')} />
                  </SidebarMenuAction>
                )}
                {expanded && earlier.length > 0 && (
                  <SidebarMenuSub data-testid="assistant-earlier-conversations">
                    {earlier.map((session) => {
                      const current = session.session_id === activeSessionId;
                      const label = session.title || startedLabel(session.created_at);
                      return (
                        <SidebarMenuSubItem key={session.session_id} data-session-id={session.session_id}>
                          <SidebarMenuSubButton
                            render={(props) => <Link {...(props as React.ComponentProps<"a">)} to={`/sessions/${encodeURIComponent(session.session_id)}`} />}
                            isActive={current}
                            className="min-h-10 text-13 md:h-7 md:min-h-0"
                          >
                            <span className="truncate">{label}</span>
                            {!current && isUnread(session) && (
                              <span
                                className="ml-auto size-1.5 shrink-0 rounded-full bg-primary"
                                role="img"
                                aria-label={t('shell:unread')}
                              />
                            )}
                          </SidebarMenuSubButton>
                        </SidebarMenuSubItem>
                      );
                    })}
                  </SidebarMenuSub>
                )}
              </SidebarMenuItem>
            );
          })}
          {assistants.length === 0 && !list.isLoading && !error && (
            <SidebarMenuItem data-testid="assistant-empty-create">
              <SidebarMenuButton
                render={(props) => <Link {...(props as React.ComponentProps<"a">)} to="/manage/assistants/new" />}
                tooltip={t('shell:assistant_new')}
                aria-label={t('shell:assistant_new')}
                className="min-h-10 text-muted-foreground transition-colors duration-150 hover:text-foreground md:min-h-8"
              >
                <Plus />
                <span className="truncate text-13 font-medium">{t('shell:assistant_new')}</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          )}
          {error && !unavailable && (
            <li className="px-1 py-1 group-data-[collapsible=icon]:hidden">
              <ErrorNote className="text-xs">{error.message}</ErrorNote>
            </li>
          )}
        </SidebarMenu>
      </SidebarGroupContent>
    </SidebarGroup>
  );
}
