import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link, useNavigate } from '@/router/navigation';
import { X } from 'lucide-react';

import { Button, buttonVariants } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import { useOptionalSettings } from '@/settings';

const DISMISSED_KEY_PREFIX = 'astrabox.agent-home.onboarding-dismissed.';
const DISMISSED_KEY_FALLBACK = 'astrabox.agent-home.onboarding-dismissed';

export function onboardingDismissedKey(userId?: string | null): string {
  const trimmed = typeof userId === 'string' ? userId.trim() : '';
  return trimmed ? `${DISMISSED_KEY_PREFIX}${trimmed}` : DISMISSED_KEY_FALLBACK;
}

function readDismissed(key: string): boolean {
  try {
    return localStorage.getItem(key) === '1';
  } catch {
    return false;
  }
}

function writeDismissed(key: string): void {
  try {
    localStorage.setItem(key, '1');
  } catch {
    /* Storage can be unavailable. */
  }
}

export interface FirstRunOnboardingCardProps {
  userId?: string | null;
  sessionCount: number | null | undefined;
  hasAgents: boolean;
  onStartFirstConversation?: () => void;
  onDismiss?: () => void;
}

/**
 * Compact 3-step quickstart shown on the Agent home page only when the user
 * has zero sessions and has not dismissed the card.
 */
export function FirstRunOnboardingCard({
  userId,
  sessionCount,
  hasAgents,
  onStartFirstConversation,
  onDismiss,
}: FirstRunOnboardingCardProps) {
  const { t } = useTranslation();
  const settings = useOptionalSettings();
  const navigate = useNavigate();
  const storageKey = onboardingDismissedKey(userId);
  const [dismissed, setDismissed] = useState<boolean>(() => readDismissed(storageKey));

  useEffect(() => {
    setDismissed(readDismissed(storageKey));
  }, [storageKey]);

  if (sessionCount !== 0 || dismissed) {
    return null;
  }

  const handleDismiss = () => {
    writeDismissed(storageKey);
    setDismissed(true);
    onDismiss?.();
  };

  return (
    <Card
      size="sm"
      data-testid="first-run-onboarding"
      aria-label={t('agents:onboarding.title')}
      className="gap-3 py-3 shadow-none"
    >
      <CardHeader className="flex flex-row items-start justify-between gap-2 px-3.5 sm:px-4">
        <div className="min-w-0 space-y-0.5">
          <CardTitle className="text-sm leading-snug tracking-[-0.01em]">
            {t('agents:onboarding.title')}
          </CardTitle>
          <CardDescription className="hidden text-xs sm:block">
            {t('agents:onboarding.subtitle')}
          </CardDescription>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          data-testid="onboarding-dismiss"
          aria-label={t('agents:onboarding.dismiss')}
          onClick={handleDismiss}
          className="-mt-1 -mr-1 size-9 shrink-0 text-muted-foreground hover:text-foreground sm:size-7"
        >
          <X className="size-4 sm:size-3.5" />
        </Button>
      </CardHeader>
      <CardContent className="px-3.5 sm:px-4">
        <ol className="grid gap-2 md:grid-cols-3 md:gap-2.5">
          <li className="flex min-w-0 items-center justify-between gap-2.5 rounded-lg border border-border bg-muted/40 px-2.5 py-2 md:flex-col md:items-start md:gap-2.5 md:p-3">
            <div className="flex min-w-0 items-start gap-2">
              <span
                aria-hidden="true"
                className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-astra-tint text-11 font-medium text-astra-fg tabular-nums"
              >
                1
              </span>
              <div className="min-w-0 space-y-0.5">
                <p className="t-label-sm min-w-0 break-words text-foreground">
                  {t('agents:onboarding.step_model_title')}
                </p>
                <p className="hidden t-copy-sm text-muted-foreground sm:block">
                  {t('agents:onboarding.step_model_hint')}
                </p>
              </div>
            </div>
            <Button
              type="button"
              variant="outline"
              size="xs"
              className="min-h-8 shrink-0 px-2.5 sm:min-h-7 md:mt-auto"
              onClick={() => {
                if (settings) settings.openSettings('connections', 'models');
                else navigate('/?settings=connections&tab=models');
              }}
            >
              {t('agents:onboarding.step_model_cta')}
            </Button>
          </li>

          <li className="flex min-w-0 items-center justify-between gap-2.5 rounded-lg border border-border bg-muted/40 px-2.5 py-2 md:flex-col md:items-start md:gap-2.5 md:p-3">
            <div className="flex min-w-0 items-start gap-2">
              <span
                aria-hidden="true"
                className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-astra-tint text-11 font-medium text-astra-fg tabular-nums"
              >
                2
              </span>
              <div className="min-w-0 space-y-0.5">
                <p className="t-label-sm min-w-0 break-words text-foreground">
                  {t('agents:onboarding.step_tools_title')}
                </p>
                <p className="hidden t-copy-sm text-muted-foreground sm:block">
                  {t('agents:onboarding.step_tools_hint')}
                </p>
              </div>
            </div>
            <Link
              to="/manage/agents"
              className={buttonVariants({
                variant: 'outline',
                size: 'xs',
                className: 'min-h-8 shrink-0 px-2.5 sm:min-h-7 md:mt-auto',
              })}
            >
              {t('agents:onboarding.step_tools_cta')}
            </Link>
          </li>

          <li className="flex min-w-0 items-center justify-between gap-2.5 rounded-lg border border-border bg-muted/40 px-2.5 py-2 md:flex-col md:items-start md:gap-2.5 md:p-3">
            <div className="flex min-w-0 items-start gap-2">
              <span
                aria-hidden="true"
                className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-astra-tint text-11 font-medium text-astra-fg tabular-nums"
              >
                3
              </span>
              <div className="min-w-0 space-y-0.5">
                <p className="t-label-sm min-w-0 break-words text-foreground">
                  {t('agents:onboarding.step_chat_title')}
                </p>
                <p className="hidden t-copy-sm text-muted-foreground sm:block">
                  {t('agents:onboarding.step_chat_hint')}
                </p>
              </div>
            </div>
            {hasAgents ? (
              <Button
                type="button"
                variant="default"
                size="xs"
                onClick={onStartFirstConversation}
                className={cn('min-h-8 shrink-0 px-2.5 sm:min-h-7 md:mt-auto')}
              >
                {t('agents:onboarding.step_chat_cta')}
              </Button>
            ) : (
              <span className="shrink-0 text-xs text-muted-foreground md:mt-auto">
                {t('agents:onboarding.step_chat_wait')}
              </span>
            )}
          </li>
        </ol>
      </CardContent>
    </Card>
  );
}
