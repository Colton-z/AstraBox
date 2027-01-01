import { useCallback } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';

import { adminListSandboxes } from '@/api';
import type { AdminSandboxSummary } from '@/types';

import {
  ConsoleCard,
  ConsoleCopyValue,
  ConsoleErrorState,
  ConsoleFact,
  ConsoleFactRail,
  ConsoleFieldRow,
  ConsoleRecordLoading,
  ConsoleRecordPage,
  formatDateTime,
  useRecordCrumb,
} from './console';
import { SandboxDiagnosticsPanel } from './SandboxDiagnosticsPanel';
import { SandboxSecurityPanel } from './SandboxSecurityPanel';
import {
  sandboxImage,
  sandboxStateLabel,
  sandboxStateTone,
  shortId,
} from './sandboxConfig';
import { useKeepCurrent } from '@/hooks/useKeepCurrent';

// The list is paged; a record reached by URL has to be found in it. One wide
// page covers every deployment this console is used on, and a sandbox outside
// it is reported as not found rather than silently rendered as missing.
const LOOKUP_PAGE_SIZE = 200;

/**
 * One sandbox, on its own page.
 *
 * Containment and diagnostics are whole panels — a security posture with its
 * own rows, and a set of reports fetched one at a time. Each is a card of its
 * own rather than the `value` of a label/value field, which would render a
 * panel as if it were a single fact, in a column too narrow to read it
 * (docs/frontend-design.md §3).
 *
 * Nothing is editable: a sandbox is the deployment's own object, and the
 * console reports it.
 */
export default function SandboxDetailPage() {
  const { sandboxId = '' } = useParams();
  const { t } = useTranslation();

  const sandboxQuery = useQuery({
    queryKey: ['admin', 'sandboxes', 'lookup', LOOKUP_PAGE_SIZE],
    staleTime: 15_000,
    queryFn: () => adminListSandboxes({ pageSize: LOOKUP_PAGE_SIZE }),
    select: (page): AdminSandboxSummary | null =>
      (page.items ?? []).find((s) => s.sandbox_id === sandboxId) ?? null,
  });

  const sandbox = sandboxQuery.data ?? null;
  const loading = sandboxQuery.isPending || sandboxQuery.isFetching;
  const error = sandboxQuery.isError
    ? (sandboxQuery.error as Error).message
    : sandboxQuery.data === null
      ? t('manage:sandboxes.not_found', { id: sandboxId })
      : '';

  useRecordCrumb(sandbox ? shortId(sandbox.sandbox_id) : t('common:sandbox'));

  const refetch = sandboxQuery.refetch;
  const load = useCallback(async () => {
    await refetch();
  }, [refetch]);
  useKeepCurrent(load);

  if (loading && !sandbox) {
    return (
      <ConsoleRecordPage title={t('common:sandbox')}>
        <ConsoleRecordLoading />
      </ConsoleRecordPage>
    );
  }

  if (!sandbox) {
    return (
      <ConsoleRecordPage title={t('common:sandbox')}>
        <ConsoleErrorState
          title={t('manage:sandboxes.error_title')}
          detail={error}
          onRetry={() => void load()}
        />
      </ConsoleRecordPage>
    );
  }

  const metadata = sandbox.metadata ?? {};
  const entrypoint = sandbox.entrypoint ?? [];

  return (
    <ConsoleRecordPage
      title={shortId(sandbox.sandbox_id)}
      status={{ tone: sandboxStateTone(sandbox.state), label: sandboxStateLabel(sandbox.state) }}
      rail={
        <ConsoleFactRail>
          {/* Mono: the backend's registered name is what goes in
              ASTRABOX_SANDBOX_BACKEND and what a log line says (§6). */}
          <ConsoleFact
            label={t('manage:sandboxes.field_backend')}
            value={sandbox.backend ? <span className="font-mono">{sandbox.backend}</span> : '—'}
          />
          <ConsoleFact
            label={t('manage:sandboxes.col_image')}
            value={<span className="font-mono">{sandboxImage(sandbox)}</span>}
          />
          <ConsoleFact
            label={t('common:created_at')}
            value={formatDateTime(sandbox.created_at) || '—'}
          />
          <ConsoleFact
            label={t('manage:sandboxes.col_expires')}
            value={formatDateTime(sandbox.expires_at) || '—'}
          />
        </ConsoleFactRail>
      }
    >
      <ConsoleCard title={t('manage:sandboxes.section_overview')}>
        <ConsoleFieldRow label={t('manage:sandboxes.field_sandbox_id')}>
          <ConsoleCopyValue value={sandbox.sandbox_id} label={t('manage:sandboxes.field_sandbox_id')} />
        </ConsoleFieldRow>
        <ConsoleFieldRow label={t('manage:sandboxes.col_session')}>
          {/* Attribution is the box's own create metadata or nothing: a box
              without it is unattributed, never joined to a session by id shape
              or create order. Where the box does name one, this is that id — a
              link, not a lookup. */}
          {sandbox.session_id ? (
            <div className="flex min-w-0 items-center gap-1.5">
              <Link
                to={`/manage/sessions/${encodeURIComponent(sandbox.session_id)}`}
                className="t-mono min-w-0 flex-1 truncate underline underline-offset-2 hover:text-foreground"
                title={sandbox.session_id}
              >
                {sandbox.session_id}
              </Link>
              <ConsoleCopyValue
                value={sandbox.session_id}
                display=""
                label={t('manage:sandboxes.col_session')}
                className="w-auto shrink-0"
                valueClassName="sr-only"
              />
            </div>
          ) : (
            <p className="text-muted-foreground">{t('manage:sandboxes.no_session_claim')}</p>
          )}
        </ConsoleFieldRow>
        <ConsoleFieldRow label={t('manage:sandboxes.field_entrypoint')}>
          <p className="font-mono break-words select-text">
            {entrypoint.length ? entrypoint.join(' ') : '—'}
          </p>
        </ConsoleFieldRow>
        {Object.keys(metadata).length > 0 && (
          <ConsoleFieldRow label={t('manage:sandboxes.field_metadata')} labelsGroup>
            <pre tabIndex={0} className="console-scroll max-h-40 overflow-auto whitespace-pre-wrap rounded-md border bg-muted/40 px-2.5 py-2 font-mono text-11 leading-5">
              {JSON.stringify(metadata, null, 2)}
            </pre>
          </ConsoleFieldRow>
        )}
      </ConsoleCard>

      <ConsoleCard title={t('manage:sandboxes.section_security')}>
        <SandboxSecurityPanel sandboxId={sandbox.sandbox_id} />
      </ConsoleCard>

      <ConsoleCard title={t('manage:sandboxes.section_diagnostics')}>
        <SandboxDiagnosticsPanel sandboxId={sandbox.sandbox_id} />
      </ConsoleCard>
    </ConsoleRecordPage>
  );
}
