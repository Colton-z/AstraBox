import { createFileRoute } from '@tanstack/react-router';
import { AgentHome } from '@/components/AgentHome';
import { PageShell } from '@/components/shell';
import { useWorkspaceShellContext } from '@/App';

function AgentsHomeRoute() {
  const { onAgentConversationCreated, knownSessionCount } = useWorkspaceShellContext();
  return (
    <PageShell measure="wide">
      <AgentHome onConversationCreated={onAgentConversationCreated} sessionCount={knownSessionCount} />
    </PageShell>
  );
}

export const Route = createFileRoute('/_workspace/agents/')({
  component: AgentsHomeRoute,
});
