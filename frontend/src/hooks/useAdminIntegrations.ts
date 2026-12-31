import { useQuery } from '@tanstack/react-query';

import { adminListIntegrations, getCurrentUser } from '@/api';
import { useOptionalAuthProbe } from '@/hooks/useAuthProbe';
import { USER_CURRENT_QUERY_KEY } from '@/lib/queryClient';

/** Public Agent readers may enter the console without platform admin access. */
export function useAdminIntegrations() {
  const auth = useOptionalAuthProbe();
  const probeUser = auth?.probe?.mode === 'signed-in' ? auth.probe.user : undefined;
  const knownAdmin = probeUser?.is_admin !== undefined
    ? probeUser.is_admin
    : (Array.isArray(probeUser?.roles) ? probeUser.roles.includes('admin') : undefined);

  // When bootstrap already resolved `is_admin`, skip waiting for `user/current`
  // so `admin/integrations` & `admin/navigation-summary` fire in parallel immediately.
  const user = useQuery({
    queryKey: USER_CURRENT_QUERY_KEY,
    queryFn: getCurrentUser,
    enabled: knownAdmin === undefined,
  });
  const isAdmin = knownAdmin !== undefined ? knownAdmin : user.data?.is_admin === true;
  const integrations = useQuery({
    queryKey: ['admin', 'integrations'],
    queryFn: adminListIntegrations,
    enabled: isAdmin,
  });

  return {
    isAdmin,
    data: isAdmin ? integrations.data : undefined,
    error: (knownAdmin === undefined ? user.error : undefined) ?? (isAdmin ? integrations.error : undefined),
  };
}
