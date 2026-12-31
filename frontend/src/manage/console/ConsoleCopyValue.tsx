import { useEffect, useRef, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';

/**
 * Truncated machine identity (ID, key, endpoint URL) with a one-tap copy
 * button so operators on touch viewports never have to drag-select a UUID.
 */
export function ConsoleCopyValue({
  value,
  display,
  label,
  className,
  valueClassName,
  fixedField = false,
}: {
  value: string;
  /** Optional shortened display text while copying the full `value`. */
  display?: string;
  /** Accessible subject name for the copy button (e.g. "Session ID"). */
  label?: string;
  className?: string;
  valueClassName?: string;
  /** Render inside the console's read-only dashed field surface. */
  fixedField?: boolean;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* Clipboard may be blocked on insecure origins or denied by browser policy. */
    }
  };

  const buttonLabel = copied
    ? t('common:copied')
    : label
      ? t('manage:console.copy_value_label', { label })
      : t('manage:console.copy_value');

  return (
    <span
      className={cn(
        'flex min-w-0 max-w-full items-center gap-1.5',
        fixedField && 'console-input console-input--fixed py-1 pr-1.5',
        className,
      )}
    >
      <span
        className={cn('t-mono min-w-0 flex-1 truncate select-text', valueClassName)}
        title={value}
      >
        {display ?? value}
      </span>
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        className="size-8 shrink-0 text-muted-foreground hover:text-foreground sm:size-6"
        aria-label={buttonLabel}
        onClick={(event) => {
          event.stopPropagation();
          void copy();
        }}
      >
        {copied ? <Check className="size-3.5 text-mint-fg" /> : <Copy className="size-3.5" />}
      </Button>
    </span>
  );
}
