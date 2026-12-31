import { createFileRoute } from '@tanstack/react-router';
import { Navigate } from '@/router/navigation';

export const Route = createFileRoute('/manage/model-accounts')({
  component: () => <Navigate to="/?settings=connections&tab=models" replace />,
});
