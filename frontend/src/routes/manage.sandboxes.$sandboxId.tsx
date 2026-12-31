import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/SandboxDetailPage';

export const Route = createFileRoute('/manage/sandboxes/$sandboxId')({
  component: Page,
});
