import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertCircle } from 'lucide-react';

import { probeAuthSession } from '@/api';
import { Button, buttonVariants } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { useOptionalSettings } from '@/settings/SettingsContext';
import {
  emitQuotaExceeded,
  onQuotaExceeded,
  sanitizeSafeBillingUrl,
  type QuotaExceededEvent,
} from './quota';

export function useQuotaUpgrade() {
  const [event, setEvent] = useState<QuotaExceededEvent | null>(null);

  useEffect(() => onQuotaExceeded((next) => setEvent(next)), []);

  const close = useCallback(() => setEvent(null), []);

  return {
    open: event !== null,
    event,
    close,
    trigger: emitQuotaExceeded,
  };
}

function quotaCopyKeys(code: string | undefined): { titleKey: string; descriptionKey: string } {
  switch (code) {
    case 'CREDITS_EXHAUSTED':
      return {
        titleKey: 'shell:quota_upgrade.title_credits',
        descriptionKey: 'shell:quota_upgrade.desc_credits',
      };
    case 'CONCURRENT_SANDBOX_LIMIT':
      return {
        titleKey: 'shell:quota_upgrade.title_sandbox',
        descriptionKey: 'shell:quota_upgrade.desc_sandbox',
      };
    case 'QUOTA_EXCEEDED':
      return {
        titleKey: 'shell:quota_upgrade.title_quota',
        descriptionKey: 'shell:quota_upgrade.desc_quota',
      };
    default:
      return {
        titleKey: 'shell:quota_upgrade.title_default',
        descriptionKey: 'shell:quota_upgrade.desc_default',
      };
  }
}

/**
 * Global dialog shown when an API request fails with HTTP 402 or a quota limit code.
 * Only same-origin relative billing paths starting with a single `/` are rendered as links.
 */
export function QuotaUpgradeDialog({
  sessionBillingUrl,
}: {
  sessionBillingUrl?: string | null;
}) {
  const { t } = useTranslation();
  const settings = useOptionalSettings();
  const { open, event, close } = useQuotaUpgrade();
  const [probedBillingUrl, setProbedBillingUrl] = useState<string | null>(null);

  const hasCloudBillingSection = Boolean(
    settings?.settingsExtension?.sections.some((section) => section.id === 'billing'),
  );
  const contextBillingUrl = settings ? sanitizeSafeBillingUrl(settings.authLinks?.billing) : null;
  const eventBillingUrl = sanitizeSafeBillingUrl(event?.billingUrl);
  const explicitSessionUrl =
    sessionBillingUrl === undefined ? undefined : sanitizeSafeBillingUrl(sessionBillingUrl);

  useEffect(() => {
    if (!open || settings !== null || eventBillingUrl || explicitSessionUrl !== undefined) return;
    const controller = new AbortController();
    void probeAuthSession(controller.signal)
      .then((probe) => {
        if (controller.signal.aborted) return;
        const link = probe.mode === 'signed-in' ? sanitizeSafeBillingUrl(probe.links?.billing) : null;
        setProbedBillingUrl(link);
      })
      .catch(() => {
        if (!controller.signal.aborted) setProbedBillingUrl(null);
      });
    return () => controller.abort();
  }, [open, settings, eventBillingUrl, explicitSessionUrl]);

  const billingUrl =
    eventBillingUrl
    ?? (explicitSessionUrl !== undefined
      ? explicitSessionUrl
      : settings !== null
        ? contextBillingUrl
        : probedBillingUrl);
  const hasUpgradeAction = hasCloudBillingSection || Boolean(billingUrl);
  const { titleKey, descriptionKey } = quotaCopyKeys(event?.code);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) close();
      }}
    >
      <DialogContent
        data-testid="quota-upgrade-dialog"
        className="max-w-[calc(100vw-2rem)] sm:max-w-md"
      >
        <DialogHeader className="pr-8">
          <div className="flex items-start gap-3">
            <span
              aria-hidden="true"
              className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-citrine-tint text-citrine-fg"
            >
              <AlertCircle className="size-4" />
            </span>
            <div className="min-w-0 space-y-1.5">
              <DialogTitle className="leading-snug">{t(titleKey)}</DialogTitle>
              <DialogDescription className="t-copy">{t(descriptionKey)}</DialogDescription>
            </div>
          </div>
        </DialogHeader>
        {!hasUpgradeAction && (
          <p
            data-testid="quota-admin-hint"
            className="rounded-lg border border-border bg-muted/50 px-3 py-2.5 text-xs leading-relaxed text-muted-foreground"
          >
            {t('shell:quota_upgrade.admin_hint')}
          </p>
        )}
        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="outline"
            className="h-10 w-full justify-center sm:h-8 sm:w-auto"
            onClick={close}
          >
            {t('common:close')}
          </Button>
          {hasCloudBillingSection ? (
            <Button
              type="button"
              data-testid="quota-billing-link"
              className="h-10 w-full justify-center sm:h-8 sm:w-auto"
              onClick={() => {
                close();
                settings?.openSettings('billing');
              }}
            >
              {t('shell:quota_upgrade.action_billing')}
            </Button>
          ) : billingUrl ? (
            <a
              href={billingUrl}
              data-testid="quota-billing-link"
              className={buttonVariants({
                variant: 'default',
                className: 'h-10 w-full justify-center sm:h-8 sm:w-auto',
              })}
            >
              {t('shell:quota_upgrade.action_billing')}
            </a>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
