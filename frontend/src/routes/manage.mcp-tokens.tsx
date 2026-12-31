import { createFileRoute } from '@tanstack/react-router';
import { Navigate } from '@/router/navigation';

export const Route = createFileRoute('/manage/mcp-tokens')({
  component: () => <Navigate to="/?settings=connections&tab=mcp" replace />,
});
