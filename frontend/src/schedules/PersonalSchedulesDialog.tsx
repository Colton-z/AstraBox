import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { PersonalSchedulesPanel } from '@/settings/PersonalSchedulesPanel';

/**
 * Thin dialog wrapper over `PersonalSchedulesPanel` for standalone callers.
 * The primary entry point now lives inside the unified Settings modal.
 */
export function PersonalSchedulesDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useTranslation();
  const [selectedTitle, setSelectedTitle] = useState<string | null>(null);

  useEffect(() => {
    if (!open) setSelectedTitle(null);
  }, [open]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[90dvh] w-[calc(100%-1rem)] max-w-none flex-col gap-3 overflow-hidden pb-[max(1rem,env(safe-area-inset-bottom))] sm:max-h-[85dvh] sm:w-full sm:max-w-2xl sm:gap-4 sm:pb-4">
        <DialogHeader className="pr-10">
          <DialogTitle className="break-words">
            {selectedTitle || t('misc:personal_schedules.title')}
          </DialogTitle>
          <DialogDescription>{t('misc:personal_schedules.intro')}</DialogDescription>
        </DialogHeader>
        <div className="-mx-1 flex min-h-0 flex-col gap-4 overflow-y-auto overscroll-contain px-1 py-1">
          <PersonalSchedulesPanel
            active={open}
            onClose={() => onOpenChange(false)}
            onTitleChange={setSelectedTitle}
          />
        </div>
      </DialogContent>
    </Dialog>
  );
}
