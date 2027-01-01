import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/SystemPage';

export const Route = createFileRoute('/manage/system')({
  component: Page,
});
