import { createFileRoute } from '@tanstack/react-router';
import { ArtifactPage } from '@/artifacts/ArtifactPages';

export const Route = createFileRoute('/_workspace/artifacts/$id')({
  component: ArtifactPage,
});
