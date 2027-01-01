import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/RuntimeProfileDetailPage';

export const Route = createFileRoute('/manage/runtime-profiles/$name')({
  component: Page,
});
