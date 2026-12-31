import { useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Check, ChevronDown, Cpu, Search } from 'lucide-react';
import { useNavigate } from '@/router/navigation';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import { Input } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { useOptionalSettings } from '@/settings';
import type { SessionModelOption } from '@/types';

const BYOK_MODEL_REF_RE = /^byok\/[^/]+\/(.+)$/;
const CHATGPT_MODEL_REF_RE = /^chatgpt\/[^/]+\/(.+)$/;
const ANTHROPIC_MODEL_REF_RE = /^anthropic\/[^/]+\/(.+)$/;

export function isByokModelRef(modelId: string): boolean {
  return BYOK_MODEL_REF_RE.test(modelId.trim());
}

export function isChatgptModelRef(modelId: string): boolean {
  return CHATGPT_MODEL_REF_RE.test(modelId.trim());
}

export function isAnthropicModelRef(modelId: string): boolean {
  return ANTHROPIC_MODEL_REF_RE.test(modelId.trim());
}

export function formatModelDisplayLabel(
  modelId: string,
  models: readonly SessionModelOption[] = [],
): string {
  const trimmed = modelId.trim();
  const matched = models.find((m) => m.id === trimmed);
  if (matched?.display_name && matched.display_name !== trimmed) {
    return matched.display_name;
  }
  const byokMatch = BYOK_MODEL_REF_RE.exec(trimmed);
  if (byokMatch) {
    return byokMatch[1];
  }
  const chatgptMatch = CHATGPT_MODEL_REF_RE.exec(trimmed);
  if (chatgptMatch) {
    return chatgptMatch[1];
  }
  const anthropicMatch = ANTHROPIC_MODEL_REF_RE.exec(trimmed);
  if (anthropicMatch) {
    return anthropicMatch[1];
  }
  return matched?.display_name || trimmed;
}

