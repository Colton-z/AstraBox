import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AssistantDetailPage';

export const Route = createFileRoute('/manage/assistants/$assistantId')({
  component: Page,
});
