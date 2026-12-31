import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AgentSessionsPage';

export const Route = createFileRoute('/manage/agents/$agentId/sessions')({
  component: Page,
});
