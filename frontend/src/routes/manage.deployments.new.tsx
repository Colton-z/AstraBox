import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/DeploymentCreatePage';

export const Route = createFileRoute('/manage/deployments/new')({
  component: Page,
});
