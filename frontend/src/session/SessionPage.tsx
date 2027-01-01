import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { XIcon } from 'lucide-react';
import { useSessionUserAction } from './hooks/useSessionUserAction';
import { SessionUserAction } from './components/SessionUserAction';
import { useTranslation } from 'react-i18next';
import { useParams, useNavigate } from '@/router/navigation';
import { ResizablePanelGroup, ResizablePanel, ResizableHandle } from '@/components/ui/resizable';
import { Button } from '@/components/ui/button';
import {
  Drawer,
  DrawerBackdrop,
  DrawerClose,
  DrawerContent,
  DrawerHandle,
  DrawerTitle,
} from '@/components/ui/drawer';
import { useIsCompactViewport } from '@/hooks/use-mobile';
import { useSessionLifecycle } from './hooks/useSessionLifecycle';
import { useMarkSessionRead } from './hooks/useMarkSessionRead';
import { useSessionHistory } from './hooks/useSessionHistory';
import { useSessionChat } from './hooks/useSessionChat';
import { useSessionBootstrapEffects } from './hooks/useSessionBootstrapEffects';
import { useComposerInput } from './hooks/useComposerInput';
import { usePendingInteractionDisplay } from './hooks/usePendingInteractionDisplay';
import { usePermissionModeControl } from './hooks/usePermissionModeControl';
import { useSessionModelControl } from './hooks/useSessionModelControl';
import { useSessionTermination } from './hooks/useSessionTermination';
import { useSessionRightPanelState } from './hooks/useSessionRightPanelState';
import { useSessionRefreshEffects } from './hooks/useSessionRefreshEffects';
import { useSessionBanners } from './hooks/useSessionBanners';
import { canActivateSessionSandbox, shouldAutoActivateSessionOnEnter } from './sessionAuthority';
import { isTransientHistoryLoadError } from './sessionPageLoading';
import { doesSessionDetailBelongToRoute } from './sessionBootstrapOwnership';
import type { HistoryWindow } from './historyPages';
import { inputFailure } from './sessionMessages';
import {
  SessionLoadingState,
  SessionUnavailableState,
  SessionHistoryBlockingState,
  SessionHistoryErrorState,
} from './components/SessionBootstrapStates';
import { stopSessionBackgroundTask, stopSessionChildRun } from '../api';
import { computeSessionRunStatus } from './sessionRunStatus';
import { SubagentTranscriptDrawer } from './components/SubagentTranscriptDrawer';
import { SubagentNavigationProvider } from './components/subagentNavigation';
import { useSubagentDrawer } from './hooks/useSubagentDrawer';
import { SessionHeader } from './components/SessionHeader';
import { SessionRetryBanner } from './components/SessionRetryBanner';
import { SessionConversationView } from './components/SessionConversationView';
import { SessionPendingInteractionFooter } from './components/SessionPendingInteractionFooter';
import { SessionTasksLine } from './components/SessionTasksLine';
import { useSessionTasks } from './hooks/useSessionTasks';
import { SessionComposerBox } from './components/SessionComposerBox';
import { SessionRightPanel, SessionRightPanelContent } from './components/SessionRightPanel';
import type { SessionRightPanelTab } from './sessionCapabilities';
import { SessionSendContext, type SessionSendState } from './components/UserMessageStatus';
import { ArtifactNavigationProvider } from '@/artifacts/navigation';
import { useArtifactPanelNavigation } from '@/artifacts/useArtifactPanelNavigation';
import { useFrontendReleaseHold } from '@/hooks/useFrontendReleaseHold';

// ── Outer component: bootstrap ─────────────────────────────────

/**
 * Tracks visual viewport height while an on-screen keyboard shrinks the
 * mobile layout viewport less than the visible area (notably iOS Safari).
 */
