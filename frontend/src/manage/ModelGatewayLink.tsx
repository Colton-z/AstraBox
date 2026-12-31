import { useTranslation } from 'react-i18next';
import { ArrowUpRight } from 'lucide-react';

import { useAdminIntegrations } from '@/hooks/useAdminIntegrations';
import { ErrorNote } from '@/components/shell';
import { keepsLastRead } from '@/hooks/useKeepCurrent';

function isSafeGatewayUrl(value: string): boolean {
  const trimmed = value.trim();
  if (!trimmed || /[\x00-\x20\x7f]/.test(trimmed)) return false;
  if (trimmed.startsWith('/')) {
    return !trimmed.startsWith('//') && !trimmed.includes('\\');
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

/** Reuse the deployment's management link for platform administrators only. */
export function ModelGatewayLink() {
  const { t } = useTranslation();
  const { isAdmin, data, error } = useAdminIntegrations();
  if (!isAdmin) {
    return null;
  }
  if (error && !keepsLastRead(error, { background: true }, data !== undefined)) {
    return <ErrorNote>{t('manage:nav.integrations_unavailable')}</ErrorNote>;
  }
  const gateways = (data?.services ?? []).filter(
    (service) => service.category === 'model_gateway' && isSafeGatewayUrl(service.admin_url),
  );
  return <>{gateways.map((service) => (
    <a key={service.id} href={service.admin_url} target="_blank" rel="noopener noreferrer"
      className="inline-flex items-center gap-1 text-primary underline-offset-4 hover:underline">
      {t('misc:agent_form.fields.model.manage_gateway', { name: service.name })}
      <ArrowUpRight className="size-3.5" aria-hidden="true" />
      <span className="sr-only">{t('manage:nav.opens_new_tab')}</span>
    </a>
  ))}</>;
}
