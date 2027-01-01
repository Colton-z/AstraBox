import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/DeploymentDetailPage';

export const Route = createFileRoute('/manage/deployments/$deploymentId')({
  component: Page,
});