function useKeyboardViewportHeight(enabled: boolean): number | null {
  const [height, setHeight] = useState<number | null>(null);
  useEffect(() => {
    if (!enabled || typeof window === 'undefined' || !window.visualViewport) {
      setHeight(null);
      return;
    }
    const vv = window.visualViewport;
    const update = () => {
      const next = Math.round(vv.height);
      setHeight(window.innerHeight - next > 80 ? next : null);
    };
    update();
    vv.addEventListener('resize', update);
    vv.addEventListener('scroll', update);
    return () => {
      vv.removeEventListener('resize', update);
      vv.removeEventListener('scroll', update);
    };
  }, [enabled]);
  return height;
}

/**
 * A conversation opens from its session detail and the newest window of its
 * history; the history's `output_seq` is where the page follows the session's
 * stream from, so nothing that happens after the history was read is missed
 * and nothing in it is shown twice.
 */
export function SessionPage({
  onSessionChanged,
}: {
  onSessionChanged: () => Promise<void>;
}) {
  const { sessionId = '' } = useParams();
  const navigate = useNavigate();

  const lifecycle = useSessionLifecycle(sessionId);
  useMarkSessionRead(sessionId, lifecycle.session?.last_output_at);
  const history = useSessionHistory(sessionId);
  const retryInitialLoad = useCallback(async () => {
    await Promise.allSettled([
      lifecycle.refresh({ force: true }),
      history.refetch(),
    ]);
  }, [history, lifecycle]);

  const detailBelongsToRoute = doesSessionDetailBelongToRoute(sessionId, lifecycle.session);
  const effectiveSession = detailBelongsToRoute ? lifecycle.session : null;
  const effectiveLifecycleState =
    detailBelongsToRoute || lifecycle.lifecycleState === 'error'
      ? lifecycle.lifecycleState
      : 'loading';

  useSessionBootstrapEffects({
    sessionId,
    effectiveSession,
    lifecycle,
    onSessionChanged,
  });

  if (effectiveLifecycleState === 'loading') {
    return <SessionLoadingState />;
  }

  if (!effectiveSession) {
    const loadError = String(lifecycle.error ?? '').trim();
    return (
      <SessionUnavailableState
        loadError={loadError}
        onRetry={() => { void lifecycle.refresh({ force: true }); }}
      />
    );
  }

  const window = history.ownerSessionId === sessionId ? history.window : null;
  if (!window) {
    if (history.error && !isTransientHistoryLoadError(history.error)) {
      return <SessionHistoryErrorState historyError={history.error} onRetry={() => { void retryInitialLoad(); }} />;
    }
    return <SessionHistoryBlockingState historyError={history.error} />;
  }
  if (window.outputSeq === null) {
    return (
      <SessionHistoryErrorState
        historyError="SESSION_HISTORY_POSITION_MISSING: the history page carried no output_seq"
        onRetry={() => { void retryInitialLoad(); }}
      />
    );
  }

  return (
    <SessionPageReady
      key={sessionId}
      sessionId={sessionId}
      history={{ ...window, outputSeq: window.outputSeq }}
      session={effectiveSession}
      lifecycleState={effectiveLifecycleState}
      lifecycleError={lifecycle.error}
      lifecycleDetailStale={lifecycle.detailStale}
      recovering={lifecycle.recovering}
      refresh={lifecycle.refresh}
      terminate={lifecycle.terminate}
      endConversation={lifecycle.endConversation}
      recover={lifecycle.recover}
      onSessionChanged={onSessionChanged}
      navigate={navigate}
    />
  );
}

// ── Inner component: orchestration ─────────────────────────────

