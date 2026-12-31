import { QueryClient, queryOptions } from '@tanstack/react-query';

import {
  adminListIntegrations,
  adminListSessions,
  adminNavigationSummary,
  getCurrentUser,
  listAgents,
  listAssistantRuntimeProfiles,
  probeAuthSession,
  type AdminSessionFilters,
} from '@/api';
import { listAssistants } from '@/assistant/api';
import { isNetworkRequestError } from '@/networkRecovery';
import { isPersistenceUnavailableError } from '@/utils/format';

export const USER_CURRENT_QUERY_KEY = ['user', 'current'] as const;
export const ASSISTANT_RUNTIME_PROFILES_QUERY_KEY = ['assistants', 'runtime-profiles'] as const;
export const ASSISTANTS_RAIL_QUERY_KEY = ['assistants', 'rail'] as const;

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      gcTime: 5 * 60_000,
      refetchOnWindowFocus: false,
      retry: (failureCount, error) => (
        failureCount < 3
        && (isNetworkRequestError(error) || isPersistenceUnavailableError((error as Error)?.message))
      ),
    },
  },
});

export const authSessionQueryOptions = () =>
  queryOptions({
    queryKey: ['auth', 'session'] as const,
    queryFn: ({ signal }) => probeAuthSession(signal),
    staleTime: 30_000,
  });

export const userCurrentQueryOptions = () =>
  queryOptions({
    queryKey: USER_CURRENT_QUERY_KEY,
    queryFn: () => getCurrentUser(),
    staleTime: 30_000,
  });

export const assistantRuntimeProfilesQueryOptions = () =>
  queryOptions({
    queryKey: ASSISTANT_RUNTIME_PROFILES_QUERY_KEY,
    queryFn: () => listAssistantRuntimeProfiles(),
    staleTime: 60_000,
    retry: false,
  });

export const assistantsRailQueryOptions = () =>
  queryOptions({
    queryKey: ASSISTANTS_RAIL_QUERY_KEY,
    queryFn: () => listAssistants(),
    staleTime: 30_000,
  });

export const adminNavigationSummaryQueryOptions = () =>
  queryOptions({
    queryKey: ['admin', 'navigation-summary'] as const,
    queryFn: () => adminNavigationSummary(),
    staleTime: 15_000,
  });

export const adminIntegrationsQueryOptions = () =>
  queryOptions({
    queryKey: ['admin', 'integrations'] as const,
    queryFn: () => adminListIntegrations(),
    staleTime: 60_000,
  });

export type AdminSessionsPageParams = AdminSessionFilters & {
  page: number;
  pageSize: number;
};

export const adminSessionsPageQueryOptions = (params: AdminSessionsPageParams) =>
  queryOptions({
    queryKey: [
      'admin',
      'sessions',
      params.page,
      params.pageSize,
      params.agent_id ?? '',
      params.since ?? '',
      params.until ?? '',
    ] as const,
    queryFn: () => adminListSessions(params),
    staleTime: 10_000,
  });

export const agentsListQueryOptions = () =>
  queryOptions({
    queryKey: ['agents', 'list'] as const,
    queryFn: () => listAgents(),
    staleTime: 30_000,
  });
