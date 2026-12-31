import { createFileRoute } from '@tanstack/react-router';
import Page from '@/manage/CredentialVaultPage';

export const Route = createFileRoute('/manage/credentials/$vaultId')({
  component: Page,
});
