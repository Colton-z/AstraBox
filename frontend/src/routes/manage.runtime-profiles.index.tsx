import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/RuntimeProfilesListPage';

export const Route = createFileRoute('/manage/runtime-profiles/')({
  component: Page,
});
