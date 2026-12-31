import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AgentsListPage';

export const Route = createFileRoute('/manage/agents/')({
  component: Page,
});