export function ModelPickerPill({
  currentModel,
  defaultModel,
  models,
  allowCustom,
  modelsError,
  modelsLoading,
  canSwitch,
  isBusy,
  switching,
  onSelect,
  onOpen,
}: {
  currentModel: string | null;
  defaultModel: string | null;
  models: SessionModelOption[];
  allowCustom: boolean;
  modelsError: string | null;
  modelsLoading: boolean;
  canSwitch: boolean;
  isBusy: boolean;
  switching: boolean;
  onSelect: (modelName: string) => Promise<void>;
  onOpen?: () => void;
}) {
  const { t } = useTranslation();
  const settings = useOptionalSettings();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');

  const displayLabel = useMemo(() => {
    if (switching) return t('chat:model_picker.switching');
    if (!currentModel) return t('chat:model_picker.choose');
    return formatModelDisplayLabel(currentModel, models);
  }, [currentModel, models, switching, t]);

  const trimmedQuery = query.trim();
  const filteredModels = useMemo(() => {
    if (!trimmedQuery) return models;
    const q = trimmedQuery.toLowerCase();
    return models.filter(
      (m) => m.id.toLowerCase().includes(q) || m.display_name.toLowerCase().includes(q),
    );
  }, [models, trimmedQuery]);

  const showSearch = models.length > 6 || allowCustom;
  const canUseCustom =
    allowCustom
    && Boolean(trimmedQuery)
    && !/\s/.test(trimmedQuery)
    && !models.some((m) => m.id === trimmedQuery);

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (next) {
      setQuery('');
      if (models.length === 0 || modelsError) {
        onOpen?.();
      }
    }
  };

  const choose = (modelId: string) => {
    setOpen(false);
    setQuery('');
    void onSelect(modelId);
  };

  const triggerTitle = isBusy
    ? t('chat:model_picker.busy_hint')
    : currentModel
      ? formatModelDisplayLabel(currentModel, models)
      : t('chat:model_picker.choose');

  const disabled = !canSwitch && !open;

  return (
    <div className="flex min-w-0 items-center text-11">
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger
          disabled={disabled}
          render={(props) => (
            <button
              {...props}
              type="button"
              data-testid="session-model-picker"
              aria-label={t('chat:model_picker.choose')}
              title={triggerTitle}
              disabled={disabled}
              className={cn(
                "inline-flex min-h-8 max-w-[160px] min-w-0 items-center gap-1 rounded-full border border-border bg-background/60 px-2.5 py-1 font-medium text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-0 sm:max-w-[210px] sm:px-2 sm:py-0.5",
                props.className,
              )}
            />
          )}
        >
          <Cpu className="size-3 shrink-0 opacity-70" aria-hidden />
          <span className="min-w-0 truncate">{displayLabel}</span>
          <ChevronDown className="size-3 shrink-0 opacity-60" aria-hidden />
        </PopoverTrigger>
        <PopoverContent
          data-testid="session-model-menu"
          side="top"
          align="start"
          sideOffset={8}
          collisionPadding={12}
          className="w-[min(20rem,calc(100vw-1.5rem))] gap-2 p-2"
        >
          {showSearch && (
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input
                data-testid="session-model-search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder={t('chat:model_picker.search_placeholder')}
                className="h-9 pl-8 text-base sm:h-8 sm:text-xs"
              />
            </div>
          )}
          <div className="flex max-h-[min(16rem,45dvh)] flex-col gap-0.5 overflow-y-auto overscroll-contain sm:max-h-64">
            {modelsLoading && models.length === 0 ? (
              <div className="px-2 py-3 text-center text-xs text-muted-foreground">
                {t('chat:model_picker.loading')}
              </div>
            ) : filteredModels.length === 0 && !canUseCustom ? (
              <div className="px-2 py-3 text-center text-xs text-muted-foreground">
                {t('chat:model_picker.empty')}
              </div>
            ) : (
              filteredModels.map((model) => {
                const selected = model.id === currentModel;
                const isDefault = defaultModel !== null && model.id === defaultModel;
                const showSubId =
                  model.display_name !== model.id
                  && !isByokModelRef(model.id)
                  && !isChatgptModelRef(model.id)
                  && !isAnthropicModelRef(model.id);
                return (
                  <Button
                    key={model.id}
                    type="button"
                    variant="ghost"
                    size="sm"
                    data-model-option={model.id}
                    aria-pressed={selected}
                    className={`h-auto min-h-10 w-full justify-start gap-2 px-2 py-1.5 text-left font-normal sm:min-h-9 ${selected ? 'bg-accent text-foreground' : ''}`}
                    onClick={() => choose(model.id)}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-xs font-medium">{model.display_name}</span>
                        {isDefault && (
                          <span className="shrink-0 rounded bg-muted px-1 py-0.5 text-10 leading-none text-muted-foreground">
                            {t('chat:model_picker.default_badge')}
                          </span>
                        )}
                      </div>
                      {showSubId && (
                        <div className="t-mono truncate text-10 text-muted-foreground">{model.id}</div>
                      )}
                    </div>
                    {selected && <Check className="size-3.5 shrink-0 text-primary" aria-hidden />}
                  </Button>
                );
              })
            )}
            {canUseCustom && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                data-testid="session-model-custom-option"
                data-model-option={trimmedQuery}
                className="mt-1 min-h-10 w-full justify-start px-2 text-xs sm:min-h-9"
                onClick={() => choose(trimmedQuery)}
              >
                <span className="truncate">
                  {t('chat:model_picker.custom_option', { model: trimmedQuery })}
                </span>
              </Button>
            )}
          </div>
          {modelsError && (
            <div className="border-t border-border pt-1.5 text-11 text-muted-foreground">
              <p className="break-words text-destructive">{modelsError}</p>
              <button
                type="button"
                className="mt-1 inline-block text-primary underline-offset-2 hover:underline"
                onClick={() => {
                  setOpen(false);
                  if (settings) settings.openSettings('connections', 'models');
                  else navigate('/?settings=connections&tab=models');
                }}
              >
                {t('chat:model_picker.manage_accounts')}
              </button>
            </div>
          )}
        </PopoverContent>
      </Popover>
    </div>
  );
}
