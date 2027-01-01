import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { visit, type JSONPath } from 'jsonc-parser';
import isEqual from 'lodash/isEqual';
import { Check, CircleHelp, Plus, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import {
  Combobox,
  ComboboxChip,
  ComboboxChips,
  ComboboxChipsInput,
  ComboboxContent,
  ComboboxEmpty,
  ComboboxInput,
  ComboboxItem,
  ComboboxList,
  ComboboxValue,
} from '@/components/ui/combobox';
import type { ListItem } from '@ui-sdk/react/combobox';
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldLabel,
} from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';

/**
 * Console form inputs — the edit face of every record and create page.
 *
 * Each control here is the kit's control, configured: `Input`, `Textarea`,
 * `NativeSelect`, `Switch` and `Combobox` from `components/ui`, wrapped in the
 * kit's `Field` grammar so a label, a help line and a validation message sit in
 * the same relationship on every page. What this file owns is the console's
 * layout decision (a label column beside its control from `md` up) and the
 * mapping from the console's field vocabulary onto those controls — not the
 * chrome of a field, which is the kit's.
 *
 * The set is intentionally small and config-mappable:
 *   text · textarea · number · select · toggle · list (string[])
 * Anything structurally richer (key_value / object / object_list) degrades to
 * {@link ConsoleJsonField} — a mono JSON escape hatch in the same grammar — so a
 * config can always render *something* editable without bespoke widgets.
 *
 * Mono is spent only where §6 allows it: a value the reader will type, paste or
 * match against a log line. That is the schema key beside a label, a JSON body,
 * and a code-ish textarea — not a dropdown's options and not an on/off legend.
 */

/** A labelled field shell: eyebrow label (+ optional required star) over control,
 *  with an optional mono `id` tag and a help/error line. The grammar wrapper every
 *  console control sits in, so inline-edit and create read identically. */
/**
 * What a row knows and its control has to announce.
 *
 * The row holds the required flag and the help and error text; the control is
 * its child, so it cannot be handed attributes directly. Published here and
 * read by the controls below, which is why no call site repeats them — and why
 * a control this file does not own simply goes without rather than breaking.
 */
const FieldAria = createContext<{ describedBy?: string; required?: boolean }>({});

/** The ARIA a control in a `ConsoleFieldRow` should spread onto its input. */
function useFieldAria() {
  const { describedBy, required } = useContext(FieldAria);
  return { 'aria-describedby': describedBy, 'aria-required': required || undefined };
}

const FIELD_HELP_TRIGGER_CLASS =
  "relative ml-1 inline-flex shrink-0 cursor-pointer items-center justify-center rounded-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 after:absolute after:-inset-2 after:content-[''] md:after:hidden";

const FIELD_HELP_CONTENT_CLASS =
  'max-w-[min(20rem,calc(100vw-2rem))] whitespace-normal text-left leading-relaxed font-normal';

function FieldHelp({
  contentId,
  ariaLabel,
  interactive,
  children,
}: {
  contentId?: string;
  ariaLabel: string;
  interactive?: boolean;
  children: React.ReactNode;
}) {
  if (interactive) {
    return (
      <Popover>
        <PopoverTrigger
          render={(props) => {
            const buttonProps = props as React.ComponentProps<'button'>;
            return (
              <button
                {...buttonProps}
                type="button"
                aria-label={ariaLabel}
                className={cn(FIELD_HELP_TRIGGER_CLASS, buttonProps.className)}
              >
                <CircleHelp className="size-3.5" aria-hidden="true" />
              </button>
            );
          }}
        />
        <PopoverContent
          side="top"
          align="center"
          collisionPadding={8}
          className={cn('w-fit px-3 py-2 text-xs', FIELD_HELP_CONTENT_CLASS)}
        >
          <div>{children}</div>
        </PopoverContent>
      </Popover>
    );
  }

  return (
    <Tooltip toggleable type="description">
      <TooltipTrigger
        render={(props) => {
          const buttonProps = props as React.ComponentProps<'button'>;
          return (
            <button
              {...buttonProps}
              type="button"
              aria-label={ariaLabel}
              className={cn(FIELD_HELP_TRIGGER_CLASS, buttonProps.className)}
            >
              <CircleHelp className="size-3.5" aria-hidden="true" />
            </button>
          );
        }}
      />
      <TooltipContent className={FIELD_HELP_CONTENT_CLASS}>
        {/* @ui-sdk/react keeps TooltipContent mounted in the DOM (with `hidden`)
            while closed, so the control's `aria-describedby` targets this single node
            without duplicating the help copy elsewhere in the row. */}
        <span id={contentId}>{children}</span>
      </TooltipContent>
    </Tooltip>
  );
}

