import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/EnvironmentPage';

export const Route = createFileRoute('/manage/environment')({
  component: Page,
});
