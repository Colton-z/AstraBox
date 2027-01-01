import { ReadingColumn } from '@/components/shell';
import { PendingInteractionCard } from '../../components/Composer';
import { PENDING_INTERACTION_PANEL_BODY_CLASS } from '../../components/pendingInteractionLayout';
import type { InteractionResponse, PendingInteraction, PermissionMode } from '../../types';
import { PermissionModeStripInline } from './PermissionModeStrip';
import { StopGenerationButton } from './StopGenerationButton';

// Footer shown in place of the composer while the agent is blocked on a
// pending interaction.
export function SessionPendingInteractionFooter({
  interaction,
  submitting,
  onSubmit,
  isInterruptSettling,
  onStop,
  permissionMode,
  permissionModes,
  showPermissionMode,
  canChangePermissionMode,
  modeSwitching,
  cyclePermissionMode,
  selectPermissionMode,
}: {
  interaction: PendingInteraction;
  submitting: boolean;
  onSubmit: (response: InteractionResponse) => Promise<void>;
  isInterruptSettling: boolean;
  onStop: () => Promise<void>;
  permissionMode: PermissionMode;
  permissionModes: readonly PermissionMode[];
  showPermissionMode: boolean;
  canChangePermissionMode: boolean;
  modeSwitching: boolean;
  cyclePermissionMode: () => Promise<void>;
  selectPermissionMode: (mode: string) => Promise<void>;
}) {
  return (
    // The border and the ground run the width of the pane; what a reader acts
    // on is capped and centred on the transcript's column, the way the
    // composer this replaces is (ReadingColumn).
    <div data-testid="pending-interaction-panel" className="shrink-0 border-t border-border bg-background">
      <ReadingColumn className={`${PENDING_INTERACTION_PANEL_BODY_CLASS} max-h-[min(76dvh,38rem)] pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-3 sm:max-h-[min(65vh,36rem)] sm:py-3`}>
        <PendingInteractionCard
          interaction={interaction}
          submitting={submitting}
          onSubmit={onSubmit}
          variant="composer"
          stopControl={(
            <StopGenerationButton
              className="size-10 shrink-0 sm:size-8"
              disabled={isInterruptSettling}
              status="submitted"
              isStopping={isInterruptSettling}
              onStop={() => { void onStop(); }}
            />
          )}
        />
        {showPermissionMode && (
          <div className="flex shrink-0 items-center justify-end gap-2">
            <PermissionModeStripInline
              permissionMode={permissionMode}
              permissionModes={permissionModes}
              canChange={canChangePermissionMode}
              modeSwitching={modeSwitching}
              onSelect={selectPermissionMode}
            />
          </div>
        )}
      </ReadingColumn>
    </div>
  );
}
