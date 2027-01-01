import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/LogsPage';

export const Route = createFileRoute('/manage/logs')({
  component: Page,
});
