import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/AssistantsListPage';

export const Route = createFileRoute('/manage/assistants/')({
  component: Page,
});
