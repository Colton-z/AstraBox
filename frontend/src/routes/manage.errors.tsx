import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/ErrorsListPage';

export const Route = createFileRoute('/manage/errors')({
  component: Page,
});
