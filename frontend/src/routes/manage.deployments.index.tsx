import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/DeploymentsListPage';

export const Route = createFileRoute('/manage/deployments/')({
  component: Page,
});
