import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/CredentialsListPage';

export const Route = createFileRoute('/manage/credentials/')({
  component: Page,
});
