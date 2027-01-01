import { useEffect, useState } from 'react';
import { ArtifactPanel } from '@/artifacts/ArtifactPanel';
import { useTranslation } from 'react-i18next';
import { ResizablePanel } from '@/components/ui/resizable';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import TerminalPanel from '../../components/TerminalPanel';
import DiffPanel from '../../components/DiffPanel';
import { ErrorNote } from '@/components/shell';
import { Button } from '@/components/ui/button';
import type { FileChange } from '../../types';
import type { SessionTasks } from '../hooks/useSessionTasks';
import {
  getRightPanelTabLabel,
  type SessionRightPanelCapabilities,
  type SessionRightPanelTab,
} from '../sessionCapabilities';
import SessionFilesPanel from './SessionFilesPanel';
import SessionBrowserPanel from './SessionBrowserPanel';
import { TasksPanel } from './TasksPanel';

export interface SessionRightPanelProps {
  artifactSelection?: string | null;
  setArtifactSelection?: (id: string | null) => void;
  artifactRevision?: number;
  assistantId?: string | null;
  assistantConversation?: boolean;
  rightTab: SessionRightPanelTab;
  setRightTab: (tab: SessionRightPanelTab) => void;
  rightPanelCaps: SessionRightPanelCapabilities;
  uniqueChangedFiles: number;
  tasks: SessionTasks;
  onStopCommand: (taskId: string) => Promise<void>;
  childRunProjectionError: string | null;
  sessionId: string;
  filesPanelEnabled: boolean;
  runtimeUnavailableMessage: string | undefined;
  filesRefreshNonce: number;
  runtimeAccessReady: boolean;
  lifecycleState: string;
  terminalCwd: string | null;
  setTerminalCwd: (cwd: string) => void;
  selectedChildRunId: string | null;
  setSelectedChildRunId: (id: string | null) => void;
  fileChanges: FileChange[];
  fileChangesLoading: boolean;
  fileChangesError: string | null;
  refreshFileChanges: () => Promise<void>;
  selectedDiffFile: string | null;
  setSelectedDiffFile: (path: string) => void;
  canActivateSandbox?: boolean;
  isActivatingSandbox?: boolean;
  onActivateSandbox?: () => void;
  onSandboxGone?: () => void;
}

