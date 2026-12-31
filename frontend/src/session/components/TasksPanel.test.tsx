// @vitest-environment jsdom
import { describe, it, expect, afterAll, afterEach, beforeAll, beforeEach, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

import i18n from '../../i18n';
import { sessionTasksOf, type BackgroundTask } from '../hooks/useSessionTasks';
import type { SubagentEntry, SubagentRegistry } from '../hooks/useSubagentRegistry';
import { TasksPanel } from './TasksPanel';

// Rendering smoke test for a split-out shell component: mounts and checks the
// key landmarks for both states it owns (empty vs. populated registry).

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

beforeEach(async () => {
  await i18n.changeLanguage('en');
});

afterEach(() => {
  cleanup();
});

function makeRegistry(agents: SubagentEntry[]): SubagentRegistry {
  return {
    agents,
    getAgent: (id) => agents.find((a) => a.childRunId === id),
    liveCount: agents.filter((a) => a.active).length,
    totalCount: agents.length,
  };
}

function makeAgent(overrides: Partial<SubagentEntry> = {}): SubagentEntry {
  return {
    childRunId: 'tool-use-123456',
    engineKind: 'claude_code',
    depth: 1,
    engineEvent: 'task.finished',
    engineStatus: 'completed',
    closed: true,
    active: false,
    operations: [],
    toolCallIds: [],
    ...overrides,
  };
}

function tasksOf(agents: SubagentEntry[], background: BackgroundTask[] = []) {
  return sessionTasksOf(background, makeRegistry(agents));
}

const noStop = async () => {};

describe('TasksPanel', () => {
  it('renders the empty-state landmark when the registry has no agents', () => {
    render(
      <TasksPanel tasks={tasksOf([])} selectedChildRunId={null} onSelect={() => {}} onStopCommand={noStop} />,
    );

    expect(screen.getByTestId('session-tasks-panel')).toBeTruthy();
    // The positive control for the e2e specs' "the empty state is gone once
    // rows render". That is an assertion of absence, so it passes whether the
    // empty state is absent or the handle is misspelled; this is where the
    // handle is proved to fire in the state it names.
    expect(screen.getByTestId('empty-state')).toBeTruthy();
    expect(screen.getByText('No tasks in this conversation yet.')).toBeTruthy();
    expect(
      screen.getByText(
        'Subagents the Agent starts, and commands it leaves running in the background, appear here.',
      ),
    ).toBeTruthy();
  });

  it('uses readable Chinese for the empty state', async () => {
    await i18n.changeLanguage('zh');
    render(
      <TasksPanel tasks={tasksOf([])} selectedChildRunId={null} onSelect={() => {}} onStopCommand={noStop} />,
    );

    expect(screen.getByText('本次对话还没有任务。')).toBeTruthy();
    expect(
      screen.getByText('Agent 启动的子 Agent，以及它留在后台运行的命令，会显示在这里。'),
    ).toBeTruthy();
  });

  it('renders one row per agent, with the selected row calling onSelect(null) to toggle off', () => {
    const onSelect = vi.fn();
    const agent = makeAgent({
      childRunId: 'abcdef123456',
      description: 'Investigate the bug',
      engineStatus: 'failed',
    });
    render(
      <TasksPanel tasks={tasksOf([agent])} selectedChildRunId="abcdef123456" onSelect={onSelect} onStopCommand={noStop} />,
    );

    const row = screen.getByTestId('subagent-agent-row');
    expect(row.textContent).toContain('Investigate the bug');
    expect(row.textContent).toContain('failed');
    // The other half of the pair above: rows and the empty state are exclusive,
    // asserted here where both states are cheap to render, so the e2e specs
    // only have to confirm the same holds in a real browser.
    expect(screen.queryByTestId('empty-state')).toBeNull();

    row.click();
    expect(onSelect).toHaveBeenCalledWith(null);
  });

  it('renders canonical child lineage and depth as a tree', () => {
    const root = makeAgent({
      childRunId: 'root-child',
      description: 'Root child',
    });
    const nested = makeAgent({
      childRunId: 'nested-child',
      parentChildRunId: 'root-child',
      depth: 2,
      description: 'Nested child',
    });
    render(
      <TasksPanel
        tasks={tasksOf([root, nested])}
        selectedChildRunId={null}
        onSelect={() => {}} onStopCommand={noStop}
      />,
    );

    const rows = screen.getAllByTestId('subagent-agent-row');
    expect(rows).toHaveLength(2);
    expect(rows[0].getAttribute('data-child-run-id')).toBe('root-child');
    expect(rows[0].getAttribute('data-parent-child-run-id')).toBe('');
    expect(rows[0].getAttribute('data-subagent-depth')).toBe('1');
    expect(rows[1].getAttribute('data-child-run-id')).toBe('nested-child');
    expect(rows[1].getAttribute('data-parent-child-run-id')).toBe('root-child');
    expect(rows[1].getAttribute('data-subagent-depth')).toBe('2');
  });

  it('renders each engine status verbatim without translating vendor vocabulary', () => {
    render(
      <TasksPanel
        tasks={tasksOf([
          makeAgent({ childRunId: 'paused-child', engineStatus: 'paused', closed: false }),
          makeAgent({ childRunId: 'killed-child', engineStatus: 'killed' }),
          makeAgent({ childRunId: 'stopped-child', engineStatus: 'stopped' }),
        ])}
        selectedChildRunId={null}
        onSelect={() => {}} onStopCommand={noStop}
      />,
    );

    const rows = screen.getAllByTestId('subagent-agent-row');
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining('paused'),
      expect.stringContaining('killed'),
      expect.stringContaining('stopped'),
    ]);
  });

  it('falls back from engine status to reason and then event', () => {
    render(
      <TasksPanel
        tasks={tasksOf([
          makeAgent({
            childRunId: 'reason-child',
            engineStatus: undefined,
            engineReason: 'max-tokens',
          }),
          makeAgent({
            childRunId: 'event-child',
            engineStatus: undefined,
            engineEvent: 'subagent.finished',
          }),
        ])}
        selectedChildRunId={null}
        onSelect={() => {}} onStopCommand={noStop}
      />,
    );

    const rows = screen.getAllByTestId('subagent-agent-row');
    expect(rows[0].textContent).toContain('max-tokens');
    expect(rows[1].textContent).toContain('subagent.finished');
  });

  it('wraps long command and subagent titles without overlapping action controls or badges', () => {
    const longCommand: BackgroundTask = {
      task_id: 'cmd-long-1',
      description: 'Wait and check privilege application progress online without overflowing into stop',
      kind: 'local_bash',
    };
    const longAgent = makeAgent({
      childRunId: 'f51321d8abcdef',
      description: 'Running Wait and check privilege application progress with a very long title',
      engineStatus: 'task_progress',
      closed: false,
      active: true,
    });
    render(
      <TasksPanel
        tasks={tasksOf([longAgent], [longCommand])}
        selectedChildRunId={null}
        onSelect={() => {}}
        onStopCommand={noStop}
      />,
    );

    const cmdRow = screen.getByTestId('session-task-command');
    const cmdTitle = screen.getByTitle(longCommand.description!);
    expect(cmdTitle.className).toContain('break-words');
    expect(cmdTitle.className).not.toContain('truncate');
    expect(cmdTitle.parentElement?.className).not.toContain('line-clamp-none');
    const actionsEl = cmdRow.querySelector('[data-slot="item-actions"]');
    expect(actionsEl?.className).toContain('shrink-0');

    const agentRow = screen.getByTestId('subagent-agent-row');
    const agentTitle = screen.getByTitle(longAgent.description!);
    expect(agentTitle.className).toContain('break-words');
    expect(agentTitle.className).not.toContain('truncate');
    expect(agentTitle.parentElement?.className).not.toContain('line-clamp-none');
    const idBadge = agentRow.querySelector('[data-slot="badge"]');
    expect(idBadge?.textContent).toBe('f51321d8');
    expect(idBadge?.className).toContain('shrink-0');
  });
});