export function ConsoleFieldRow({
  label,
  htmlFor,
  labelsGroup,
  required,
  idTag,
  help,
  helpInteractive,
  error,
  children,
  className,
}: {
  label: React.ReactNode;
  htmlFor?: string;
  /** This row names a set of controls, not one — see ConsoleListField. */
  labelsGroup?: boolean;
  required?: boolean;
  /** Mono key tag shown after the label (e.g. the schema key) — the kit's id grammar. */
  idTag?: React.ReactNode;
  help?: React.ReactNode;
  /** Render interactive `help` (containing links) inside a Popover instead of a Tooltip. */
  helpInteractive?: boolean;
  error?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  const { t } = useTranslation();
  const helpId = htmlFor && help && !helpInteractive ? `${htmlFor}-help` : undefined;
  const errorId = htmlFor && error ? `${htmlFor}-error` : undefined;
  // Error wins: when both are on screen the control points at the one that
  // says what to do next.
  const describedBy = errorId ?? helpId;
  const helpAria = t('manage:console.field_help_aria');

  // The wire key earns its place only when the reader could not have guessed it
  // from the label. Beside "Description" the tag `description` is the same word
  // twice, and a form of them reads as a page talking to itself in schema
  // (§6) — while beside "Engine", `engine_kind` is what an API payload and a
  // log line will actually say, which is the one thing the label cannot tell
  // them. So: show it when it differs from the label's own snake_case.
  const showIdTag =
    idTag != null &&
    idTag !== '' &&
    !(
      typeof idTag === 'string' &&
      typeof label === 'string' &&
      idTag === label.trim().toLowerCase().replace(/\s+/g, '_')
    );

  return (
    // Beside its control where there is room, stacked where there is not.
    // Side-by-side in a narrow column spends a third of the width on names two
    // words long and leaves the control too narrow to read its own value in — a
    // description renders as a three-line box with its own scrollbar, cut
    // mid-sentence. The breakpoint is the reference design's own.
    //
    // The kit's own `orientation="responsive"` is not this: it is a container
    // query answered by a `FieldGroup` ancestor, and it gives the label the
    // free width rather than a fixed column. Console rows are rendered directly
    // by pages that have no such ancestor, where it would never fire at all.
    <Field
      className={cn(
        'flex flex-col gap-1.5',
        'md:grid md:grid-cols-[13rem_minmax(0,1fr)] md:items-start md:gap-x-6 md:gap-y-1',
        className,
      )}
    >
      {/* The label element holds the label text and nothing else. A control
          named through `aria-labelledby` (the kit's combobox, a group) takes
          the whole referenced element as its name, aria-hidden descendants
          included, so the required marker, the help button and the wire key sit
          beside the label, not inside it — a required "Model" is named "Model",
          never "Model*".
          `flex-wrap`: the wire key is a single unbreakable-looking token, and
          on one row with the label it runs past a card narrower than the two
          of them. Wrapping gives it the row's full width.
          No alpha on the label colour: `--muted-foreground` is the metadata
          step and clears 4.5:1 on a card at full strength (5.23:1 light,
          6.75:1 dark). At 90% it measures 4.24:1 — a field label is a
          sentence, so it needs the whole step. */}
      <div className="flex flex-wrap gap-1.5 text-xs leading-snug text-muted-foreground md:pt-2">
        <span className="inline-flex max-w-full items-center sm:whitespace-nowrap">
          <FieldLabel
            id={htmlFor ? `${htmlFor}-label` : undefined}
            htmlFor={labelsGroup ? undefined : htmlFor}
            className="inline text-xs leading-snug font-normal text-muted-foreground"
          >
            {label}
          </FieldLabel>
          {required && (
            <span className="ml-1 text-astra-fg" aria-hidden="true">
              *
            </span>
          )}
          {help && (
            <FieldHelp contentId={helpId} ariaLabel={helpAria} interactive={helpInteractive}>
              {help}
            </FieldHelp>
          )}
        </span>
        {/* `select-text` against the kit label's `select-none`: the wire key is
            here to be copied into a payload or grepped for in a log. */}
        {showIdTag && (
          <span
            className="font-mono text-11 break-all text-muted-foreground select-text"
            aria-hidden="true"
          >
            {idTag}
          </span>
        )}
      </div>
      {/* The content column carries the field type, so a read-only value reads
          at exactly the size an editable one does — a control here is the kit's
          `text-sm`, and this is what a bare <p> in the same slot gets. Controls
          set their own size and are unaffected. */}
      <FieldContent className="min-w-0 gap-1.5 text-sm md:max-w-[35rem]">
        <FieldAria.Provider value={{ describedBy, required }}>
        {children}
        {/* The kit's error is a live region, so a message that arrives while
            the reader is looking at another field is still announced. */}
        </FieldAria.Provider>
        {error && (
          <FieldError id={errorId} className="text-11 leading-snug">{error}</FieldError>
        )}
      </FieldContent>
    </Field>
  );
}

function acceptFieldExample(
  event: React.KeyboardEvent<HTMLInputElement | HTMLTextAreaElement>,
  example: string | undefined,
  accept: (value: string) => void,
) {
  if (
    event.key !== 'Tab' || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey
    || event.nativeEvent.isComposing || event.currentTarget.value !== '' || !example
  ) return;
  event.preventDefault();
  accept(example);
}

/** Single-line field. `mono` (default true) is right for ids/names/values. */
export function ConsoleTextField({
  id,
  value,
  onChange,
  placeholder,
  example,
  disabled,
  mono = true,
  invalid,
  inputMode,
  type = 'text',
}: {
  id?: string;
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  example?: string;
  disabled?: boolean;
  mono?: boolean;
  invalid?: boolean;
  inputMode?: React.HTMLAttributes<HTMLInputElement>['inputMode'];
  type?: 'text' | 'password';
}) {
  const aria = useFieldAria();
  return (
    <Input
      {...aria}
      id={id}
      type={type}
      className={cn(mono && 'font-mono')}
      value={value}
      placeholder={example ?? placeholder}
      disabled={disabled}
      inputMode={inputMode}
      aria-invalid={invalid || undefined}
      spellCheck={false}
      autoComplete={type === 'password' ? 'new-password' : 'off'}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => acceptFieldExample(e, example, onChange)}
    />
  );
}

