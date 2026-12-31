import { createFileRoute } from '@tanstack/react-router';
import { SessionPage } from '@/session/SessionPage';
import { useWorkspaceShellContext } from '@/App';

function SessionDetailRoute() {
  const { refreshOverview } = useWorkspaceShellContext();
  return <SessionPage onSessionChanged={refreshOverview} />;
}

export const Route = createFileRoute('/_workspace/sessions/$sessionId')({
  component: SessionDetailRoute,
});