function SessionPageReady({
  sessionId,
  history,
  session,
  lifecycleState,
  lifecycleError,
  lifecycleDetailStale,
  recovering,
  refresh,
  terminate,
  endConversation,
  recover,
  onSessionChanged,
  navigate,
}: {
  sessionId: string;
  history: HistoryWindow & { outputSeq: number };
  session: NonNullable<ReturnType<typeof useSessionLifecycle>['session']>;
  lifecycleState: string;
  lifecycleError: string | null;
  lifecycleDetailStale: boolean;
  recovering: boolean;
  refresh: ReturnType<typeof useSessionLifecycle>['refresh'];
  terminate: () => Promise<void>;
  endConversation: () => Promise<void>;
  recover: () => Promise<void>;
  onSessionChanged: () => Promise<void>;
  navigate: ReturnType<typeof useNavigate>;
}) {
  const { t } = useTranslation();
  const isCompactViewport = useIsCompactViewport();
  const keyboardViewportHeight = useKeyboardViewportHeight(isCompactViewport);
  const [mobilePanelOpen, setMobilePanelOpen] = useState(false);
  useEffect(() => {
    if (!isCompactViewport) setMobilePanelOpen(false);
  }, [isCompactViewport]);
  // ── Permission mode ──────────────────────────────────────────
  const {
    permissionMode,
    modeSwitching,
    canChangePermissionMode,
    cyclePermissionMode,
    selectPermissionMode,
    hasPermissionModes,
  } = usePermissionModeControl({
    sessionId,
    initialPermissionMode: session.permission_mode ?? undefined,
    availableModes: session.engine_capabilities?.permission_modes ?? [],
    lifecycleState,
  });

  // ── The conversation ─────────────────────────────────────────
  const artifacts = useArtifactPanelNavigation(history.messages, () => {
    setRightTab('artifacts');
    if (isCompactViewport) setMobilePanelOpen(true);
  });
  const chat = useSessionChat({
    sessionId,
    session,
    history,
    refresh,
    onSessionChanged: () => { void onSessionChanged(); },
    onArtifactAppeared: artifacts.appeared,
  });
  const { messages, isWorking, isSending, isStopping } = chat;
  const isAgentRuntimeDeleted =
    session.agent_state === 'DELETING' || session.agent_state === 'DELETED';
  const isTerminated = session.state === 'TERMINATED' || session.state === 'DELETED'
    || lifecycleState === 'terminated' || lifecycleState === 'deleted'
    || isAgentRuntimeDeleted;

  const currentSandboxId = session.sandbox_id ?? null;
  const [goneSandboxId, setGoneSandboxId] = useState<string | null>(null);
  const sandboxGoneDetected = Boolean(
    goneSandboxId !== null
    && ((currentSandboxId !== null && currentSandboxId === goneSandboxId)
      || (currentSandboxId === null && goneSandboxId === '__missing__'))
    && !session.runtime_unavailable,
  );
  const handleSandboxGone = useCallback(() => {
    setGoneSandboxId(currentSandboxId ?? '__missing__');
    void refresh({ force: true });
  }, [currentSandboxId, refresh]);
  const [activationStarted, setActivationStarted] = useState(false);
  useEffect(() => {
    if (!recovering && lifecycleState !== 'creating') {
      setActivationStarted(false);
    }
  }, [lifecycleState, recovering]);

  // ── Pending interaction ──────────────────────────────────────
  const {
    visiblePendingInteraction, hasPendingInteraction, pendingToolCallId,
    pendingConversationScrollKey,
  } = usePendingInteractionDisplay({
    messages,
    pendingInteraction: chat.pendingInteraction,
    isTerminated,
  });

  // The receipt of a send and the session's next state arrive on different
  // reads. For the moment between them nothing says the message is on its
  // way, so the send is remembered until the session reports what it did.
  const [justSent, setJustSent] = useState(false);
  useEffect(() => {
    if (isSending) {
      setJustSent(true);
      return;
    }
    const timer = window.setTimeout(() => setJustSent(false), 1500);
    return () => window.clearTimeout(timer);
  }, [isSending]);
  useEffect(() => {
    if (isWorking || lifecycleState === 'creating') setJustSent(false);
  }, [isWorking, lifecycleState]);

  const onItsWay = isSending || justSent || chat.heldInputIds.size > 0;

  // ── Header and send capability ───────────────────────────────
  const {
    transparentlyRecoverable, canSendNow, canQueueMessage,
    canSend, headerStatusLabel, headerIsLive, headerTone, headerRunState,
  } = computeSessionRunStatus({
    session,
    lifecycleState,
    isTerminated,
    hasPendingInteraction,
    // A message the session has accepted and not yet handed to a runtime is
    // still on its way; between its acceptance and the session starting, the
    // header would otherwise fall back to Ready for a moment.
    isSending: onItsWay && lifecycleState !== 'creating',
    isWorking,
    isStopping,
    t,
  });
  // Runtime startup/recovery and prerequisite-related refusals ask the gate
  // again, except a start that binds a new box with a serving runtime, which
  // checked the prerequisites itself (see useSessionUserAction). Ordinary response
  // activity does not invalidate this status read.
  const userActionInvalidation = useMemo(() => JSON.stringify([
    session.state === 'CREATING', session.runtime_unavailable === true, session.sandbox_id ?? null,
    ...[...chat.unsent].filter(([, entry]) => entry.userAction).map(([id]) => id),
    ...messages.filter((message) => inputFailure(message)?.user_action).map((message) => message.id),
  ]), [session.state, session.runtime_unavailable, session.sandbox_id, chat.unsent, messages]);
  const prerequisite = useSessionUserAction(sessionId, session.user_id ?? '', userActionInvalidation, !isTerminated, {
    starting: session.state === 'CREATING',
    serving: !isTerminated && session.state !== 'RECOVERY_REQUIRED'
      && session.runtime_unavailable !== true && Boolean(session.sandbox_id),
    sandboxId: session.sandbox_id ?? null,
  });
  const composerCanSend = prerequisite.ready && canSend;

  // ── Composer input (draft, slash commands, history, keydown) ─
  const {
    draft, setDraft, hasSlashCommands, showSlashPopup, filteredSlashCommands, slashPopupIndex,
    slashPopupRef, acceptSlashCommand, handleKeyDown, submitText,
  } = useComposerInput({
    sessionId,
    messages,
    slashCommandDetails: session.slash_command_details,
    canSend: composerCanSend,
    sendMessage: chat.sendMessage,
    canChangePermissionMode,
    cyclePermissionMode,
  });

  const stopGeneration = useCallback(async () => {
    await chat.handleStopGeneration();
  }, [chat]);

  const sendLabel = isTerminated
    ? t('chat:status.terminated')
    : canQueueMessage && !canSendNow ? t('chat:composer.queue') : t('chat:composer.send');

  const sendState = useMemo<SessionSendState>(() => ({
    unsent: chat.unsent,
    heldInputIds: chat.heldInputIds,
    resentMessageIds: chat.resentMessageIds,
    canSend: composerCanSend,
    retryUnsent: chat.retryUnsent,
    removeUnsent: chat.removeUnsent,
    sendAgain: chat.sendAgain,
  }), [chat.heldInputIds, chat.removeUnsent, chat.resentMessageIds, chat.retryUnsent, chat.sendAgain, chat.unsent, composerCanSend]);

  // ── Terminate / delete ───────────────────────────────────────
  const { isAgentChat, isAssistantConversation, terminateLoading, handleTerminate, handleEndConversation } = useSessionTermination({
    session,
    lifecycleState,
    terminate,
    endConversation,
    onSessionChanged,
    navigate,
  });

  // ── Session model switching ──────────────────────────────────
  const modelControl = useSessionModelControl({
    sessionId,
    initialModel: session.model_name,
    isAgentChat,
    lifecycleState,
    isTerminated,
    isWorking,
    isSending: onItsWay && lifecycleState !== 'creating',
    hasPendingInteraction,
    onModelChanged: () => { void refresh({ force: true }); },
  });

  // A prompt being typed is not something a release may take away.
  useFrontendReleaseHold(draft.trim().length > 0);

  // ── Auto-refresh (files panel when work ends; manual-refresh event) ─
  const { filesRefreshNonce } = useSessionRefreshEffects({
    working: isWorking || isSending,
    handleRehydrate: chat.rehydrate,
  });

  // ── Right-panel derived state (tabs, diff data, availability) ─
  const {
    rightPanelCaps, fileChanges, rightTab, setRightTab, selectedDiffFile, setSelectedDiffFile,
    uniqueChangedFiles, runtimeAccessReady, filesPanelEnabled, runtimeUnavailableMessage,
    terminalCwd, setTerminalCwd, fileChangesLoading, fileChangesError, refreshFileChanges,
  } = useSessionRightPanelState({
    session,
    messages,
    lifecycleState,
    working: isWorking,
    sandboxGoneDetected,
    t,
  });

  const openRightTab = useCallback((tab: SessionRightPanelTab) => {
    setRightTab(tab);
    if (isCompactViewport) setMobilePanelOpen(true);
  }, [isCompactViewport, setRightTab]);

  // ── Subagent (Agent / Task tool) registry + overlay drawer ──
  const {
    subagentRegistry,
    projectionError: childRunProjectionError,
    refreshChildRuns,
    selectedChildRunId,
    setSelectedChildRunId,
    openSubagent,
  } = useSubagentDrawer({
    sessionId,
    childRunRevision: chat.childRunRevision,
    rightPanelCaps,
    setRightTab,
    working: isWorking,
    hasPendingInteraction,
  });

  const handleSelectChildRunFromPanel = useCallback((id: string | null) => {
    setSelectedChildRunId(id);
    if (id && isCompactViewport) setMobilePanelOpen(false);
  }, [isCompactViewport, setSelectedChildRunId]);

  const sessionTasks = useSessionTasks(session.background_tasks ?? [], subagentRegistry);
  const stopCommand = async (taskId: string) => {
    await stopSessionBackgroundTask(session.session_id, taskId);
    void refresh().catch(() => {});
  };

  // ── Banners ──────────────────────────────────────────────────
  const {
    showRuntimeUnavailableBanner, showSessionLastError, showRecoverButton,
    showBanner, bannerErrorMessage, showTransientBackendMessage,
  } = useSessionBanners({
    session,
    hasPendingInteraction,
    lifecycleDetailStale,
    isTerminated,
    transparentlyRecoverable,
    isAssistantConversation,
    lifecycleError,
    streamTrouble: chat.streamTrouble,
    isWorking,
    isSending,
  });

  const canActivateSandbox = canActivateSessionSandbox({
    session,
    lifecycleState,
    isTerminated,
    isAgentRuntimeDeleted,
    hasPendingInteraction,
    sandboxGoneDetected,
  });
  const isActivatingSandbox = recovering || (activationStarted && lifecycleState === 'creating');
  const handleActivate = useCallback(() => {
    setActivationStarted(true);
    void recover();
  }, [recover]);

  const initialAutoActivateCheckedRef = useRef(false);
  useEffect(() => {
    if (initialAutoActivateCheckedRef.current) return;
    initialAutoActivateCheckedRef.current = true;
    if (
      shouldAutoActivateSessionOnEnter({
        session,
        lifecycleState,
        isTerminated,
        isAgentRuntimeDeleted,
        hasPendingInteraction,
        isStreaming: isWorking || isSending,
        isSubmitted: onItsWay,
      })
    ) {
      handleActivate();
    }
  }, [
    handleActivate,
    hasPendingInteraction,
    isAgentRuntimeDeleted,
    isSending,
    isTerminated,
    isWorking,
    lifecycleState,
    onItsWay,
    session,
  ]);

  // ── Render ───────────────────────────────────────────────────

  const workspaceBadgeCount = sessionTasks.runningCount + uniqueChangedFiles;
  const rightPanelProps = {
    artifactSelection: artifacts.selectedId,
    setArtifactSelection: artifacts.setSelectedId,
    artifactRevision: artifacts.revision,
    assistantId: session.assistant_id,
    assistantConversation: isAssistantConversation,
    rightTab,
    setRightTab,
    rightPanelCaps,
    uniqueChangedFiles,
    tasks: sessionTasks,
    onStopCommand: stopCommand,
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
    setSelectedChildRunId: handleSelectChildRunFromPanel,
    fileChanges,
    fileChangesLoading,
    fileChangesError,
    refreshFileChanges,
    selectedDiffFile,
    setSelectedDiffFile,
    canActivateSandbox,
    isActivatingSandbox,
    onActivateSandbox: handleActivate,
    onSandboxGone: handleSandboxGone,
  };

  const chatColumn = (
    <>
      <SessionHeader
        session={session}
        headerIsLive={headerIsLive}
        headerTone={headerTone}
        headerStatusLabel={headerStatusLabel}
        headerRunState={headerRunState}
        showRuntimeUnavailableBanner={showRuntimeUnavailableBanner}
        showSessionLastError={showSessionLastError}
        isAssistantConversation={isAssistantConversation}
        isAgentChat={isAgentChat}
        isTerminated={isTerminated}
        lifecycleState={lifecycleState}
        terminateLoading={terminateLoading}
        handleEndConversation={handleEndConversation}
        handleTerminate={handleTerminate}
        showRecoverButton={showRecoverButton}
        handleRecover={() => { void recover(); }}
        showActivateButton={!showRecoverButton && (canActivateSandbox || isActivatingSandbox)}
        isActivating={isActivatingSandbox}
        handleActivate={handleActivate}
        showWorkspaceToggle={isCompactViewport}
        workspaceBadgeCount={workspaceBadgeCount}
        onOpenWorkspace={() => setMobilePanelOpen(true)}
        displayModel={modelControl.currentModel}
      />

      {showBanner && (
        <SessionRetryBanner
          showTransientBackendMessage={showTransientBackendMessage}
          bannerErrorMessage={bannerErrorMessage}
        />
      )}

      {/* `SubagentTranscriptDrawer` is positioned against this wrapper so it
          covers only `SessionConversationView`. The composer and pending-
          interaction footer remain outside the overlay and usable. */}
      <div className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <SessionConversationView
          sessionId={sessionId}
          messages={messages}
          isWorking={isWorking || isSending}
          startingLabel={lifecycleState === 'creating' ? headerStatusLabel : undefined}
          pendingToolCallId={pendingToolCallId}
          writingMessageId={chat.writingMessageId}
          hasPendingInteraction={hasPendingInteraction}
          pendingConversationScrollKey={pendingConversationScrollKey}
          firstItemIndex={chat.firstItemIndex}
          hasMore={chat.hasMore}
          loadingMore={chat.loadingMore}
          loadMoreError={chat.loadMoreError}
          onLoadOlder={chat.loadOlder}
          assistantId={isAssistantConversation ? session.assistant_id : null}
        />
        <SubagentTranscriptDrawer
          sessionId={sessionId}
          refreshRevision={chat.childRunRevision}
          childRunId={selectedChildRunId}
          entry={
            selectedChildRunId
              ? subagentRegistry.getAgent(selectedChildRunId)
              : undefined
          }
          onClose={() => setSelectedChildRunId(null)}
          onStopChildRun={async (childRunId) => {
            await stopSessionChildRun(session.session_id, childRunId);
            void refreshChildRuns().catch(() => {});
          }}
        />
      </div>

      {visiblePendingInteraction ? (
        <SessionPendingInteractionFooter
          interaction={visiblePendingInteraction}
          submitting={chat.interactionSubmitting}
          onSubmit={chat.handleInteractionSubmit}
          isInterruptSettling={isStopping}
          onStop={stopGeneration}
          permissionMode={permissionMode}
          permissionModes={session.engine_capabilities?.permission_modes ?? []}
          showPermissionMode={hasPermissionModes}
          canChangePermissionMode={canChangePermissionMode}
          modeSwitching={modeSwitching}
          cyclePermissionMode={cyclePermissionMode}
          selectPermissionMode={selectPermissionMode}
        />
      ) : (
        <SessionComposerBox
          userAction={<>
            <SessionUserAction gate={prerequisite} />
            <SessionTasksLine
              count={sessionTasks.runningCount}
              onOpen={() => openRightTab('tasks')}
            />
          </>}
          sessionId={sessionId}
          hasSlashCommands={hasSlashCommands}
          showSlashPopup={showSlashPopup}
          slashPopupRef={slashPopupRef}
          filteredSlashCommands={filteredSlashCommands}
          slashPopupIndex={slashPopupIndex}
          acceptSlashCommand={acceptSlashCommand}
          submitText={submitText}
          submitLabel={sendLabel}
          draft={draft}
          setDraft={setDraft}
          handleKeyDown={handleKeyDown}
          canSend={composerCanSend}
          isTerminated={isTerminated}
          isStreaming={isWorking}
          isSubmitted={onItsWay}
          hasPendingInteraction={hasPendingInteraction}
          permissionMode={permissionMode}
          permissionModes={session.engine_capabilities?.permission_modes ?? []}
          showPermissionMode={hasPermissionModes}
          canChangePermissionMode={canChangePermissionMode}
          modeSwitching={modeSwitching}
          cyclePermissionMode={cyclePermissionMode}
          selectPermissionMode={selectPermissionMode}
          isInterruptSettling={isStopping}
          wrappedStopGeneration={stopGeneration}
          modelPicker={isAgentChat && !isTerminated ? {
            currentModel: modelControl.currentModel,
            defaultModel: modelControl.defaultModel,
            models: modelControl.models,
            allowCustom: modelControl.allowCustom,
            modelsError: modelControl.modelsError,
            modelsLoading: modelControl.modelsLoading,
            canSwitch: modelControl.canSwitchModel,
            isBusy: modelControl.isBusy,
            switching: modelControl.modelSwitching,
            onSelect: modelControl.selectModel,
            onOpen: () => { void modelControl.reloadModels(); },
          } : undefined}
        />
      )}
    </>
  );

  return (
    <ArtifactNavigationProvider open={artifacts.open} setComposer={setDraft}>
    <SubagentNavigationProvider openSubagent={openSubagent} agents={subagentRegistry.agents}>
    <SessionSendContext.Provider value={sendState}>
    {isCompactViewport ? (
      <div
        id="run-view"
        data-testid="run-view"
        style={keyboardViewportHeight !== null ? { height: `${keyboardViewportHeight}px` } : undefined}
        className="relative flex h-full max-h-dvh min-h-0 min-w-0 flex-col overflow-hidden"
      >
        {chatColumn}
        <Drawer open={mobilePanelOpen} onOpenChange={(next) => setMobilePanelOpen(next)} side="bottom">
          <DrawerBackdrop />
          <DrawerContent
            data-testid="session-workspace-drawer"
            className="flex h-[85dvh] max-h-[85dvh] min-w-0 flex-col overflow-hidden pb-[env(safe-area-inset-bottom)]"
          >
            <DrawerHandle aria-label={t('chat:header.open_workspace')} />
            <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border px-3 py-2 sm:px-4">
              <DrawerTitle className="min-w-0 truncate text-sm font-medium">{t('chat:header.open_workspace')}</DrawerTitle>
              <DrawerClose
                render={(closeProps) => (
                  <Button
                    {...(closeProps as React.ComponentProps<typeof Button>)}
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    className="size-9 shrink-0 sm:size-7"
                    aria-label={t('chat:header.close_workspace')}
                  />
                )}
              >
                <XIcon className="size-4" />
              </DrawerClose>
            </div>
            <div className="min-h-0 min-w-0 flex-1 overflow-hidden">
              <SessionRightPanelContent {...rightPanelProps} />
            </div>
          </DrawerContent>
        </Drawer>
      </div>
    ) : (
      /* react-resizable-panels' Group overwrites a data-testid prop with its
          own `id ?? useId()` — the id prop is therefore the only way to get a
          stable data-testid="run-view" into the DOM (the e2e anchor). */
      <ResizablePanelGroup orientation="horizontal" className="h-full" id="run-view">
        <ResizablePanel defaultSize={70} minSize={30} className="relative flex min-w-0 flex-col overflow-hidden">
          {chatColumn}
        </ResizablePanel>

        <ResizableHandle withHandle />

        <SessionRightPanel {...rightPanelProps} />
      </ResizablePanelGroup>
    )}
    </SessionSendContext.Provider>
    </SubagentNavigationProvider>
    </ArtifactNavigationProvider>
  );
}
