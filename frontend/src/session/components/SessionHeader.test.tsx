// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

import { SidebarProvider } from '@/components/ui/sidebar';
import type { SessionRecord } from '../../types';
import { SessionHeader } from './SessionHeader';

vi.mock('@/hooks/use-mobile', () => ({
  useIsMobile: () => true,
  useIsCompactViewport: () => true,
}));

vi.mock('./ShareDialog', () => ({
  ShareDialog: () => <button type="button">Share</button>,
}));

afterEach(cleanup);

function makeSession(overrides: Partial<SessionRecord> = {}): SessionRecord {
  return {
    session_id: 'c329b383-60b8-6110-d946-a79d567c300d',
    title: 'Long mobile session title that should truncate cleanly on narrow phones',
    state: 'READY',
    model_name: 'claude-sonnet-4-6',
    agent_id: 'agent-1',
    agent_name: 'Assistant',
    ...overrides,
  } as SessionRecord;
}

describe('SessionHeader mobile workspace toggle', () => {
  it('renders workspace toggle with badge count and opens drawer callback', () => {
    const onOpenWorkspace = vi.fn();
    render(
      <MemoryRouter>
        <SidebarProvider>
          <SessionHeader
            session={makeSession()}
            headerIsLive={false}
            headerTone="done"
            headerStatusLabel="Ready"
            headerRunState="READY"
            showRuntimeUnavailableBanner={false}
            showSessionLastError={false}
            isAssistantConversation={false}
            isAgentChat={false}
            isTerminated={false}
            lifecycleState="ready"
            terminateLoading={false}
            handleEndConversation={() => {}}
            handleTerminate={() => {}}
            showRecoverButton={false}
            handleRecover={() => {}}
            showWorkspaceToggle
            workspaceBadgeCount={3}
            onOpenWorkspace={onOpenWorkspace}
          />
        </SidebarProvider>
      </MemoryRouter>,
    );

    const toggle = screen.getByTestId('session-workspace-toggle');
    expect(toggle.textContent).toContain('3');
    fireEvent.click(toggle);
    expect(onOpenWorkspace).toHaveBeenCalledTimes(1);
  });

  it('omits workspace toggle on desktop layout', () => {
    render(
      <MemoryRouter>
        <SidebarProvider>
          <SessionHeader
            session={makeSession()}
            headerIsLive={false}
            headerTone="done"
            headerStatusLabel="Ready"
            headerRunState="READY"
            showRuntimeUnavailableBanner={false}
            showSessionLastError={false}
            isAssistantConversation={false}
            isAgentChat={true}
            isTerminated={false}
            lifecycleState="ready"
            terminateLoading={false}
            handleEndConversation={() => {}}
            handleTerminate={() => {}}
            showRecoverButton={false}
            handleRecover={() => {}}
          />
        </SidebarProvider>
      </MemoryRouter>,
    );

    expect(screen.queryByTestId('session-workspace-toggle')).toBeNull();
  });
});
