import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AgentDetailPage';

export const Route = createFileRoute('/manage/agents/$agentId/')({
  component: Page,
});