/** Integer field. Emits '' when cleared (callers drop the key → backend default). */
export function ConsoleNumberField({
  id,
  value,
  onChange,
  placeholder,
  example,
  disabled,
  invalid,
}: {
  id?: string;
  value: number | '' | null | undefined;
  onChange: (v: number | '') => void;
  placeholder?: string;
  example?: string;
  disabled?: boolean;
  invalid?: boolean;
}) {
  const aria = useFieldAria();
  return (
    <Input
      {...aria}
      id={id}
      type="number"
      inputMode="numeric"
      className="font-mono tabular-nums"
      value={value == null ? '' : String(value)}
      placeholder={example ?? placeholder}
      disabled={disabled}
      aria-invalid={invalid || undefined}
      onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
      onKeyDown={(e) => acceptFieldExample(e, example, (v) => onChange(Number(v)))}
    />
  );
}

/** Multi-line field. `mono` for code-ish bodies (claude.md), false for prose. */
export function ConsoleTextArea({
  id,
  value,
  onChange,
  placeholder,
  example,
  disabled,
  rows = 3,
  mono = false,
  invalid,
}: {
  id?: string;
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  example?: string;
  disabled?: boolean;
  rows?: number;
  mono?: boolean;
  invalid?: boolean;
}) {
  const aria = useFieldAria();
  return (
    <Textarea
      {...aria}
      id={id}
      rows={rows}
      // `field-sizing-content` grows the box with what is typed and then
      // ignores `rows`; a schema that asks for eight rows is asking for the
      // room to be there before anything is in it.
      className={cn('field-sizing-fixed resize-y', mono && 'font-mono text-xs leading-5')}
      value={value}
      placeholder={example ?? placeholder}
      disabled={disabled}
      aria-invalid={invalid || undefined}
      spellCheck={false}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => acceptFieldExample(e, example, onChange)}
    />
  );
}

export type ConsoleSelectOption = { value: string; label: React.ReactNode };

function optionText(option: ConsoleSelectOption): string {
  return typeof option.label === 'string' ? option.label : option.value;
}

/** One row of a searchable list: `label` is the string the kit filters on and
 *  writes into the input, `node` is what the row paints. The kit reads a
 *  `{ value, label }` shape without being told how. */
type ComboOption = { value: string; label: string; node: React.ReactNode };

function toComboOptions(options: ConsoleSelectOption[]): ComboOption[] {
  return options.map((option) => ({
    value: option.value,
    label: optionText(option),
    node: option.label,
  }));
}

/**
 * A searchable field is more than one input element, so it is named as a set.
 *
 * The kit's combobox renders the visible search box and an `aria-hidden` proxy
 * input beside it, the one that carries the value into a form submission. The
 * visible box is the control the reader operates and takes the row's
 * `<label for>`; nothing outside the primitive can put an attribute on the
 * proxy. So the pair is named the way {@link ConsoleListField} names its rows —
 * `for` names exactly one element, and this field has two.
 *
 * The naming text is `<id>-label`, which the row above mints for every field.
 */
function ComboboxFieldGroup({
  id,
  children,
}: {
  id?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className="min-w-0"
      role={id ? 'group' : undefined}
      aria-labelledby={id ? `${id}-label` : undefined}
    >
      {children}
    </div>
  );
}

/** The popup both searchable fields open: one row per match, in one place so
 *  the single and multiple pickers cannot drift into two shapes. */
