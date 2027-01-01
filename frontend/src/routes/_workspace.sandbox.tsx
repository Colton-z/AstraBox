import { createFileRoute } from '@tanstack/react-router';
import { Navigate } from '@/router/navigation';

export const Route = createFileRoute('/_workspace/sandbox')({
  component: () => <Navigate to="/agents" replace />,
});
