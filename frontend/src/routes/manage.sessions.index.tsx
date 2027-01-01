import { createFileRoute } from '@tanstack/react-router';
import SessionsListPage from '@/manage/SessionsListPage';
import { adminSessionsPageQueryOptions, agentsListQueryOptions } from '@/lib/queryClient';

export const Route = createFileRoute('/manage/sessions/')({
  loader: async ({ context }) => {
    const mode = context.initialProbe?.mode;
    if (mode !== 'signed-in' && mode !== 'no-auth') return;
    await Promise.allSettled([
      context.queryClient.ensureQueryData(adminSessionsPageQueryOptions({ page: 1, pageSize: 50 })),
      context.queryClient.prefetchQuery(agentsListQueryOptions()),
    ]);
  },
  component: SessionsListPage,
});
