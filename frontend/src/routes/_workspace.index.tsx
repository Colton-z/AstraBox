import { createFileRoute } from '@tanstack/react-router';
import { Navigate, useLocation } from '@/router/navigation';

function RootRedirectRoute() {
  const { search } = useLocation();
  return <Navigate to={`/agents${search}`} replace />;
}

export const Route = createFileRoute('/_workspace/')({
  component: RootRedirectRoute,
});
