import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/SandboxesListPage';

export const Route = createFileRoute('/manage/sandboxes/')({
  component: Page,
});