function ComboboxOptions({
  emptyLabel,
  nodeByValue,
  anchor,
}: {
  emptyLabel: React.ReactNode;
  nodeByValue?: Map<string, React.ReactNode>;
  /** Chips grow taller than a line, so the popup hangs off them rather than
   *  off the input inside them. */
  anchor?: HTMLElement | null;
}) {
  return (
    <ComboboxContent anchor={anchor}>
      <ComboboxEmpty>{emptyLabel}</ComboboxEmpty>
      <ComboboxList>
        {(state) =>
          state.items.map((entry) => {
            if (entry && typeof entry === 'object' && 'type' in entry) return null;
            const value = typeof entry === 'string' ? entry : String(entry.value);
            const label = typeof entry === 'string' ? entry : entry.label;
            return (
              <ComboboxItem key={value} value={value}>
                <span className="min-w-0 truncate">{nodeByValue?.get(value) ?? label}</span>
              </ComboboxItem>
            );
          })
        }
      </ComboboxList>
    </ComboboxContent>
  );
}

/**
 * Matched on the id as well as the name — the kit's own filter reads the label.
 *
 * A console catalog is machine ids under human names, and the id is the half
 * the operator has in front of them, out of a log line or a payload. A search
 * that could not find `claude-opus-5` by typing it searches the wrong half.
 */
function comboMatches(item: ListItem<string>, query: string): boolean {
  const q = query.trim().toLowerCase();
  if (q === '') return true;
  return `${item.value} ${item.label}`.toLowerCase().includes(q);
}

/** Searchable single select for catalogs whose option count is not small. */
export function ConsoleSearchSelect({
  id,
  value,
  onChange,
  options,
  placeholder,
  searchPlaceholder,
  emptyLabel,
  disabled,
  allowCustom = false,
  invalid,
}: {
  id?: string;
  value: string;
  onChange: (value: string) => void;
  options: ConsoleSelectOption[];
  placeholder?: string;
  searchPlaceholder?: string;
  emptyLabel?: string;
  disabled?: boolean;
  allowCustom?: boolean;
  invalid?: boolean;
}) {
  const aria = useFieldAria();
  const { t } = useTranslation();
  const [query, setQuery] = useState('');

  const { known, nodeByValue } = useMemo(() => {
    const rows = toComboOptions(options);
    const map = new Map<string, React.ReactNode>(rows.map((opt) => [opt.value, opt.node]));
    const list: ListItem<string>[] = rows.map((opt) => ({ value: opt.value, label: opt.label }));
    // An id the catalogue did not enumerate is still the record's value. Carry
    // it as a row of its own so the field shows what is stored rather than
    // blanking it, exactly as the native select does.
    if (value && !map.has(value)) {
      list.unshift({ value, label: value });
      map.set(value, value);
    }
    return { known: list, nodeByValue: map };
  }, [options, value]);

  const { items, menuNodes } = useMemo(() => {
    const custom = query.trim();
    if (
      !allowCustom ||
      custom === '' ||
      known.some((option) => option.value.toLowerCase() === custom.toLowerCase())
    ) {
      return { items: known, menuNodes: nodeByValue };
    }
    const nextNodes = new Map(nodeByValue);
    nextNodes.set(custom, t('manage:console.use_custom_value', { value: custom }));
    return {
      items: [...known, { value: custom, label: custom }],
      menuNodes: nextNodes,
    };
  }, [known, nodeByValue, query, allowCustom, t]);

  return (
    <ComboboxFieldGroup id={id}>
      <Combobox
        items={items}
        value={value || null}
        disabled={disabled}
        onValueChange={(next: string | null) => onChange(next ?? '')}
        onQueryChange={setQuery}
        filter={comboMatches}
      >
        <ComboboxInput
          {...aria}
          id={id}
          disabled={disabled}
          aria-invalid={invalid || undefined}
          placeholder={searchPlaceholder ?? placeholder ?? t('manage:console.select_placeholder')}
          triggerLabel={t('manage:console.open_options')}
          className="w-full"
        />
        <ComboboxOptions
          emptyLabel={emptyLabel ?? t('manage:console.no_search_results')}
          nodeByValue={menuNodes}
        />
      </Combobox>
    </ComboboxFieldGroup>
  );
}

