import { createFileRoute } from '@tanstack/react-router';
import { AgentPage } from '@/components/AgentPage';
import { useWorkspaceShellContext } from '@/App';

function AgentDetailRoute() {
  const { onAgentConversationCreated } = useWorkspaceShellContext();
  return <AgentPage onConversationCreated={onAgentConversationCreated} />;
}

export const Route = createFileRoute('/_workspace/agents/$agentId')({
  component: AgentDetailRoute,
});
