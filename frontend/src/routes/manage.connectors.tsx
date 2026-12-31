import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/ConnectorsPage';

export const Route = createFileRoute('/manage/connectors')({
  component: Page,
});
