import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { KeyRound, LoaderCircle, Plus, RefreshCw, ShieldAlert, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import {
  MODULE_BASE,
  issueApiKey,
  listApiKeys,
  revokeApiKey,
} from '@/api';
import { ErrorNote } from '@/components/shell/ErrorNote';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty';
import { Field, FieldDescription, FieldError, FieldLabel } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { ApiKeyScope, IssuedUserApiKey, UserApiKey } from '@/types';
import { ConnectionsCopyButton } from './ConnectionsCopyButton';
import { formatHubDateTime, isFeatureUnavailableError } from './helpers';

const EXPIRY_OPTIONS = ['never', '30', '90', '365'] as const;
type ExpiryOption = (typeof EXPIRY_OPTIONS)[number];
const BASE_SCOPES: ApiKeyScope[] = ['astrabox:read', 'astrabox:write'];

function baseEndpoint(): string {
  return `${window.location.origin}${MODULE_BASE}`;
}

function envSnippet(secret: string): string {
  return `ASTRABOX_URL=${baseEndpoint()}\nASTRABOX_API_KEY=${secret}`;
}

function cliExample(): string {
  return `export ASTRABOX_URL="${baseEndpoint()}"\nexport ASTRABOX_API_KEY="<YOUR_API_KEY>"\ncurl -H "Authorization: Bearer $ASTRABOX_API_KEY" "$ASTRABOX_URL/api/v1/agents"`;
}

function a2aExample(): string {
  return `curl -H "Authorization: Bearer $ASTRABOX_API_KEY" \\\n  -H "A2A-Version: 1.0" \\\n  "${baseEndpoint()}/api/v1/agents/<AGENT_ID>/.well-known/agent-card.json"`;
}

export function ApiKeysTab({ isAdmin }: { isAdmin: boolean }) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [actionError, setActionError] = useState('');
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<UserApiKey | null>(null);

  // Issue dialog state
  const [issueOpen, setIssueOpen] = useState(false);
  const [name, setName] = useState('');
  const [scopes, setScopes] = useState<ApiKeyScope[]>(['astrabox:read', 'astrabox:write']);
  const [expiry, setExpiry] = useState<ExpiryOption>('never');
  const [issuing, setIssuing] = useState(false);
  const [issueError, setIssueError] = useState('');

  // Held in memory only until the user confirms they copied it.
  const [issued, setIssued] = useState<IssuedUserApiKey | null>(null);

  const availableScopes = useMemo<ApiKeyScope[]>(
    () => (isAdmin ? [...BASE_SCOPES, 'astrabox:admin'] : BASE_SCOPES),
    [isAdmin],
  );

  const keysQuery = useQuery<UserApiKey[]>({
    queryKey: ['user', 'api-keys'],
    queryFn: listApiKeys,
    retry: (failureCount, err) => !isFeatureUnavailableError(err) && failureCount < 2,
  });
  const unavailable = keysQuery.isError && isFeatureUnavailableError(keysQuery.error);
  const keys = unavailable ? [] : (keysQuery.data ?? null);
  const loading = keysQuery.isFetching;
  const loadError = keysQuery.isError && !unavailable ? (keysQuery.error as Error).message : '';

  const load = async () => {
    await qc.invalidateQueries({ queryKey: ['user', 'api-keys'] });
  };

  const toggleScope = (scope: ApiKeyScope, checked: boolean) => {
    setScopes((prev) => {
      const next = new Set(prev);
      if (checked) next.add(scope);
      else next.delete(scope);
      return availableScopes.filter((item) => next.has(item));
    });
  };

  const openIssueDialog = () => {
    setName('');
    setScopes(['astrabox:read', 'astrabox:write']);
    setExpiry('never');
    setIssueError('');
    setIssueOpen(true);
  };

  const submitIssue = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!name.trim() || scopes.length === 0) return;
    setIssuing(true);
    setIssueError('');
    try {
      const expiresInDays = expiry === 'never' ? null : Number(expiry);
      const created = await issueApiKey({
        name: name.trim(),
        scopes,
        expires_in_days: expiresInDays,
      });
      setIssued(created);
      setIssueOpen(false);
      setName('');
      await load();
    } catch (failure) {
      setIssueError((failure as Error).message);
    } finally {
      setIssuing(false);
    }
  };

  const confirmRevoke = async () => {
    if (!revokeTarget) return;
    const target = revokeTarget;
    setRevokeTarget(null);
    setRevokingId(target.key_id);
    setActionError('');
    try {
      await revokeApiKey(target.key_id);
      await load();
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      setRevokingId(null);
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="connections-tab-api-keys">
      {issued && (
        <Card className="border border-primary/40" data-testid="issued-api-key-panel">
          <CardHeader>
            <CardTitle>{t('manage:api_keys.issued_title', { name: issued.name })}</CardTitle>
            <CardDescription>{t('manage:api_keys.issued_intro')}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="flex items-start gap-2 rounded-lg border border-border bg-citrine-tint px-3 py-2 text-xs text-citrine-fg">
              <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
              <span className="break-words">{t('manage:api_keys.issued_once_note')}</span>
            </div>
            <div className="flex min-w-0 flex-col gap-2">
              <pre className="t-mono max-w-full overflow-x-auto rounded-lg border border-border bg-muted/40 p-3 text-xs">
                {envSnippet(issued.secret)}
              </pre>
              <div className="flex flex-wrap items-center justify-end gap-2">
                <ConnectionsCopyButton value={issued.secret} label={t('misc:connections.api_keys.copy_key')} />
                <ConnectionsCopyButton value={envSnippet(issued.secret)} label={t('misc:connections.api_keys.copy_env')} />
                <Button type="button" size="sm" onClick={() => setIssued(null)}>
                  {t('manage:api_keys.issued_done')}
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('manage:api_keys.title')}</CardTitle>
            <CardDescription className="break-words">{t('manage:api_keys.description')}</CardDescription>
          </div>
          <CardAction className="flex shrink-0 flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-10 sm:size-8"
              aria-label={t('common:refresh')}
              disabled={loading}
              onClick={() => void load()}
            >
              <RefreshCw className={loading ? 'size-4 animate-spin' : 'size-4'} aria-hidden />
            </Button>
            {!unavailable && (
              <Button
                type="button"
                size="sm"
                className="h-10 sm:h-8"
                data-testid="issue-api-key-button"
                onClick={openIssueDialog}
              >
                <Plus className="size-4" aria-hidden />
                {t('manage:api_keys.issue')}
              </Button>
            )}
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {loadError && (
            <div className="flex flex-col gap-2">
              <ErrorNote>{loadError}</ErrorNote>
              <div>
                <Button type="button" variant="outline" size="sm" onClick={() => void load()}>
                  {t('common:retry')}
                </Button>
              </div>
            </div>
          )}
          {actionError && <ErrorNote>{actionError}</ErrorNote>}

          {loading && keys === null ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : unavailable ? (
            <Empty className="border border-dashed" data-testid="api-keys-unavailable-empty">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <KeyRound aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.api_keys.unavailable_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.api_keys.unavailable_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (keys ?? []).length === 0 ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <KeyRound aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('manage:api_keys.empty_title')}</EmptyTitle>
                <EmptyDescription>{t('manage:api_keys.empty_hint')}</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button type="button" size="sm" onClick={openIssueDialog}>
                  <Plus className="size-4" aria-hidden />
                  {t('manage:api_keys.issue')}
                </Button>
              </EmptyContent>
            </Empty>
          ) : (
            <ul className="flex flex-col divide-y divide-border" data-testid="api-keys-list">
              {(keys ?? []).map((row) => (
                <li
                  key={row.key_id}
                  data-testid="api-key-item"
                  data-key-id={row.key_id}
                  className="flex min-w-0 flex-col gap-3 py-3.5 first:pt-0 last:pb-0 sm:flex-row sm:items-start sm:justify-between"
                >
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <span className="t-label min-w-0 break-words font-medium">{row.name}</span>
                      <code className="t-mono rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                        {row.key_prefix}…
                      </code>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {row.scopes.map((scope) => (
                        <Badge key={scope} variant="outline" className="t-mono text-xs">
                          {scope}
                        </Badge>
                      ))}
                    </div>
                    <p className="t-copy-sm break-words text-xs text-muted-foreground">
                      {[
                        `${t('manage:api_keys.column_expires')}: ${row.expires_at ? formatHubDateTime(row.expires_at) : t('manage:api_keys.never_expires')}`,
                        `${t('manage:api_keys.column_last_used')}: ${row.last_used_at ? formatHubDateTime(row.last_used_at) : t('manage:api_keys.never_used')}`,
                        `${t('manage:api_keys.column_created')}: ${formatHubDateTime(row.created_at)}`,
                      ].join(' · ')}
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-9 shrink-0 text-crimson-fg hover:text-crimson-fg sm:h-7"
                    disabled={revokingId === row.key_id}
                    aria-label={t('misc:connections.api_keys.revoke_aria', { name: row.name })}
                    onClick={() => setRevokeTarget(row)}
                  >
                    <Trash2 className="size-3.5" aria-hidden />
                    {t('manage:api_keys.revoke')}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t('misc:connections.api_keys.quickstart_title')}</CardTitle>
          <CardDescription>{t('misc:connections.api_keys.quickstart_intro')}</CardDescription>
        </CardHeader>
        <CardContent className="grid min-w-0 grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="flex min-w-0 flex-col gap-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium">{t('misc:connections.api_keys.cli_label')}</span>
              <ConnectionsCopyButton value={cliExample()} size="xs" />
            </div>
            <pre className="t-mono max-w-full overflow-x-auto rounded-lg border border-border bg-muted/40 p-3 text-xs">
              {cliExample()}
            </pre>
          </div>
          <div className="flex min-w-0 flex-col gap-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium">{t('misc:connections.api_keys.a2a_label')}</span>
              <ConnectionsCopyButton value={a2aExample()} size="xs" />
            </div>
            <pre className="t-mono max-w-full overflow-x-auto rounded-lg border border-border bg-muted/40 p-3 text-xs">
              {a2aExample()}
            </pre>
          </div>
        </CardContent>
      </Card>

      {/* Issue API key dialog */}
      <Dialog open={issueOpen} onOpenChange={setIssueOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{t('manage:api_keys.issue_title')}</DialogTitle>
            <DialogDescription>{t('manage:api_keys.issue_intro')}</DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" onSubmit={(event) => void submitIssue(event)}>
            <Field>
              <FieldLabel htmlFor="connections-api-key-name">{t('manage:api_keys.field_name')}</FieldLabel>
              <Input
                id="connections-api-key-name"
                value={name}
                placeholder={t('manage:api_keys.field_name_placeholder')}
                readOnly={issuing}
                onChange={(event) => {
                  setName(event.target.value);
                  setIssueError('');
                }}
              />
              <FieldDescription>{t('manage:api_keys.field_name_help')}</FieldDescription>
            </Field>
            <Field>
              <FieldLabel>{t('manage:api_keys.field_scopes')}</FieldLabel>
              <div className="flex flex-col gap-2">
                {availableScopes.map((item) => {
                  const checkboxId = `connections-api-key-scope-${item.replace(':', '-')}`;
                  return (
                    <label
                      key={item}
                      htmlFor={checkboxId}
                      className="flex min-h-8 cursor-pointer items-start gap-2.5 text-sm sm:min-h-0"
                    >
                      <Checkbox
                        id={checkboxId}
                        className="mt-0.5 shrink-0"
                        checked={scopes.includes(item)}
                        onCheckedChange={(checked) => toggleScope(item, checked === true)}
                      />
                      <span className="flex min-w-0 flex-col gap-0.5 sm:flex-row sm:flex-wrap sm:items-baseline sm:gap-x-2">
                        <span className="t-mono text-xs">{item}</span>
                        <span className="text-xs text-muted-foreground">
                          {t(`manage:api_keys.scope_label_${item.split(':')[1]}`)}
                        </span>
                      </span>
                    </label>
                  );
                })}
              </div>
              <FieldDescription>{t('manage:api_keys.field_scopes_help')}</FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor="connections-api-key-expiry">{t('manage:api_keys.field_expires')}</FieldLabel>
              <Select
                value={expiry}
                onValueChange={(value) => {
                  if (typeof value === 'string' && (EXPIRY_OPTIONS as readonly string[]).includes(value)) {
                    setExpiry(value as ExpiryOption);
                  }
                }}
              >
                <SelectTrigger id="connections-api-key-expiry" className="w-full">
                  <SelectValue>{t(`manage:api_keys.expiry_${expiry}`)}</SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {EXPIRY_OPTIONS.map((opt) => (
                    <SelectItem key={opt} value={opt}>
                      {t(`manage:api_keys.expiry_${opt}`)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <FieldDescription>{t('manage:api_keys.field_expires_help')}</FieldDescription>
              {issueError && <FieldError>{issueError}</FieldError>}
            </Field>
            <DialogFooter>
              <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={issuing || !name.trim() || scopes.length === 0}>
                {issuing ? t('misc:connections.api_keys.issuing') : t('manage:api_keys.issue')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Revoke confirmation AlertDialog */}
      <AlertDialog open={revokeTarget !== null} onOpenChange={(open) => { if (!open) setRevokeTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {revokeTarget
                ? t('misc:connections.api_keys.revoke_title', { name: revokeTarget.name })
                : ''}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.api_keys.revoke_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmRevoke()}>
              {t('manage:api_keys.revoke')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
