import { createRouter } from '@tanstack/react-router';

import { MODULE_BASE } from '@/api';
import { queryClient } from '@/lib/queryClient';
import { parsePlainSearch, stringifyPlainSearch } from './navigation';
import { routeTree } from '../routeTree.gen';

export type AppRouterContext = {
  queryClient: typeof queryClient;
};

export function createAppRouter() {
  return createRouter({
    routeTree,
    basepath: MODULE_BASE || '/',
    context: { queryClient },
    defaultPreload: 'intent',
    defaultPreloadStaleTime: 0,
    parseSearch: parsePlainSearch,
    stringifySearch: stringifyPlainSearch,
  });
}

declare module '@tanstack/react-router' {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}
