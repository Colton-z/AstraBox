import { useTranslation } from 'react-i18next';

import { AppTopbar, PageShell } from '@/components/shell';
import { ConnectionsPanel } from '@/settings/ConnectionsPanel';

/**
 * Legacy standalone wrapper around ConnectionsPanel kept for existing route
 * tests. In the main app `/connections` redirects into the unified Settings modal.
 */
export function ConnectionsPage() {
  const { t } = useTranslation();

  return (
    <div className="flex h-full min-h-0 flex-col">
      <AppTopbar
        crumbs={[{ label: t('misc:connections.title') }]}
        trailLabel={t('shell:breadcrumb_navigation')}
      />
      <PageShell measure="wide" className="gap-4 sm:gap-5">
        <ConnectionsPanel />
      </PageShell>
    </div>
  );
}
