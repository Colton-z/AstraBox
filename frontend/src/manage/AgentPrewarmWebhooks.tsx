import { useState } from 'react';
import { Check, Copy, Webhook } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  createPrewarmWebhook, deletePrewarmWebhook, listPrewarmWebhooks, rotatePrewarmWebhook,
} from '@/api';
import { ErrorNote } from '@/components/shell';
import { Button } from '@/components/ui/button';
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import type { IssuedPrewarmWebhook, PrewarmWebhook } from '@/types';
import { ConsoleDangerButton, formatDateTimeSeconds } from './console';

function CopyField({ label, value }: { label: string; value: string }) {
  const { t } = useTranslation();
  const [result, setResult] = useState<'copied' | 'failed'>();
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setResult('copied');
    } catch {
      setResult('failed');
    }
  };
  return (
    <div className="grid min-w-0 gap-1.5">
      <div className="flex min-w-0 items-center gap-2">
        <Input readOnly aria-label={label} value={value} className="min-w-0 font-mono text-xs"
          onFocus={(event) => event.currentTarget.select()} />
        <Button type="button" variant="outline" size="sm" className="shrink-0" onClick={() => void copy()}
          aria-label={t('manage:prewarm_hooks.copy', { label })}>
          {result === 'copied' ? <Check /> : <Copy />}
          {t(result === 'copied' ? 'common:copied' : 'common:copy')}
        </Button>
      </div>
      {result === 'failed' && <ErrorNote>{t('manage:prewarm_hooks.manual_copy')}</ErrorNote>}
    </div>
  );
}

export function AgentPrewarmWebhooks({ agentId, environment, canCreate, dirty }: {
  agentId: string;
  environment?: string;
  canCreate: boolean;
  dirty: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [hooks, setHooks] = useState<PrewarmWebhook[] | null>(null);
  const [name, setName] = useState('');
  const [issued, setIssued] = useState<IssuedPrewarmWebhook | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError('');
    try {
      await operation();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const reload = () => run(async () => setHooks(await listPrewarmWebhooks(agentId)));
  const create = () => run(async () => {
    setIssued(await createPrewarmWebhook(agentId, name.trim()));
    setName('');
  });
  const rotate = (id: string) => run(async () => setIssued(await rotatePrewarmWebhook(agentId, id)));
  const remove = (id: string) => run(async () => {
    await deletePrewarmWebhook(agentId, id);
    setHooks((rows) => rows?.filter((hook) => hook.webhook_id !== id) ?? null);
  });

  return (
    <Dialog open={open} onOpenChange={(next, details) => {
      if (!next && (busy || (issued && details.reason === 'outside-press'))) return;
      setOpen(next);
      setName('');
      setIssued(null);
      setHooks(null);
      if (next) void reload();
    }}>
      <DialogTrigger render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} type="button" size="sm" variant="outline" />}>
        <Webhook />{t('manage:prewarm_hooks.button')}
      </DialogTrigger>
      <DialogContent className="max-h-[85dvh] grid-cols-1 overflow-y-auto sm:max-w-lg"
        showCloseButton={!issued}>
        <DialogHeader>
          <DialogTitle>
            {issued ? t('manage:prewarm_hooks.issued', { name: issued.name })
              : t('manage:prewarm_hooks.title')}
          </DialogTitle>
          <DialogDescription>
            {issued ? t('manage:prewarm_hooks.once') : t('manage:prewarm_hooks.help')}
          </DialogDescription>
        </DialogHeader>
        {issued ? (
          <>
            <div className="grid min-w-0 gap-2">
              <span className="font-medium">{t('manage:prewarm_hooks.url')}</span>
              <CopyField label={t('manage:prewarm_hooks.url')} value={issued.url} />
              <span className="mt-2 font-medium">{t('manage:prewarm_hooks.secret')}</span>
              <CopyField label={t('manage:prewarm_hooks.secret')} value={issued.secret} />
            </div>
            <div className="grid gap-2 rounded-lg bg-muted p-3 text-sm">
              <p>{t('manage:prewarm_hooks.setup_git')}</p>
              <p>{t('manage:prewarm_hooks.setup_post')}</p>
            </div>
            <DialogFooter>
              <Button type="button" onClick={() => {
                setIssued(null);
                setHooks(null);
                void reload();
              }}>{t('manage:prewarm_hooks.done')}</Button>
            </DialogFooter>
          </>
        ) : (
          <>
            {environment && (
              <p className="text-xs text-muted-foreground">
                {t('manage:prewarm_hooks.environment', { environment })}
              </p>
            )}
            {error && <ErrorNote>{error}</ErrorNote>}
            {canCreate ? (
              <form className="grid gap-1.5" onSubmit={(event) => {
                event.preventDefault();
                if (name.trim() && !busy) void create();
              }}>
                <label htmlFor="prewarm-hook-name" className="font-medium">
                  {t('manage:prewarm_hooks.name')}
                </label>
                <div className="flex flex-col gap-2 sm:flex-row">
                  <Input id="prewarm-hook-name" placeholder={t('manage:prewarm_hooks.placeholder')}
                    value={name} autoComplete="off" maxLength={100} disabled={busy}
                    onChange={(event) => setName(event.target.value)} />
                  <Button type="submit" disabled={busy || !name.trim()}>{t('common:create')}</Button>
                </div>
              </form>
            ) : (
              <p className="text-sm text-muted-foreground">
                {t(dirty ? 'manage:prewarm_hooks.dirty' : 'manage:prewarm_hooks.disabled')}
              </p>
            )}
            {(hooks?.length || hooks === null) ? (
              <div className="grid gap-3">
                <div className="flex items-center justify-between gap-3">
                  <span className="font-medium">{t('manage:prewarm_hooks.list')}</span>
                  <Button type="button" size="sm" variant="ghost" disabled={busy}
                    onClick={() => void reload()}>
                    {t(busy ? 'common:loading' : 'common:refresh')}
                  </Button>
                </div>
                {hooks?.map((hook) => (
                  <div key={hook.webhook_id} className="grid min-w-0 gap-2 border-t pt-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium [overflow-wrap:anywhere]">{hook.name}</span>
                      <div className="flex flex-wrap gap-2">
                        <ConsoleDangerButton type="button" size="sm" disabled={busy} confirm={{
                          title: t('manage:prewarm_hooks.rotate_title', { name: hook.name }),
                          description: t('manage:prewarm_hooks.rotate_help'),
                          action: t('manage:prewarm_hooks.rotate'),
                          onConfirm: () => void rotate(hook.webhook_id),
                        }}>{t('manage:prewarm_hooks.rotate')}</ConsoleDangerButton>
                        <ConsoleDangerButton type="button" size="sm" disabled={busy} confirm={{
                          title: t('manage:prewarm_hooks.delete_title', { name: hook.name }),
                          description: t('manage:prewarm_hooks.delete_help'),
                          action: t('common:delete'),
                          onConfirm: () => void remove(hook.webhook_id),
                        }}>{t('common:delete')}</ConsoleDangerButton>
                      </div>
                    </div>
                    <CopyField label={t('manage:prewarm_hooks.named_url', { name: hook.name })}
                      value={hook.url} />
                    <span className="text-xs text-muted-foreground">
                      {hook.last_triggered_at
                        ? t('manage:prewarm_hooks.last', {
                          time: formatDateTimeSeconds(hook.last_triggered_at),
                        }) : t('manage:prewarm_hooks.never')}
                    </span>
                  </div>
                ))}
              </div>
            ) : null}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
