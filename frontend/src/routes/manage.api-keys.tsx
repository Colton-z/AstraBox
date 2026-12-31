import { createFileRoute } from '@tanstack/react-router';
import { Navigate } from '@/router/navigation';

export const Route = createFileRoute('/manage/api-keys')({
  component: () => <Navigate to="/?settings=connections&tab=api-keys" replace />,
});
