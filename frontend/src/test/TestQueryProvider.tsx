import type { ReactNode } from 'react';
import { useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

export type QuerySeed =
  | Record<string, unknown>
  | ReadonlyArray<readonly [readonly unknown[], unknown]>;

export function createTestQueryClient(seed?: QuerySeed): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: Infinity,
        staleTime: 0,
      },
      mutations: {
        retry: false,
      },
    },
  });
  if (seed) {
    if (Array.isArray(seed)) {
      for (const [key, value] of seed) {
        client.setQueryData(key, value);
      }
    } else {
      for (const [key, value] of Object.entries(seed)) {
        client.setQueryData([key], value);
      }
    }
  }
  return client;
}

export function TestQueryProvider({
  client,
  seed,
  children,
}: {
  client?: QueryClient;
  seed?: QuerySeed;
  children: ReactNode;
}) {
  const [internalClient] = useState(() => client ?? createTestQueryClient(seed));
  return (
    <QueryClientProvider client={client ?? internalClient}>
      {children}
    </QueryClientProvider>
  );
}
