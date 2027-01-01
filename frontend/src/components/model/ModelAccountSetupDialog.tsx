import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from '@/router/navigation';
import { KeyRound } from 'lucide-react';

import { Button } from '@/components/ui/button';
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
  onModelAccountPrompt,
  type ModelAccountPromptEvent,
} from './modelAccountPrompt';

function promptCopyKeys(code: string | undefined): {
  titleKey: string;
  titleDefault: string;
  descriptionKey: string;
  descriptionDefault: string;
} {
  switch (code) {
    case 'MODEL_ACCOUNT_SIGN_IN_REQUIRED':
    case 'MODEL_ACCOUNT_PLAN_USAGE_NOT_ENABLED':
      return {
        titleKey: 'agents:model_setup_reauth_title',
        titleDefault: 'Reconnect your model account',
        descriptionKey: 'agents:model_setup_reauth_description',
        descriptionDefault:
          'Your linked model account needs to be reconnected or granted plan usage permission. Open Connections → Models to sign in again.',
      };
    case 'MODEL_ACCOUNT_API_KEY_REJECTED':
      return {
        titleKey: 'agents:model_setup_key_rejected_title',
        titleDefault: 'Check your API key',
        descriptionKey: 'agents:model_setup_key_rejected_description',
        descriptionDefault:
          'The provider rejected the configured API key. Update it or connect another provider in Connections → Models (0% token markup).',
      };
    default:
      return {
        titleKey: 'agents:model_setup_title',
        titleDefault: 'Connect a model to start',
        descriptionKey: 'agents:model_setup_generic_description',
        descriptionDefault:
          'No available model provider is connected yet. Add any API key (DeepSeek, OpenAI, Anthropic, etc.) or your ChatGPT subscription — 0% token markup.',
      };
  }
}

/**
 * Global guided dialog shown whenever an API request returns a missing,
 * expired, or rejected model account error on any route.
 */
export function ModelAccountSetupDialog() {
  const { t } = useTranslation();
  const settings = useOptionalSettings();
  const navigate = useNavigate();
  const [event, setEvent] = useState<ModelAccountPromptEvent | null>(null);

  useEffect(() => onModelAccountPrompt((next) => setEvent(next)), []);

  const close = useCallback(() => setEvent(null), []);

  const openConnections = () => {
    close();
    if (settings) settings.openSettings('connections', 'models');
    else navigate('/?settings=connections&tab=models');
  };

  const copy = promptCopyKeys(event?.code);

  return (
    <Dialog
      open={event !== null}
      onOpenChange={(next) => {
        if (!next) close();
      }}
    >
      <DialogContent
        data-testid="model-account-setup-dialog"
        className="max-w-[calc(100vw-2rem)] sm:max-w-md"
      >
        <DialogHeader className="pr-8">
          <div className="flex items-start gap-3">
            <span
              aria-hidden="true"
              className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-lg bg-muted text-foreground"
            >
              <KeyRound className="size-4" />
            </span>
            <div className="min-w-0 space-y-1.5">
              <DialogTitle className="leading-snug">
                {t(copy.titleKey, { defaultValue: copy.titleDefault })}
              </DialogTitle>
              <DialogDescription className="t-copy">
                {t(copy.descriptionKey, { defaultValue: copy.descriptionDefault })}
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>
        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="outline"
            className="h-10 w-full justify-center sm:h-8 sm:w-auto"
            onClick={close}
          >
            {t('agents:model_setup_cancel', { defaultValue: 'Not now' })}
          </Button>
          <Button
            type="button"
            data-testid="model-account-setup-cta"
            className="h-10 w-full justify-center sm:h-8 sm:w-auto"
            onClick={openConnections}
          >
            {t('agents:model_setup_cta', { defaultValue: 'Connect model account' })}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