/** Searchable multi-select used for Agent MCP and Skill assignments and categories. */
export function ConsoleSearchMultiSelect({
  id,
  value,
  onChange,
  options,
  placeholder,
  searchPlaceholder,
  emptyLabel,
  disabled,
  unknownLabel,
}: {
  id?: string;
  value: string[];
  onChange: (value: string[]) => void;
  options: ConsoleSelectOption[];
  placeholder?: string;
  searchPlaceholder?: string;
  emptyLabel?: string;
  disabled?: boolean;
  /** The chip's words for a value no option offers; the value itself when absent. */
  unknownLabel?: (value: string) => string;
}) {
  const { t } = useTranslation();
  const [anchor, setAnchor] = useState<HTMLDivElement | null>(null);
  const { items, nodeByValue, labelByValue } = useMemo(() => {
    const rows = toComboOptions(options);
    return {
      items: rows.map((opt) => ({ value: opt.value, label: opt.label })) satisfies ListItem<string>[],
      nodeByValue: new Map<string, React.ReactNode>(rows.map((opt) => [opt.value, opt.node])),
      labelByValue: new Map<string, string>(rows.map((opt) => [opt.value, opt.label])),
    };
  }, [options]);

  return (
    <ComboboxFieldGroup id={id}>
      <Combobox
        multiple
        items={items}
        value={value}
        disabled={disabled}
        onValueChange={(next: string[]) => onChange(next)}
        filter={comboMatches}
      >
        <ComboboxChips ref={setAnchor} className="w-full">
          <ComboboxValue>
            {(state) => {
              const chosen = Array.isArray(state.value) ? (state.value as string[]) : [];
              return (
                <>
                  {chosen.map((id_) => {
                    const label = labelByValue.get(id_) ?? unknownLabel?.(id_) ?? id_;
                    return (
                      <ComboboxChip key={id_} value={id_} aria-label={label}>
                        {nodeByValue.get(id_) ?? label}
                      </ComboboxChip>
                    );
                  })}
                  <ComboboxChipsInput
                    id={id}
                    disabled={disabled}
                    placeholder={
                      chosen.length === 0
                        ? (placeholder ?? t('manage:console.select_placeholder'))
                        : (searchPlaceholder ?? '')
                    }
                  />
                </>
              );
            }}
          </ComboboxValue>
        </ComboboxChips>
        <ComboboxOptions
          emptyLabel={emptyLabel ?? t('manage:console.no_search_results')}
          nodeByValue={nodeByValue}
          anchor={anchor}
        />
      </Combobox>
    </ComboboxFieldGroup>
  );
}

/**
 * Free-text tags: type one and press Enter or a comma, or pick a suggestion.
 *
 * The kit's chips combobox, as in {@link ConsoleSearchMultiSelect}, except that
 * a value need not be one of the suggestions. While a value is being typed the
 * field shows the form the server will store it in (`normalize`), so a reader
 * never adds `Code Review` and finds `code-review` afterwards. Text not yet
 * added is not part of the value. A value past `max`, or longer than
 * `maxLength`, stays in the input with the reason under it rather than failing
 * the save later.
 */
export function ConsoleTagsField({
  id,
  value,
  onChange,
  suggestions = [],
  normalize = (raw) => raw.trim(),
  max,
  maxLength,
  placeholder,
  disabled,
}: {
  id?: string;
  value: string[];
  onChange: (value: string[]) => void;
  suggestions?: string[];
  normalize?: (raw: string) => string;
  max?: number;
  maxLength?: number;
  placeholder?: string;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const aria = useFieldAria();
  const [anchor, setAnchor] = useState<HTMLDivElement | null>(null);
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [refusal, setRefusal] = useState('');
  // The suggestion the arrow keys rest on, as the combobox reports it: Enter
  // then adds that suggestion, and the typed text otherwise.
  const highlighted = useRef<string | undefined>(undefined);

  const typed = normalize(query);
  const offered = useMemo(
    () =>
      suggestions
        .filter((tag) => !value.includes(tag) && (typed === '' || tag.includes(typed)))
        .slice(0, 8),
    [suggestions, value, typed],
  );
  // The list closes when nothing in it matches, whatever the combobox asked.
  const shown = open && offered.length > 0;

  /**
   * Add `raws` in order, stopping at the first one that cannot be added.
   * Returns how many were taken; an empty or repeated value is taken as a
   * no-op rather than refused.
   */
  const addAll = (raws: string[]): number => {
    let next = value;
    let taken = 0;
    for (const raw of raws) {
      const tag = normalize(raw);
      if (tag !== '' && !next.includes(tag)) {
        if (max !== undefined && next.length >= max) {
          setRefusal(t('manage:console.tags_limit', { max }));
          break;
        }
        if (maxLength !== undefined && [...tag].length > maxLength) {
          setRefusal(t('manage:console.tags_too_long', { max: maxLength }));
          break;
        }
        next = [...next, tag];
      }
      taken += 1;
    }
    if (next !== value) onChange(next);
    if (taken === raws.length) setRefusal('');
    return taken;
  };

  const statusId = id ? `${id}-status` : undefined;
  const status = refusal ? (
    <FieldError id={statusId} className="text-11 leading-snug">{refusal}</FieldError>
  ) : typed ? (
    <FieldDescription id={statusId} className="text-11 leading-snug">
      {t('manage:console.tags_add_hint', { tag: typed })}
    </FieldDescription>
  ) : null;
  const describedBy = [aria['aria-describedby'], status ? statusId : undefined]
    .filter(Boolean)
    .join(' ') || undefined;

  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <ComboboxFieldGroup id={id}>
        <Combobox
          multiple
          items={offered}
          filter={false}
          value={value}
          disabled={disabled}
          open={shown}
          onOpenChange={(next) => {
            setOpen(next);
            if (!next) highlighted.current = undefined;
          }}
          onHighlight={(item) => {
            highlighted.current = item ?? undefined;
          }}
          query={query}
          onQueryChange={(text, details) => {
            // The combobox resets the input when its popup closes or an item is
            // picked; keep the in-progress tag until the user adds or deletes it.
            if (details.reason !== 'input-change') return;
            // A comma separates tags however it arrives: typed, pasted, or a
            // full-width one from an input method.
            const parts = text.split(/[,，]/);
            const rest = parts.pop() ?? '';
            if (parts.length === 0) {
              setQuery(text);
              if (refusal) setRefusal('');
              return;
            }
            const taken = addAll(parts);
            setQuery(taken === parts.length ? rest : parts[taken]);
          }}
          onValueChange={(next: string[]) => {
            if (next.length < value.length) {
              onChange(next);
              setRefusal('');
              return;
            }
            const picked = next.filter((tag) => !value.includes(tag));
            if (addAll(picked) === picked.length) setQuery('');
          }}
        >
          <ComboboxChips ref={setAnchor} className="w-full">
            <ComboboxValue>
              {(state) => {
                const chosen = Array.isArray(state.value) ? (state.value as string[]) : [];
                return (
                  <>
                    {chosen.map((tag) => (
                      <ComboboxChip key={tag} value={tag} aria-label={`#${tag}`}>
                        #{tag}
                      </ComboboxChip>
                    ))}
                    <ComboboxChipsInput
                      id={id}
                      disabled={disabled}
                      aria-describedby={describedBy}
                      aria-required={aria['aria-required']}
                      aria-invalid={refusal ? true : undefined}
                      placeholder={chosen.length === 0 ? placeholder : ''}
                      onKeyDown={(event) => {
                        if (event.key !== 'Enter' || event.nativeEvent.isComposing) return;
                        if (shown && highlighted.current !== undefined
                          && offered.includes(highlighted.current)) return;
                        if (query.trim() === '') return;
                        event.preventDefault();
                        if (addAll([query]) === 1) setQuery('');
                      }}
                    />
                  </>
                );
              }}
            </ComboboxValue>
          </ComboboxChips>
          <ComboboxContent anchor={anchor}>
            <ComboboxList>
              {(state) =>
                state.items.map((entry) => {
                  if (entry && typeof entry === 'object' && 'type' in entry) return null;
                  const tag = typeof entry === 'string' ? entry : String(entry.value);
                  return (
                    <ComboboxItem key={tag} value={tag}>
                      <span className="min-w-0 truncate">#{tag}</span>
                    </ComboboxItem>
                  );
                })
              }
            </ComboboxList>
          </ComboboxContent>
        </Combobox>
      </ComboboxFieldGroup>
      {status}
    </div>
  );
}

