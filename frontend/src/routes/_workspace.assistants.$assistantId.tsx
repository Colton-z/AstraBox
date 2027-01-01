import { createFileRoute } from '@tanstack/react-router';
import { AssistantMainRoute } from '@/assistant/AssistantMainRoute';
import { useWorkspaceShellContext } from '@/App';

function AssistantDetailRoute() {
  const { refreshOverview } = useWorkspaceShellContext();
  return <AssistantMainRoute onOpened={refreshOverview} />;
}

export const Route = createFileRoute('/_workspace/assistants/$assistantId')({
  component: AssistantDetailRoute,
});
