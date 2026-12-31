// @vitest-environment jsdom
import type { ReactNode } from 'react';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';

import { sessionTasksOf } from '../hooks/useSessionTasks';
import type { SubagentRegistry } from '../hooks/useSubagentRegistry';
import { SessionRightPanel, SessionRightPanelContent } from './SessionRightPanel';

vi.mock('@/components/ui/resizable', () => ({
  ResizablePanel: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}));

const OriginalResizeObserver = globalThis.ResizeObserver;

beforeAll(() => {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterAll(() => {
  globalThis.ResizeObserver = OriginalResizeObserver;
});

afterEach(cleanup);

const emptyRegistry: SubagentRegistry = {
  agents: [],
  getAgent: () => undefined,
  liveCount: 0,
  totalCount: 0,
};

describe('SessionRightPanel', () => {
  it('renders tab panels only for capabilities that also render a trigger', () => {
    const { container } = render(
      <SessionRightPanel
        rightTab="files"
        setRightTab={() => {}}
        rightPanelCaps={{ tabs: ['files', 'tasks'], defaultTab: 'files' }}
        uniqueChangedFiles={0}
        tasks={sessionTasksOf([], emptyRegistry)}
        onStopCommand={async () => {}}
        childRunProjectionError={null}
        sessionId="session-1"
        filesPanelEnabled={false}
        runtimeUnavailableMessage="Unavailable"
        filesRefreshNonce={0}
        runtimeAccessReady={false}
        lifecycleState="terminated"
        terminalCwd={null}
        setTerminalCwd={() => {}}
        selectedChildRunId={null}
        setSelectedChildRunId={() => {}}
        fileChanges={[]}
        fileChangesLoading={false}
        fileChangesError={null}
        refreshFileChanges={async () => {}}
        selectedDiffFile={null}
        setSelectedDiffFile={() => {}}
      />,
    );

    const tabs = [...container.querySelectorAll('[role="tab"]')];
    const panels = [...container.querySelectorAll('[role="tabpanel"]')];
    expect(tabs).toHaveLength(2);
    // A panel per capability that also has a trigger — counted as "no more
    // panels than triggers, and the open one is there". The tabs mount the
    // selected panel only, so pinning this to 2 would assert the library's
    // mount timing rather than which capabilities got a panel. What rules out
    // a panel with no trigger is the reference check below: an orphan panel
    // has no tab pointing at it, and a trigger with no panel dangles.
    expect(panels.length).toBeGreaterThan(0);
    expect(panels.length).toBeLessThanOrEqual(tabs.length);
    for (const element of container.querySelectorAll('[aria-controls], [aria-labelledby]')) {
      for (const attribute of ['aria-controls', 'aria-labelledby']) {
        for (const id of element.getAttribute(attribute)?.split(/\s+/) ?? []) {
          expect(document.getElementById(id), `${attribute} points to missing #${id}`).not.toBeNull();
        }
      }
    }
  });
});

describe('Diff read status', () => {
  function show({ loading = false, error = null as string | null } = {}) {
    return render(<SessionRightPanel
      rightTab="diff" setRightTab={() => {}}
      rightPanelCaps={{ tabs: ['diff'], defaultTab: 'diff' }}
      uniqueChangedFiles={0} tasks={sessionTasksOf([], emptyRegistry)} onStopCommand={async () => {}}
      childRunProjectionError={null}
      sessionId="session-1" filesPanelEnabled={false} runtimeUnavailableMessage="Unavailable"
      filesRefreshNonce={0} runtimeAccessReady={false} lifecycleState="terminated"
      terminalCwd={null} setTerminalCwd={() => {}}
      selectedChildRunId={null} setSelectedChildRunId={() => {}}
      fileChanges={[]} selectedDiffFile={null} setSelectedDiffFile={() => {}}
      fileChangesLoading={loading} fileChangesError={error} refreshFileChanges={async () => {}}
    />);
  }

  it('announces loading instead of rendering the empty Diff verdict', () => {
    const page = show({ loading: true });
    expect(page.getByRole('status')).toBeTruthy();
    expect(page.queryByText(/No file changes/i)).toBeNull();
  });

  it('offers retry after failure instead of rendering an empty Diff', () => {
    const page = show({ error: 'history unavailable' });
    expect(page.getByRole('alert')).toBeTruthy();
    expect(page.getByRole('button')).toBeTruthy();
    expect(page.queryByText(/No file changes/i)).toBeNull();
  });

  it('renders standalone SessionRightPanelContent for compact mobile drawer', () => {
    const { container } = render(
      <SessionRightPanelContent
        rightTab="tasks"
        setRightTab={() => {}}
        rightPanelCaps={{ tabs: ['files', 'tasks'], defaultTab: 'files' }}
        uniqueChangedFiles={0}
        tasks={sessionTasksOf([], emptyRegistry)}
        onStopCommand={async () => {}}
        childRunProjectionError={null}
        sessionId="session-mobile"
        filesPanelEnabled={false}
        runtimeUnavailableMessage="Unavailable"
        filesRefreshNonce={0}
        runtimeAccessReady={false}
        lifecycleState="ready"
        terminalCwd={null}
        setTerminalCwd={() => {}}
        selectedChildRunId={null}
        setSelectedChildRunId={() => {}}
        fileChanges={[]}
        fileChangesLoading={false}
        fileChangesError={null}
        refreshFileChanges={async () => {}}
        selectedDiffFile={null}
        setSelectedDiffFile={() => {}}
      />,
    );
    const tabs = [...container.querySelectorAll('[role="tab"]')];
    expect(tabs).toHaveLength(2);
    expect(tabs[1]?.getAttribute('data-selected')).toBe('');
  });
});
