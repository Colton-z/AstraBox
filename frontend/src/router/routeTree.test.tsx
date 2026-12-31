import { describe, expect, it } from 'vitest';
import { QueryClient } from '@tanstack/react-query';
import { createMemoryHistory, createRouter } from '@tanstack/react-router';
import { routeTree } from '../routeTree.gen';
import { parsePlainSearch, stringifyPlainSearch } from './navigation';

function makeRouter(initialUrl: string) {
  return createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: [initialUrl] }),
    context: { queryClient: new QueryClient() },
    parseSearch: parsePlainSearch,
    stringifySearch: stringifyPlainSearch,
  });
}

describe('TanStack Router routeTree integrity', () => {
  it.each([
    ['/manage/sessions', '/manage/sessions/', {}],
    [
      '/manage/sessions/fdab2131-bcb6-5a82-adae-5c7fdd8fe632',
      '/manage/sessions/$sessionId',
      { sessionId: 'fdab2131-bcb6-5a82-adae-5c7fdd8fe632' },
    ],
    ['/manage/agents', '/manage/agents/', {}],
    ['/manage/agents/new', '/manage/agents/new', {}],
    ['/manage/agents/ag-1', '/manage/agents/$agentId/', { agentId: 'ag-1' }],
    ['/manage/agents/ag-1/sessions', '/manage/agents/$agentId/sessions', { agentId: 'ag-1' }],
    ['/manage/assistants/new', '/manage/assistants/new', {}],
    ['/manage/assistants/asst-1', '/manage/assistants/$assistantId', { assistantId: 'asst-1' }],
    ['/manage/runtime-profiles/new', '/manage/runtime-profiles/new', {}],
    ['/manage/runtime-profiles/hermes', '/manage/runtime-profiles/$name', { name: 'hermes' }],
    ['/manage/deployments/dep-1', '/manage/deployments/$deploymentId', { deploymentId: 'dep-1' }],
    ['/manage/credentials/v-1', '/manage/credentials/$vaultId', { vaultId: 'v-1' }],
    ['/manage/sandboxes/sbx-1', '/manage/sandboxes/$sandboxId', { sandboxId: 'sbx-1' }],
    ['/agents', '/_workspace/agents/', {}],
    ['/agents/ag-1', '/_workspace/agents/$agentId', { agentId: 'ag-1' }],
    ['/artifacts', '/_workspace/artifacts/', {}],
    ['/artifacts/art-1', '/_workspace/artifacts/$id', { id: 'art-1' }],
    ['/legal/privacy', '/$', { _splat: 'legal/privacy' }],
    ['/support', '/$', { _splat: 'support' }],
    ['/billing', '/$', { _splat: 'billing' }],
    ['/login', '/login', {}],
  ])('matches %s as leaf route %s', (url, expectedLeafId, expectedParams) => {
    const router = makeRouter(url);
    const [matchedRoutes, rawParams] = router.getMatchedRoutes(url);
    const leaf = matchedRoutes[matchedRoutes.length - 1];
    expect(leaf.id).toBe(expectedLeafId);
    expect(rawParams).toMatchObject(expectedParams);
  });
});