/** A closed set of choices, as the platform's native select — keyboard- and
 *  mobile-correct, and with no overlay to position. */
export function ConsoleSelect({
  id,
  value,
  onChange,
  options,
  placeholder,
  disabled,
  invalid,
}: {
  id?: string;
  value: string;
  onChange: (v: string) => void;
  options: ConsoleSelectOption[];
  placeholder?: string;
  disabled?: boolean;
  invalid?: boolean;
}) {
  const aria = useFieldAria();
  const { t } = useTranslation();
  // An unknown current value (open shape, e.g. a sandbox backend that isn't
  // in the enum) is surfaced as a real option so it's never silently lost.
  const known = options.some((o) => o.value === value);
  // An option whose value is empty is the field's own answer for "nothing
  // chosen" ("My default account"), so it stands in for the placeholder: a
  // second option with the same empty value would be the one shown selected.
  const choosesEmpty = options.some((o) => o.value === '');
  // Sans, like every control that offers a choice: mono means "you will type or
  // paste this" (§6), and a reader types none of a dropdown.
  return (
    <NativeSelect
      {...aria}
      className="w-full"
      id={id}
      value={value}
      disabled={disabled}
      aria-invalid={invalid || undefined}
      onChange={(e) => onChange(e.target.value)}
    >
      {!choosesEmpty && (
        <NativeSelectOption value="" disabled>
          {placeholder ?? t('manage:console.select_placeholder')}
        </NativeSelectOption>
      )}
      {!known && value !== '' && <NativeSelectOption value={value}>{value}</NativeSelectOption>}
      {options.map((o) => (
        <NativeSelectOption key={o.value} value={o.value}>
          {optionText(o)}
        </NativeSelectOption>
      ))}
    </NativeSelect>
  );
}

/** A boolean as an on/off switch with an inline on/off legend, in console voice. */
export function ConsoleToggle({
  id,
  labelledBy,
  checked,
  onChange,
  disabled,
  onLabel,
  offLabel,
}: {
  /**
   * Lands on the kit switch's hidden checkbox, which is what a `<label for>`
   * can point at and what a click on the label flips. The visible switch is a
   * `<span role="switch">` and is named by `labelledBy` instead — `for` does
   * not name a span, so pointing it there would leave the control the reader
   * actually operates announced as nothing.
   */
  id?: string;
  /** The id of the text naming this field — see `id`. */
  labelledBy?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
  disabled?: boolean;
  onLabel?: React.ReactNode;
  offLabel?: React.ReactNode;
}) {
  const aria = useFieldAria();
  const { t } = useTranslation();
  const on = onLabel ?? t('manage:console.toggle_on');
  const off = offLabel ?? t('manage:console.toggle_off');
  return (
    <div className="flex min-h-9 items-center gap-2.5 sm:h-8">
      <Switch
      {...aria}
        id={id}
        aria-labelledby={labelledBy}
        checked={checked}
        disabled={disabled}
        onCheckedChange={(next) => onChange(next)}
      />
      {/* Sans: a legend is chrome naming a state, not something anyone types. */}
      <span className={cn('text-xs', checked ? 'text-foreground' : 'text-muted-foreground')}>
        {checked ? on : off}
      </span>
    </div>
  );
}

