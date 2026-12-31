import { useCallback, useMemo, useState } from 'react';
import { Plus, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { USER_CURRENT_QUERY_KEY } from '@/lib/queryClient';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { ErrorNote, PageShell } from '@/components/shell';
import { CodeBlock, CodeBlockCopyButton } from '@/components/ai-elements/code-block';
import {
  MODULE_BASE,
  getCurrentUser,
  issueApiKey,
  listApiKeys,
  revokeApiKey,
} from '@/api';
import type { ApiKeyScope, IssuedUserApiKey, UserApiKey } from '@/types';

import {
  ConsoleCard,
  ConsoleDangerButton,
  ConsoleEmptyState,
  ConsoleFieldRow,
  ConsolePageHeader,
  ConsoleSelect,
  ConsoleTable,
  ConsoleTableSkeleton,
  ConsoleTextField,
  type ConsoleColumn,
} from './console';
import { formatDateTime } from './agentConfig';
import { useKeepCurrent } from '@/hooks/useKeepCurrent';

const EXPIRY_OPTIONS = ['never', '30', '90', '365'] as const;
type ExpiryOption = (typeof EXPIRY_OPTIONS)[number];

const BASE_SCOPES: ApiKeyScope[] = ['astrabox:read', 'astrabox:write'];

function envSnippet(secret: string): string {
  const url = `${window.location.origin}${MODULE_BASE}`;
  return `ASTRABOX_URL=${url}\nASTRABOX_API_KEY=${secret}`;
}

export default function ApiKeysPage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const userQuery = useQuery({
    queryKey: USER_CURRENT_QUERY_KEY,
    queryFn: getCurrentUser,
  });
  const isAdmin = userQuery.data?.is_admin === true;

  const [actionError, setActionError] = useState('');
  const [name, setName] = useState('');
  const [scopes, setScopes] = useState<ApiKeyScope[]>(['astrabox:read', 'astrabox:write']);
  const [expiry, setExpiry] = useState<ExpiryOption>('never');
  const [issuing, setIssuing] = useState(false);
  const [revoking, setRevoking] = useState('');
  const [issued, setIssued] = useState<IssuedUserApiKey | null>(null);

  const keysQuery = useQuery<UserApiKey[]>({
    queryKey: ['user', 'api-keys'],
    staleTime: 30_000,
    queryFn: listApiKeys,
  });

  const refetch = keysQuery.refetch;
  const load = useCallback(async () => {
    setActionError('');
    await refetch();
  }, [refetch]);
  useKeepCurrent(load);

  const keys = keysQuery.data ?? [];
  const loading = keysQuery.isPending || keysQuery.isFetching;
  const error = actionError || (keysQuery.isError ? (keysQuery.error as Error).message : '');

  const availableScopes = useMemo<ApiKeyScope[]>(
    () => (isAdmin ? [...BASE_SCOPES, 'astrabox:admin'] : BASE_SCOPES),
    [isAdmin],
  );

  const toggleScope = (scope: ApiKeyScope, checked: boolean) => {
    setScopes((prev) => {
      const next = new Set(prev);
      if (checked) next.add(scope);
      else next.delete(scope);
      return availableScopes.filter((item) => next.has(item));
    });
  };

  const issue = async () => {
    if (!name.trim() || scopes.length === 0) return;
    setIssuing(true);
    setActionError('');
    try {
      const expiresInDays = expiry === 'never' ? null : Number(expiry);
      setIssued(
        await issueApiKey({
          name: name.trim(),
          scopes,
          expires_in_days: expiresInDays,
        }),
      );
      setName('');
      setScopes(['astrabox:read', 'astrabox:write']);
      setExpiry('never');
      await qc.invalidateQueries({ queryKey: ['user', 'api-keys'] });
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setIssuing(false);
    }
  };

  const revoke = async (keyId: string) => {
    setActionError('');
    setRevoking(keyId);
    try {
      await revokeApiKey(keyId);
      await qc.invalidateQueries({ queryKey: ['user', 'api-keys'] });
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setRevoking('');
    }
  };

  const columns = useMemo<ConsoleColumn<UserApiKey>[]>(
    () => [
      {
        key: 'name',
        header: t('manage:api_keys.column_name'),
        intent: 'name',
        cell: (row) => (
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="truncate">{row.name}</span>
            <span className="t-mono truncate text-xs text-muted-foreground">{row.key_prefix}…</span>
          </div>
        ),
      },
      {
        key: 'scopes',
        header: t('manage:api_keys.column_scopes'),
        intent: 'text',
        cell: (row) => (
          <div className="flex max-w-full flex-wrap justify-end gap-1 md:justify-start">
            {row.scopes.map((scope) => (
              <Badge key={scope} variant="outline" className="font-mono text-xs">
                {scope}
              </Badge>
            ))}
          </div>
        ),
      },
      {
        key: 'expires_at',
        header: t('manage:api_keys.column_expires'),
        intent: 'timestamp',
        cell: (row) =>
          row.expires_at
            ? formatDateTime(String(row.expires_at))
            : t('manage:api_keys.never_expires'),
      },
      {
        key: 'last_used_at',
        header: t('manage:api_keys.column_last_used'),
        intent: 'timestamp',
        cell: (row) =>
          row.last_used_at
            ? formatDateTime(String(row.last_used_at))
            : t('manage:api_keys.never_used'),
      },
      {
        key: 'created_at',
        header: t('manage:api_keys.column_created'),
        intent: 'timestamp',
        cell: (row) => formatDateTime(row.created_at),
      },
      {
        key: 'actions',
        header: '',
        intent: 'compact',
        cell: (row) => (
          <ConsoleDangerButton
            size="sm"
            disabled={revoking === row.key_id}
            onClick={() => void revoke(row.key_id)}
          >
            {t('manage:api_keys.revoke')}
          </ConsoleDangerButton>
        ),
      },
    ],
    [t, revoking],
  );

  return (
    <PageShell>
      <ConsolePageHeader
        title={t('manage:api_keys.title')}
        description={t('manage:api_keys.description')}
        actions={
          <Button variant="outline" onClick={() => void load()} disabled={loading}>
            <RefreshCw className="size-4" />
            {t('common:refresh')}
          </Button>
        }
      />
      <div className="flex flex-1 flex-col gap-4">
        {error && <ErrorNote>{error}</ErrorNote>}

        {issued ? (
          <ConsoleCard
            title={t('manage:api_keys.issued_title', { name: issued.name })}
            intro={t('manage:api_keys.issued_intro')}
            note={t('manage:api_keys.issued_once_note')}
          >
            <div className="min-w-0 max-w-full overflow-x-auto">
              <CodeBlock code={envSnippet(issued.secret)} language="bash">
                <CodeBlockCopyButton />
              </CodeBlock>
            </div>
            <div className="mt-4 flex justify-end">
              <Button size="sm" className="w-full sm:w-auto" onClick={() => setIssued(null)}>
                {t('manage:api_keys.issued_done')}
              </Button>
            </div>
          </ConsoleCard>
        ) : (
          <ConsoleCard
            title={t('manage:api_keys.issue_title')}
            intro={t('manage:api_keys.issue_intro')}
          >
            <ConsoleFieldRow
              label={t('manage:api_keys.field_name')}
              htmlFor="api-key-name"
              help={t('manage:api_keys.field_name_help')}
              required
            >
              <ConsoleTextField
                id="api-key-name"
                value={name}
                onChange={setName}
                mono={false}
                placeholder={t('manage:api_keys.field_name_placeholder')}
              />
            </ConsoleFieldRow>
            <ConsoleFieldRow
              label={t('manage:api_keys.field_scopes')}
              help={t('manage:api_keys.field_scopes_help')}
              required
            >
              <div className="flex flex-col gap-2 py-1">
                {availableScopes.map((item) => {
                  const id = `api-key-scope-${item.replace(':', '-')}`;
                  return (
                    <label
                      key={item}
                      htmlFor={id}
                      className="flex min-h-8 cursor-pointer items-start gap-2.5 py-0.5 text-sm sm:min-h-0"
                    >
                      <Checkbox
                        id={id}
                        className="mt-0.5 shrink-0"
                        checked={scopes.includes(item)}
                        onCheckedChange={(checked) => toggleScope(item, checked === true)}
                      />
                      <span className="flex min-w-0 flex-col gap-0.5 sm:flex-row sm:flex-wrap sm:items-baseline sm:gap-x-2">
                        <span className="font-mono text-xs">{item}</span>
                        <span className="text-muted-foreground text-xs">
                          {t(`manage:api_keys.scope_label_${item.split(':')[1]}`)}
                        </span>
                      </span>
                    </label>
                  );
                })}
              </div>
            </ConsoleFieldRow>
            <ConsoleFieldRow
              label={t('manage:api_keys.field_expires')}
              htmlFor="api-key-expiry"
              help={t('manage:api_keys.field_expires_help')}
            >
              <ConsoleSelect
                id="api-key-expiry"
                value={expiry}
                onChange={(value) => {
                  if ((EXPIRY_OPTIONS as readonly string[]).includes(value)) {
                    setExpiry(value as ExpiryOption);
                  }
                }}
                options={[
                  { value: 'never', label: t('manage:api_keys.expiry_never') },
                  { value: '30', label: t('manage:api_keys.expiry_30') },
                  { value: '90', label: t('manage:api_keys.expiry_90') },
                  { value: '365', label: t('manage:api_keys.expiry_365') },
                ]}
              />
            </ConsoleFieldRow>
            <div className="mt-4 flex justify-end">
              <Button
                size="sm"
                className="w-full sm:w-auto"
                onClick={() => void issue()}
                disabled={issuing || !name.trim() || scopes.length === 0}
              >
                <Plus className="size-4" />
                {t('manage:api_keys.issue')}
              </Button>
            </div>
          </ConsoleCard>
        )}

        <ConsoleCard title={t('manage:api_keys.list_title')}>
          {loading ? (
            <ConsoleTableSkeleton columns={columns} rows={3} />
          ) : keys.length === 0 ? (
            <ConsoleEmptyState
              title={t('manage:api_keys.empty_title')}
              hint={t('manage:api_keys.empty_hint')}
            />
          ) : (
            <ConsoleTable
              columns={columns}
              rows={keys}
              rowKey={(row) => row.key_id}
              empty={t('manage:api_keys.empty_title')}
            />
          )}
        </ConsoleCard>
      </div>
    </PageShell>
  );
}