export function SessionRightPanelContent({
  artifactSelection,
  setArtifactSelection,
  artifactRevision,
  assistantId,
  assistantConversation,
  rightTab,
  setRightTab,
  rightPanelCaps,
  uniqueChangedFiles,
  tasks,
  onStopCommand,
  childRunProjectionError,
  sessionId,
  filesPanelEnabled,
  runtimeUnavailableMessage,
  filesRefreshNonce,
  runtimeAccessReady,
  lifecycleState,
  terminalCwd,
  setTerminalCwd,
  selectedChildRunId,
  setSelectedChildRunId,
  fileChanges,
  fileChangesLoading,
  fileChangesError,
  refreshFileChanges,
  selectedDiffFile,
  setSelectedDiffFile,
  canActivateSandbox = false,
  isActivatingSandbox = false,
  onActivateSandbox,
  onSandboxGone,
}: SessionRightPanelProps) {
  const { t } = useTranslation();
  const enabledTabs = new Set(rightPanelCaps.tabs);
  const [visitedTabs, setVisitedTabs] = useState<Set<SessionRightPanelTab>>(() => new Set([rightTab]));
  useEffect(() => {
    setVisitedTabs(new Set([rightTab]));
  }, [sessionId]);
  useEffect(() => {
    setVisitedTabs((current) => {
      if (current.has(rightTab)) return current;
      const next = new Set(current);
      next.add(rightTab);
      return next;
    });
  }, [rightTab]);
  return (
      <Tabs
        value={rightTab}
        onValueChange={(v) => {
          if (typeof v === 'string') setRightTab(v as SessionRightPanelTab);
        }}
        className="flex h-full min-h-0 flex-col gap-0"
      >
        {/* The line variant owns both the tab-list hairline and the active
            trigger indicator. Local height or pseudo-element offsets would
            compete with the variant-prefixed utilities in `ui/tabs.tsx`, whose
            generated selectors win the cascade. */}
        <TabsList
          variant="line"
          className="w-full min-w-0 max-w-full shrink-0 justify-start gap-0 overflow-x-auto overscroll-x-contain border-b border-border bg-transparent px-2 group-data-[orientation=horizontal]/tabs:h-10 sm:group-data-[orientation=horizontal]/tabs:h-8"
        >
          {rightPanelCaps.tabs.map((tab) => (
            <TabsTrigger
              key={tab}
              value={tab}
              // `flex-none`: the kit's trigger is `flex-1`, an equal split of
              // the strip. This panel narrows to a fifth of the window and two
              // of its labels carry a count — "Agents (12)" needs about 90px
              // with the padding, more than a quarter of the strip at the
              // panel's minimum — so an equal split spills a label over its
              // neighbour. Content-sized tabs are also what the strip's
              // `justify-start` describes.
              className="flex-none px-3 text-xs font-medium tracking-[0.01em]"
            >
              {getRightPanelTabLabel(tab, t, {
                changedFileCount: uniqueChangedFiles,
                runningTaskCount: tasks.runningCount,
              })}
            </TabsTrigger>
          ))}
        </TabsList>
        {/* Render `TabsContent` only for capabilities that also render a
            trigger. Each tab and panel link through `aria-controls` and
            `aria-labelledby`; either side without the other leaves a dangling
            reference. */}
        {enabledTabs.has('artifacts') && (
          <TabsContent value="artifacts" keepMounted={visitedTabs.has('artifacts')} className="min-h-0 min-w-0 flex-1 overflow-hidden">
            <ArtifactPanel
              sessionId={sessionId}
              assistantId={assistantId}
              assistantConversation={assistantConversation}
              selectedId={artifactSelection ?? null}
              onSelect={setArtifactSelection ?? (() => {})}
              refreshSignal={artifactRevision ?? 0}
            />
          </TabsContent>
        )}
        {enabledTabs.has('files') && (
          <TabsContent value="files" keepMounted={visitedTabs.has('files')} className="min-h-0 min-w-0 flex-1 overflow-hidden">
            <SessionFilesPanel
              sessionId={sessionId}
              enabled={filesPanelEnabled}
              disabledMessage={runtimeUnavailableMessage}
              refreshSignal={filesRefreshNonce}
              canActivate={canActivateSandbox}
              activating={isActivatingSandbox}
              onActivate={onActivateSandbox}
              onSandboxGone={onSandboxGone}
            />
          </TabsContent>
        )}
        {enabledTabs.has('browser') && (
          <TabsContent value="browser" keepMounted={visitedTabs.has('browser')} className="min-h-0 min-w-0 flex-1 overflow-hidden">
            <SessionBrowserPanel
              sessionId={sessionId}
              enabled={filesPanelEnabled}
              disabledMessage={runtimeUnavailableMessage}
            />
          </TabsContent>
        )}
        {enabledTabs.has('terminal') && (
          <TabsContent value="terminal" keepMounted={visitedTabs.has('terminal')} className="min-h-0 min-w-0 flex-1 overflow-hidden">
            <TerminalPanel
              sessionId={sessionId}
              enabled={runtimeAccessReady && (lifecycleState === 'ready' || lifecycleState === 'busy')}
              initialCwd={terminalCwd}
              onCwdChange={setTerminalCwd}
              canActivate={canActivateSandbox}
              activating={isActivatingSandbox}
              onActivate={onActivateSandbox}
              onSandboxGone={onSandboxGone}
            />
          </TabsContent>
        )}
        {enabledTabs.has('tasks') && (
          <TabsContent value="tasks" keepMounted={visitedTabs.has('tasks')} className="min-h-0 min-w-0 flex-1 overflow-hidden">
            <TasksPanel
              tasks={tasks}
              selectedChildRunId={selectedChildRunId}
              onSelect={setSelectedChildRunId}
              onStopCommand={onStopCommand}
              projectionError={childRunProjectionError}
            />
          </TabsContent>
        )}
        {enabledTabs.has('diff') && (
          <TabsContent value="diff" keepMounted={visitedTabs.has('diff')} className="min-h-0 min-w-0 flex-1 overflow-hidden">
            {fileChangesError ? (
              <div className="flex flex-col gap-2 p-3">
                <ErrorNote>{t('chat:diff.load_failed')}</ErrorNote>
                <Button variant="outline" size="sm" onClick={() => void refreshFileChanges()}>
                  {t('common:retry')}
                </Button>
              </div>
            ) : fileChangesLoading ? (
              <div role="status" className="p-3 text-sm text-muted-foreground">{t('chat:diff.loading')}</div>
            ) : (
              <DiffPanel fileChanges={fileChanges} selectedFile={selectedDiffFile} onSelectFile={setSelectedDiffFile} />
            )}
          </TabsContent>
        )}
      </Tabs>
  );
}

// Right-side tabbed panel for files, tasks, browser, terminal, diffs, and artifacts. It owns its
// ResizablePanel so the parent only assembles it beside the left pane and the
// handle between them.
export function SessionRightPanel(props: SessionRightPanelProps) {
  return (
    <ResizablePanel defaultSize={30} minSize={20} className="flex min-w-0 flex-col overflow-hidden border-l border-border bg-card/30">
      <SessionRightPanelContent {...props} />
    </ResizablePanel>
  );
}