/** Editable string list — mono rows with a remove affordance + an add row.
 *  The kit's tag grammar, but writable. */
export function ConsoleListField({
  value,
  onChange,
  placeholder,
  example,
  disabled,
  labelledBy,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  placeholder?: string;
  example?: string;
  disabled?: boolean;
  /**
   * The id of the text naming this field. A list is several controls plus an
   * add button, with nothing for a `<label for>` to point at — and when the
   * list is empty there is no input at all. `for` names one form element;
   * naming a set is what `role="group"` + `aria-labelledby` is for.
   */
  labelledBy?: string;
}) {
  const { t } = useTranslation();
  const items = useMemo(() => (Array.isArray(value) ? value : []), [value]);

  // An empty row is a place to type, not a value. The rows on screen are held
  // here and only the filled ones are reported up, because a field's setter is
  // also what builds the payload it saves: a setter that drops blanks (as
  // `admins` does) removes the row Add just appended, leaving the button
  // apparently inert, while reporting the blank instead would write it.
  const [rows, setRows] = useState<string[]>(items);
  useEffect(() => {
    // Adopt a change made elsewhere — a revert, or the record arriving — and
    // leave a row being typed into alone otherwise.
    setRows((prev) =>
      JSON.stringify(prev.filter((r) => r.trim() !== '')) === JSON.stringify(items)
        ? prev
        : items,
    );
  }, [items]);

  const commit = (next: string[]) => {
    setRows(next);
    const filled = next.filter((r) => r.trim() !== '');
    if (JSON.stringify(filled) !== JSON.stringify(items)) onChange(filled);
  };
  const update = (i: number, v: string) => {
    const next = [...rows];
    next[i] = v;
    commit(next);
  };
  return (
    <div className="flex flex-col gap-1.5" role="group" aria-labelledby={labelledBy}>
      {rows.map((item, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <Input
            type="text"
            className="min-w-0 flex-1 font-mono"
            value={item}
            placeholder={example ?? placeholder ?? t('manage:console.list_add_placeholder')}
            disabled={disabled}
            spellCheck={false}
            onChange={(e) => update(i, e.target.value)}
            onKeyDown={(e) => acceptFieldExample(e, example, (v) => update(i, v))}
          />
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={t('manage:console.list_remove_aria')}
            disabled={disabled}
            onClick={() => commit(rows.filter((_, j) => j !== i))}
            className="shrink-0 text-muted-foreground hover:text-destructive"
          >
            <X />
          </Button>
        </div>
      ))}
      {/* Dashed, because it adds a row rather than acting on the record: the
          border is the outline of the row that is not there yet. */}
      <Button
        type="button"
        variant="outline"
        size="xs"
        disabled={disabled}
        onClick={() => commit([...rows, ''])}
        className="min-h-8 w-fit border-dashed text-muted-foreground sm:min-h-0"
      >
        <Plus />
        {t('manage:console.list_add')}
      </Button>
    </div>
  );
}

/** An object key a JSON text defines twice: its path and the lines of both. */
type DuplicateKey = { path: string; first: number; second: number };

/**
 * The first object key `text` defines twice, at any depth.
 *
 * `JSON.parse` keeps the last definition and drops the earlier one without a
 * word, and the value it returns cannot show there were two. So the text
 * itself is read for it.
 */
function duplicateKeyIn(text: string): DuplicateKey | null {
  const objects: Map<string, number>[] = [];
  let found: DuplicateKey | null = null;
  visit(text, {
    onObjectBegin: () => {
      objects.push(new Map());
    },
    onObjectEnd: () => {
      objects.pop();
    },
    onObjectProperty: (key, _offset, _length, line, _character, enclosing) => {
      const keys = objects[objects.length - 1];
      const earlier = keys.get(key);
      if (earlier === undefined) keys.set(key, line);
      else found ??= { path: keyPath([...enclosing(), key]), first: earlier + 1, second: line + 1 };
    },
  });
  return found;
}

/** `servers.github.env`, `[0].name`: a key's path as a reader writes it. */
function keyPath(path: JSONPath): string {
  return path
    .map((segment, i) => (typeof segment === 'number' ? `[${segment}]` : i === 0 ? segment : `.${segment}`))
    .join('');
}

