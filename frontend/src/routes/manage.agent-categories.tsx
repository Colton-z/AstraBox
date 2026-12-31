import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AgentCategoriesPage';

export const Route = createFileRoute('/manage/agent-categories')({
  component: Page,
});
