import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AssistantCreatePage';

export const Route = createFileRoute('/manage/assistants/new')({
  component: Page,
});
