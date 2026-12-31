import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/SessionDetailPage';

export const Route = createFileRoute('/manage/sessions/$sessionId')({
  component: Page,
});
