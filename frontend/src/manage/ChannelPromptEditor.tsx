import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { Braces, Check, Eye, RotateCcw, X } from 'lucide-react';
import {
  createTokenInputController, fromText, toText, TokenInput, TokenInputEditor,
  TokenInputToken, TokenInputTokenRemove, type TextRange, type TokenCodec, type TokenInputValue,
} from '@ui-sdk/react/token-input';
import {
  TriggerMenu, TriggerMenuContent, TriggerMenuItem, TriggerMenuList, type TriggerMenuDataItem,
} from '@ui-sdk/react/trigger-menu';
import type { TFunction } from 'i18next';

import { getChannelPromptSchema, type ChannelPromptSchema } from '@/api';
import { ErrorNote } from '@/components/shell';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Kbd } from '@/components/ui/kbd';
import { cn } from '@/lib/utils';
import type { EditFieldSpec } from './console';

const variable = /\{\{([a-z_]+)\}\}/g;
const singleUse = ['message', 'context'];
const placeholder = (name: string) => '{{' + name + '}}';
const label = (t: TFunction, name: string) => t(`manage:deployments.group_variable_${name}`, { defaultValue: name });

function promptIssue(t: TFunction, template: string, schema: ChannelPromptSchema) {
  if ([...template].length > schema.max_length)
    return t('manage:deployments.group_prompt_too_long', { max: schema.max_length });
  const names = [...template.matchAll(variable)].map((match) => match[1]);
  if (template.replace(variable, '').includes('{{') || names.some((key) => !schema.variables.includes(key)))
    return t('manage:deployments.group_prompt_malformed');
  if (!names.includes('message')) return t('manage:deployments.group_prompt_missing');
  const duplicate = singleUse.find((key) => names.indexOf(key) !== names.lastIndexOf(key));
  if (duplicate) return t('manage:deployments.group_prompt_duplicate', { name: label(t, duplicate) });
}

// Match channel_agent_decided_content. Inserted text (including braces and
// line breaks in the actual message) is never parsed as another template.
export function previewChannelPrompt(template: string, values: Record<string, string>) {
  return template.split('\n').filter((line) => {
    const keys = [...line.matchAll(variable)];
    return !keys.length || keys.some((match) => values[match[1]]);
  }).map((line) => line.replace(variable, (_, name) => values[name] ?? '')).join('\n');
}

export function useChannelPrompt(enabled: boolean, value: unknown) {
  const { t, i18n } = useTranslation();
  const { data, error, refetch } = useQuery({
    queryKey: ['channel-prompt-schema'],
    queryFn: getChannelPromptSchema,
    enabled,
    refetchOnWindowFocus: false,
    retry: false,
  });
  const promptError = enabled && data && typeof value === 'string' ? promptIssue(t, value, data) : undefined;
  const promptField = useMemo<EditFieldSpec | undefined>(() => {
    if (!enabled) return;
    return {
      key: 'channel_prompt_template',
      label: t('manage:deployments.group_prompt'),
      type: 'textarea',
      get: (draft) => draft.channel_prompt_template,
      set: (draft, next) => ({ ...draft, channel_prompt_template: next }),
      renderControl: (props) => data ? (
        <ChannelPromptEditor key={i18n.language} {...props} schema={data} issue={promptError} />
      ) : error ? (
        <ErrorNote className="flex flex-wrap items-center gap-2">
          {t('manage:deployments.group_prompt_unavailable')}
          <Button type="button" variant="outline" size="xs" onClick={() => void refetch().catch(() => {})}>{t('common:retry')}</Button>
        </ErrorNote>
      ) : <span className="text-xs text-muted-foreground">{t('common:loading')}</span>,
    };
  }, [data, enabled, error, i18n.language, promptError, refetch, t]);
  return { promptField, promptError };
}

type EditorProps = Parameters<NonNullable<EditFieldSpec['renderControl']>>[0] & {
  schema: ChannelPromptSchema;
  issue?: string;
};

