import { createFileRoute } from '@tanstack/react-router';
import { ArtifactSharePage } from '@/artifacts/ArtifactPages';

export const Route = createFileRoute('/share/artifacts/$token')({
  component: ArtifactSharePage,
});
