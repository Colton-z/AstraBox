import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AssistantDefaultsPage';

export const Route = createFileRoute('/manage/assistant-defaults')({
  component: Page,
});