function ChannelPromptEditor({ id, value, onChange, invalid, disabled, schema, issue }: EditorProps) {
  const { t } = useTranslation();
  const [input] = useState(createTokenInputController);
  const selection = useRef<TextRange | null>(null);
  useEffect(() => input.editor.subscribe(() => {
    const range = input.editor.selection();
    if (range) selection.current = range;
  }), [input]);
  const [preview, setPreview] = useState(false);
  const [mentioned, setMentioned] = useState(false);
  const [history, setHistory] = useState(false);
  const template = typeof value === 'string' ? value : schema.default;
  const codec = useMemo<TokenCodec>(() => ({
    format: (token) => placeholder(token.value),
    parse: (text) => text.split(/(\{\{[a-z_]+\}\})/).map((piece) => {
      const key = /^\{\{([a-z_]+)\}\}$/.exec(piece)?.[1];
      return key && schema.variables.includes(key)
        ? { type: 'variable', value: key, label: label(t, key) }
        : piece;
    }),
  }), [schema, t]);
  // Keep the SDK's token ids, caret and undo history on each keystroke.
  // A form revert or a new saved value replaces the whole draft.
  const [tokens, setTokens] = useState(() => fromText(template, codec));
  if (toText(tokens, codec) !== template) setTokens(fromText(template, codec));
  const update = (next: TokenInputValue) => {
    const text = toText(next, codec);
    setTokens(next);
    onChange(text === schema.default ? null : text);
  };
  const addMessage = () => {
    const line = template && !template.endsWith('\n') ? '\n' : '';
    input.setValue(fromText(template + line + placeholder('message'), codec));
    input.focus();
  };
  const recognizeTypedVariables = () => {
    // Pasting runs the codec automatically. For typed braces wait until
    // focus leaves, so editing the name never moves the caret.
    if (tokens.some((piece) => typeof piece === 'string' && piece.includes('{{'))) {
      setTokens(fromText(template, codec));
    }
  };
  const items = schema.variables.map((name) => ({
    value: name, label: label(t, name), keywords: [name],
    disabled: singleUse.includes(name) && template.includes(placeholder(name)),
  }));
  const insert = (name: string) => {
    // The menu owns focus until it closes. Restore the editor range, where
    // each variable occupies one position even when its label is longer.
    const at = selection.current ?? 'end';
    requestAnimationFrame(() => {
      input.editor.element?.focus({ preventScroll: true });
      input.insert({ type: 'variable', value: name, label: label(t, name) }, { at });
    });
  };
  const examples: Record<string, string> = {
    message: t('manage:deployments.group_prompt_sample'),
    participant: 'Alex',
    mention: mentioned ? '已 @ 你' : '未 @ 你',
    timestamp: '2026-12-16T09:15:00Z',
    context: history ? '- [2026-12-16T09:10:00Z] Sam：' + t('manage:deployments.group_prompt_history') : '',
  };
  const itemContent = (item: TriggerMenuDataItem) => (
    <>
      <span className="min-w-0 truncate">{item.label}</span>
      {item.disabled
        ? <span className="ml-auto inline-flex shrink-0 items-center gap-1 text-xs"><Check className="size-3" />{t('manage:deployments.group_prompt_used')}</span>
        : <span className="ml-auto max-w-28 shrink-0 truncate text-xs text-muted-foreground sm:max-w-36">{examples[item.value] || '—'}</span>}
    </>
  );

  return (
    <div className="min-w-0 space-y-2">
      <div className={cn(
        'min-w-0 rounded-lg border border-input bg-background shadow-xs focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/25',
        (invalid || issue) && 'border-destructive',
      )}>
        <div className="flex flex-wrap items-center gap-1 border-b px-2 py-1.5">
          <span className="mr-auto min-w-0 truncate px-1 text-xs text-muted-foreground">
            {t(value == null ? 'manage:deployments.group_prompt_default' : 'manage:deployments.group_prompt_custom')}
          </span>
          {value != null && (
            <Button type="button" variant="ghost" size="xs" className="min-h-8 sm:min-h-6" disabled={disabled} onClick={() => {
              input.setValue(fromText(schema.default, codec));
              onChange(null);
            }}>
              <RotateCcw />{t('manage:deployments.group_prompt_restore')}
            </Button>
          )}
          <Button
            type="button" variant={preview ? 'secondary' : 'ghost'} size="xs"
            className="min-h-8 sm:min-h-6"
            aria-expanded={preview} aria-controls={id + '-preview'} disabled={Boolean(issue)}
            onClick={() => setPreview(!preview)}
          >
            <Eye />{t('manage:deployments.group_prompt_preview')}
          </Button>
        </div>
        <TokenInput
          controller={input} codec={codec} value={tokens} onValueChange={update}
          tokenDeletion="select" submitShortcut="mod+enter" disabled={disabled}
          getTokenDescription={() => t('manage:deployments.group_prompt_variable')}
          renderToken={(token) => (
            <TokenInputToken
              title={placeholder(token.value)}
              className="mx-0.5 inline-flex max-w-full items-center gap-1 rounded-md bg-accent px-1.5 py-0.5 align-baseline text-xs font-medium text-accent-foreground ring-1 ring-border data-selected:ring-2 data-selected:ring-ring"
            >
              <span className="min-w-0 truncate">{token.label}</span>
              <TokenInputTokenRemove className="inline-flex size-4 shrink-0 cursor-pointer items-center justify-center rounded text-muted-foreground hover:text-foreground">
                <X aria-hidden className="size-3" />
              </TokenInputTokenRemove>
            </TokenInputToken>
          )}
        >
          <TokenInputEditor
            id={id} aria-labelledby={id + '-label'} aria-describedby={id + '-help'}
            aria-invalid={Boolean(invalid || issue)} onBlur={recognizeTypedVariables}
            className="max-h-80 min-h-36 overflow-y-auto px-3 py-2 text-base leading-7 whitespace-pre-wrap wrap-anywhere outline-none sm:text-sm"
          />
          <TriggerMenu triggers={[{ char: '/', boundary: 'anywhere', type: 'variable', items }]}>
            <TriggerMenuContent className="z-50 w-72 max-w-[calc(100vw-2rem)] rounded-lg border bg-popover p-1 text-popover-foreground shadow-md">
              <TriggerMenuList className="max-h-[min(16rem,50dvh)] overflow-y-auto">
                {(state) => (state.items as TriggerMenuDataItem[]).map((item) => (
                  <TriggerMenuItem
                    key={item.value} value={item.value} label={item.label} disabled={item.disabled}
                    className="flex min-h-10 cursor-default items-center gap-2 rounded-md px-2 py-1.5 text-sm data-disabled:opacity-50 data-highlighted:bg-accent sm:min-h-0"
                  >
                    {itemContent(item)}
                  </TriggerMenuItem>
                ))}
              </TriggerMenuList>
            </TriggerMenuContent>
          </TriggerMenu>
        </TokenInput>
        <div className="flex flex-wrap items-center justify-between gap-2 px-2 pb-2">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={(props) => (
                <Button
                  {...(props as React.ComponentProps<typeof Button>)}
                  type="button"
                  variant="outline"
                  size="xs"
                  className={cn("min-h-8 sm:min-h-6", props.className)}
                  disabled={disabled}
                />
              )}
            >
              <Braces />{t('manage:deployments.group_prompt_insert')}<Kbd aria-hidden>/</Kbd>
            </DropdownMenuTrigger>
            <DropdownMenuContent className="w-72 max-w-[calc(100vw-2rem)] max-h-[min(18rem,50dvh)] overflow-y-auto" finalFocus="none">
              {items.map((item) => (
                <DropdownMenuItem
                  key={item.value} disabled={item.disabled}
                  className="min-h-10 sm:min-h-0"
                  onSelect={() => insert(item.value)}
                >
                  {itemContent(item)}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
          <span className="pr-1 text-xs text-muted-foreground tabular-nums">
            {[...template].length} / {schema.max_length}
          </span>
        </div>
      </div>
      <div id={id + '-help'} aria-live="polite" className="space-y-1 text-xs text-muted-foreground">
        {issue ? (
          <div className="flex flex-wrap items-center gap-1 text-destructive">
            {issue}
            {!template.includes(placeholder('message')) && (
              <Button type="button" size="xs" variant="outline" disabled={disabled} onClick={addMessage}>
                {t('manage:deployments.group_prompt_fix')}
              </Button>
            )}
          </div>
        ) : t('manage:deployments.group_prompt_help')}
      </div>
      {preview && !issue && (
        <section id={id + '-preview'} className="min-w-0 space-y-2 rounded-lg border bg-muted/30 p-3">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <strong className="mr-auto font-medium">{t('manage:deployments.group_prompt_preview_heading')}</strong>
            {template.includes(placeholder('mention')) && (
              <div className="flex flex-wrap rounded-md border bg-background p-0.5">
                {[false, true].map((active) => (
                  <Button key={String(active)} type="button" variant={mentioned === active ? 'secondary' : 'ghost'}
                    size="xs" aria-pressed={mentioned === active} onClick={() => setMentioned(active)}>
                    {t(active ? 'manage:deployments.group_prompt_mentioned' : 'manage:deployments.group_prompt_normal')}
                  </Button>
                ))}
              </div>
            )}
            {template.includes(placeholder('context')) && (
              <label className="flex items-center gap-1.5">
                <input type="checkbox" checked={history} onChange={(event) => setHistory(event.target.checked)} />
                {t('manage:deployments.group_prompt_with_history')}
              </label>
            )}
          </div>
          <pre className="max-h-72 overflow-auto font-sans text-sm leading-relaxed whitespace-pre-wrap wrap-anywhere">
            {previewChannelPrompt(template, examples)}
          </pre>
          <p className="text-xs text-muted-foreground">{t('manage:deployments.group_prompt_preview_hint')}</p>
        </section>
      )}
    </div>
  );
}