/** Mono JSON escape hatch — the catch-all for structurally rich config blocks
 *  (key_value / object / object_list). Edits a text buffer and commits the
 *  parsed value on blur. A buffer that will not save as typed keeps the last
 *  good value and says why under the field: it does not parse, or it defines
 *  a key twice, which parsing would silently collapse to one. A buffer that
 *  parses to the value already held commits nothing and says so, so an edit
 *  that only moved keys or spacing is not mistaken for one the form lost. */
export function ConsoleJsonField({
  id,
  value,
  onChange,
  onValidityChange,
  placeholder,
  example,
  rows = 5,
  disabled,
}: {
  id?: string;
  value: unknown;
  onChange: (v: unknown) => void;
  /** Reports whether the current buffer will save — drives the card's Save. */
  onValidityChange?: (ok: boolean) => void;
  placeholder?: string;
  example?: string;
  rows?: number;
  disabled?: boolean;
}) {
  const aria = useFieldAria();
  const { t } = useTranslation();
  // Held here rather than passed back down: the buffer is this component's,
  // and so is the answer to whether it will save as typed.
  const [problem, setProblem] = useState<'invalid' | DuplicateKey | null>(null);
  // The value an edit was found to leave as it was. The note stands while the
  // field still holds that value; a revert or a save that replaces it ends it.
  const [unchangedAt, setUnchangedAt] = useState<string | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const serializedValue = value == null ? '' : JSON.stringify(value, null, 2);
  const report = (next: 'invalid' | DuplicateKey | null) => {
    setProblem(next);
    onValidityChange?.(next === null);
  };
  // Keep local typing across unrelated renders; a committed value replaces
  // the buffer when a save masks credentials or the reader reverts a field.
  // A committed value parsed when it was committed, so a refusal of the text
  // it replaces does not apply to it.
  useEffect(() => {
    if (!inputRef.current) return;
    inputRef.current.value = serializedValue;
    report(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serializedValue]);
  /** The value `raw` holds, or undefined after reporting why it will not save. */
  const read = (raw: string): { value: unknown } | undefined => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      report('invalid');
      return undefined;
    }
    const duplicate = duplicateKeyIn(raw);
    report(duplicate);
    return duplicate ? undefined : { value: parsed };
  };
  const statusId = id ? `${id}-status` : undefined;
  const status = problem ? (
    <FieldError id={statusId} className="text-11 leading-snug">
      {problem === 'invalid'
        ? t('manage:console.json_invalid')
        : t('manage:console.json_duplicate_key', problem)}
    </FieldError>
  ) : unchangedAt !== null && unchangedAt === serializedValue ? (
    <FieldDescription id={statusId} className="text-11 leading-snug">
      {t('manage:console.json_unchanged')}
    </FieldDescription>
  ) : null;
  const describedBy = [aria['aria-describedby'], status ? statusId : undefined]
    .filter(Boolean)
    .join(' ') || undefined;
  // Uncontrolled buffer (defaultValue) so an in-progress invalid edit isn't
  // stomped by a re-render of the parsed value.
  return (
    <div className="flex min-w-0 flex-col gap-1.5">
      <Textarea
        ref={inputRef}
        {...aria}
        aria-describedby={describedBy}
        id={id}
        rows={rows}
        className="field-sizing-fixed resize-y font-mono text-11 leading-5"
        defaultValue={serializedValue}
        placeholder={example ?? placeholder}
        spellCheck={false}
        disabled={disabled}
        // The border says the same thing the status line says, at the place
        // the caret already is.
        aria-invalid={problem !== null || undefined}
        onKeyDown={(e) => acceptFieldExample(e, example, (v) => {
          e.currentTarget.value = v;
          const reading = read(v);
          if (reading) onChange(reading.value);
        })}
        onChange={(e) => {
          setUnchangedAt(null);
          const raw = e.target.value.trim();
          if (raw === '') return report(null);
          read(raw);
        }}
        onBlur={(e) => {
          const raw = e.target.value.trim();
          if (raw === '') {
            report(null);
            // Emptying a saved value is an explicit clear, sent as null; leaving
            // an untouched field empty changes nothing. Undefined would read as
            // "not edited" and the update would keep the stored value.
            if (value != null) onChange(null);
            return;
          }
          const reading = read(raw);
          if (!reading) return;
          if (isEqual(reading.value, value)) {
            if (raw !== serializedValue) setUnchangedAt(serializedValue);
            return;
          }
          onChange(reading.value);
        }}
      />
      {status}
    </div>
  );
}

/** Inline confirmation chip (mint, with a check) — the `Saved` / `Deleted` ack
 *  the footer flashes after a successful mutation. */
export function ConsoleSavedTag({ children }: { children?: React.ReactNode }) {
  const { t } = useTranslation();
  return (
    <span className="astra-enter inline-flex items-center gap-1.5 text-xs font-medium text-mint-fg">
      <Check className="size-3.5" />
      {children ?? t('common:saved')}
    </span>
  );
}
