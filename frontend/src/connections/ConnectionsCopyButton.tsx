import { useEffect, useRef, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import { copyTextSafely } from './helpers';

export function ConnectionsCopyButton({
  value,
  label,
  className,
  size = 'sm',
  variant = 'outline',
}: {
  value: string;
  label?: string;
  className?: string;
  size?: 'xs' | 'sm' | 'default' | 'icon-xs' | 'icon-sm';
  variant?: 'outline' | 'ghost' | 'secondary';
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

  const onCopy = async () => {
    const ok = await copyTextSafely(value);
    if (!ok) return;
    setCopied(true);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 1600);
  };

  const isIconOnly = size === 'icon-xs' || size === 'icon-sm';
  const text = copied ? t('common:copied') : (label ?? t('common:copy'));

  return (
    <Button
      type="button"
      variant={variant}
      size={size}
      className={cn('shrink-0', className)}
      aria-label={text}
      onClick={() => void onCopy()}
    >
      {copied ? <Check className="size-3.5 text-mint-fg" aria-hidden /> : <Copy className="size-3.5" aria-hidden />}
      {!isIconOnly && <span>{text}</span>}
    </Button>
  );
}
