import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/RuntimeProfileCreatePage';

export const Route = createFileRoute('/manage/runtime-profiles/new')({
  component: Page,
});
