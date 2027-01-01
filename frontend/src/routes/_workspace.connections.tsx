import { createFileRoute } from '@tanstack/react-router';
import { Navigate, useSearchParams } from '@/router/navigation';

function ConnectionsRedirectRoute() {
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

export const Route = createFileRoute('/_workspace/connections')({
  component: ConnectionsRedirectRoute,
});
