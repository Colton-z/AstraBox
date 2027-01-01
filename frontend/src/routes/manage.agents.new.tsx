import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AgentCreatePage';

export const Route = createFileRoute('/manage/agents/new')({
  component: Page,
});
