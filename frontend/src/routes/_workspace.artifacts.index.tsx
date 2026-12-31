import { createFileRoute } from '@tanstack/react-router';
import { ArtifactGallery } from '@/artifacts/ArtifactPages';

export const Route = createFileRoute('/_workspace/artifacts/')({
  component: ArtifactGallery,
});
