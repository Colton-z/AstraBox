import { describe, it, expect, beforeAll, afterEach, vi } from 'vitest';

import i18n from './i18n';
import type { FormSchema } from './types';
import {
  adminListSessions,
  adminReadSandboxDiagnostics,
  adminReadSandboxSecurity,
  createAgent,
  deleteSessionFiles,
  getCurrentUser,
  getAdminVaultCatalog,
  isRequestAbortError,
  issueApiKey,
  listApiKeys,
  probeAuthSession,
  revokeApiKey,
  revokeMcpClientToken,
  startAgentConversation,
  updateAgent,
  uploadSessionFiles,
  transcribeSpeechInput,
} from './api';
import { onQuotaExceeded } from './components/billing/quota';

// Behavioral tests for the send()/error-shaping chain in api.ts. None of
// normalizeLegacyApiError / appendStructuredApiErrorEvidence / compactApiErrorEvidence
// / buildUnexpectedResponseMessage are exported — they are private
// wire-formatting details — so they are exercised the way the app reaches
// them: through an exported call (getCurrentUser, the simplest GET) with
// global.fetch mocked to return representative (including malformed) payloads,
// and assertions on the resulting resolved value / thrown Error.
//
// This suite runs under this project's vitest `environment: 'node'` (see
// vitest.config.ts) — there is no `window`. requestPathForEvidence's
// `new URL(url, window.location.origin)` therefore always throws and falls
// back to the raw request path in its catch, which is what the assertions
// below encode; that equals the parsed pathname anyway, since every call here
// uses a root-relative, query-free URL.

beforeAll(async () => {
  await i18n.changeLanguage('en');
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubFetchResolved(response: Response): ReturnType<typeof vi.fn> {
  const mockFetch = vi.fn().mockResolvedValue(response);
  vi.stubGlobal('fetch', mockFetch);
  return mockFetch;
}

function stubFetchRejected(error: unknown): ReturnType<typeof vi.fn> {
  const mockFetch = vi.fn().mockRejectedValue(error);
  vi.stubGlobal('fetch', mockFetch);
  return mockFetch;
}

function stubFetchJson(body: unknown): ReturnType<typeof vi.fn> {
  const mockFetch = vi.fn().mockImplementation(() => Promise.resolve(jsonResponse(body)));
  vi.stubGlobal('fetch', mockFetch);
  return mockFetch;
}

// The body reaches `fetch` as bytes, not as a JSON string: the generated client
// serializes into a `Request`, and the transport takes the body back off it as
// an ArrayBuffer so that replaying an upload resends binary unchanged. What
// these tests assert is the bytes sent, and that a replay sends them again;
// decoding is how the assertion reads them.
function sentBody(init: RequestInit): string {
  const body = init.body;
  if (body === undefined || body === null) return '';
  if (typeof body === 'string') return body;
  return new TextDecoder().decode(body as ArrayBuffer);
}

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
    ...init,
  });
}

const AGENT_SCHEMA: FormSchema = {
  version: 1,
  groups: [{ id: 'identity' }, { id: 'runtime' }],
  fields: [
    { key: 'name', type: 'string', group: 'identity' },
    { key: 'model', type: 'string', group: 'runtime' },
    { key: 'runtime_profile_name', type: 'runtime_profile_ref', group: 'runtime' },
  ],
};

it('uploads voice audio with its MIME type and session identity without a provider key', async () => {
  const fetch = stubFetchJson({ code: 'OK', message: 'ok', data: { text: 'hello' } });
  const audio = new Blob([new Uint8Array([0, 255, 128, 65])], { type: 'audio/mp4' });
  const result = await transcribeSpeechInput('session-voice', 'voice-local', audio, new AbortController().signal);
  expect(result).toBe('hello');
  expect(fetch).toHaveBeenCalledTimes(1);
  const [url, init] = fetch.mock.calls[0] as [string, RequestInit];
  expect(url).toBe('/api/v1/sessions/session-voice/speech-input');
  const headers = new Headers(init.headers);
  expect(headers.has('content-type')).toBe(false);
  expect(init.body).toBeInstanceOf(FormData);
  expect(headers.has('authorization')).toBe(false);
  expect(init.credentials).toBe('include');
  const request = new Request('http://test/upload', init);
  const form = await request.formData();
  expect(form.get('model')).toBe('voice-local');
  const recording = form.get('file') as File;
  expect(recording.type).toBe('audio/mp4');
  expect(new Uint8Array(await recording.arrayBuffer())).toEqual(new Uint8Array([0, 255, 128, 65]));
});

it('does not replay a voice upload when the network loses the response', async () => {
  const fetch = stubFetchRejected(new TypeError('Network disconnected'));
  await expect(transcribeSpeechInput('s', 'voice-cloud', new Blob(['audio'], { type: 'audio/webm' }), new AbortController().signal)).rejects.toThrow();
  expect(fetch).toHaveBeenCalledTimes(1);
});

describe('request() success path', () => {
  it('resolves with payload.data and issues a same-origin, credentialed JSON request', async () => {
    const mockFetch = stubFetchResolved(
      jsonResponse({ code: 'OK', message: 'ok', data: { user_id: 'u1', display_name: 'Ada' } }),
    );

    await expect(getCurrentUser()).resolves.toEqual({ user_id: 'u1', display_name: 'Ada' });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/user/current');
    expect(init.credentials).toBe('include');
    expect((init.headers as Headers).get('content-type')).toBe('application/json');
  });

  it('is still treated as a failure when HTTP 200 carries a non-OK application code', async () => {
    stubFetchResolved(jsonResponse({ code: 'APP_FAIL', message: 'business rule violated', data: null }));
    await expect(getCurrentUser()).rejects.toThrow('APP_FAIL: business rule violated');
  });
});

describe('request() structured error envelope', () => {
  it('prefers error.user_message and appends category/detail/trace_id evidence exactly once each', async () => {
    stubFetchResolved(
      jsonResponse(
        {
          code: 'ERR',
          message: 'ignored top-level message',
          data: null,
          error: {
            code: 'SOME_CODE',
            category: 'validation',
            user_message: 'Something went wrong',
            debug_message: 'stack trace info',
            evidence: { trace_id: 'abc123' },
          },
        },
        { status: 400 },
      ),
    );

    await expect(getCurrentUser()).rejects.toThrow(
      'SOME_CODE: Something went wrong (category=validation; detail=stack trace info; trace_id=abc123)',
    );
  });

  it('keeps cleanup data actionable when a structured category is also present', async () => {
    stubFetchResolved(
      jsonResponse(
        {
          code: 'SESSION_SANDBOX_DESTRUCTION_UNCONFIRMED',
          message: 'ignored top-level message',
          data: {
            failed_operations: ['destroy sandbox'],
            sandbox_id: 'sandbox-1',
            destruction_outcome: 'UNCONFIRMED',
          },
          error: {
            code: 'SESSION_SANDBOX_DESTRUCTION_UNCONFIRMED',
            category: 'runtime.cleanup',
            retryable: true,
            owner: 'runtime',
            user_message: 'Sandbox destruction could not be confirmed; retry session deletion.',
          },
        },
        { status: 502 },
      ),
    );

    await expect(getCurrentUser()).rejects.toThrow(
      'SESSION_SANDBOX_DESTRUCTION_UNCONFIRMED: Sandbox destruction could not be confirmed; '
      + 'retry session deletion. (category=runtime.cleanup; '
      + 'data={"failed_operations":["destroy sandbox"],"sandbox_id":"sandbox-1",'
      + '"destruction_outcome":"UNCONFIRMED"})',
    );
  });

  it('normalizes a structured UNKNOWN_ERROR code to PLATFORM_SERVER_ERROR with a templated evidence message', async () => {
    stubFetchResolved(
      jsonResponse({ code: 'UNKNOWN_ERROR', message: 'BaseErrorCode.UNKNOWN_ERROR', data: null }, { status: 500 }),
    );

    await expect(getCurrentUser()).rejects.toThrow(
      'PLATFORM_SERVER_ERROR: The platform returned an unclassified error (HTTP 500, /api/v1/user/current). '
      + 'Check the backend logs to pin down the exact failure.',
    );
  });
});

describe('request() legacy err_message payloads', () => {
  it('splits a "CODE: message" legacy err_message into a typed code + message', async () => {
    stubFetchResolved(jsonResponse({ err_message: 'AUTH_FAILED: Invalid session token' }, { status: 401 }));
    await expect(getCurrentUser()).rejects.toThrow('AUTH_FAILED: Invalid session token');
  });
});

describe('request() malformed / non-JSON responses', () => {
  it('falls back to a content-type + truncated body preview when the response body is not valid JSON', async () => {
    const html = '<html><body>502 Bad Gateway</body></html>';
    stubFetchResolved(new Response(html, { status: 502, headers: { 'content-type': 'text/html' } }));

    await expect(getCurrentUser()).rejects.toThrow(
      `HTTP_502: HTTP 502 unexpected response (content-type: text/html; body: ${html})`,
    );
  });
});

describe('sandbox report response validation', () => {
  it('rejects a null security report before the UI can dereference it', async () => {
    stubFetchResolved(jsonResponse({ code: 'OK', message: 'ok', data: null }));

    await expect(adminReadSandboxSecurity('sandbox-1')).rejects.toThrow(
      'MALFORMED_RESPONSE: The server answered /admin/sandboxes/{id}/security with null instead of a record.',
    );
  });

  it('rejects an incomplete diagnostics report before rendering it', async () => {
    stubFetchResolved(jsonResponse({
      code: 'OK',
      message: 'ok',
      data: { text: 'partial', truncated: false },
    }));

    await expect(adminReadSandboxDiagnostics('sandbox-1', 'summary')).rejects.toThrow(
      'MALFORMED_RESPONSE: The server answered /admin/sandboxes/{id}/diagnostics/{scope} with an invalid record',
    );
  });
});

describe('request() transport failures', () => {
  it('wraps a network-level fetch rejection into a NETWORK_ERROR with the url and underlying detail', async () => {
    stubFetchRejected(new TypeError('Failed to fetch'));
    await expect(getCurrentUser()).rejects.toThrow(
      "NETWORK_ERROR: can't reach the backend (/api/v1/user/current): Failed to fetch",
    );
  });

  it('passes an AbortError straight through unwrapped', async () => {
    const abortError = new DOMException('The operation was aborted.', 'AbortError');
    stubFetchRejected(abortError);
    await expect(getCurrentUser()).rejects.toBe(abortError);
  });

  it('replays convergent file deletion after a lost response', async () => {
    const mockFetch = vi.fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(jsonResponse({
        code: 'OK',
        message: 'success',
        data: { paths: ['/workspace/report'], deleted_count: 0 },
      }));
    vi.stubGlobal('fetch', mockFetch);

    await expect(deleteSessionFiles('session-1', { paths: ['report'] })).resolves.toMatchObject({
      deleted_count: 0,
    });
    expect(mockFetch).toHaveBeenCalledTimes(2);
    for (const [url, init] of mockFetch.mock.calls as Array<[string, RequestInit]>) {
      expect(url).toBe('/api/v1/sessions/session-1/files/delete');
      expect(init.method).toBe('POST');
      expect(sentBody(init)).toBe(JSON.stringify({ paths: ['report'] }));
    }
  });
});

describe('query strings the document does not declare', () => {
  it('sends the paging and filter terms, and drops the ones that are absent', async () => {
    const mockFetch = stubFetchResolved(jsonResponse({
      code: 'OK',
      message: 'ok',
      data: { items: [], pagination: { page: 2, page_size: 25, total_items: 0, total_pages: 0 } },
    }));

    await adminListSessions({ page: 2, pageSize: 25, agent_id: 'agent-1', since: '' });

    const [url] = mockFetch.mock.calls[0] as [string];
    // These handlers read `request.query_params` themselves, so the schema
    // declares no query parameters and the client cannot type them. The terms
    // still have to arrive, which is the half a typecheck cannot cover: an
    // empty `since` is not a filter on the empty string, and a page that never
    // left the browser is the whole page of results.
    const query = new URLSearchParams(url.split('?')[1] ?? '');
    expect(url.split('?')[0]).toBe('/api/v1/admin/sessions/all');
    expect(query.get('page')).toBe('2');
    expect(query.get('page_size')).toBe('25');
    expect(query.get('agent_id')).toBe('agent-1');
    expect(query.has('since')).toBe(false);
    expect(query.has('until')).toBe(false);
  });
});

describe('a route that answers 204', () => {
  it('resolves rather than reporting the absent envelope as a malformed one', async () => {
    const mockFetch = stubFetchResolved(new Response(null, { status: 204 }));

    await expect(revokeMcpClientToken('token-1')).resolves.toBeUndefined();

    const [url, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/mcp-tokens/token-1');
    expect(init.method).toBe('DELETE');
  });

  it('supports listing, issuing and revoking personal API keys', async () => {
    const key = {
      key_id: 'apk_1',
      name: 'ci-runner',
      key_prefix: 'astrabox_ak_abcdef',
      scopes: ['astrabox:read', 'astrabox:write'],
      expires_at: null,
      created_at: '2026-12-27T00:00:00Z',
      last_used_at: null,
    };

    const listFetch = stubFetchResolved(jsonResponse({ code: 'OK', message: 'ok', data: { keys: [key] } }));
    await expect(listApiKeys()).resolves.toEqual([key]);
    expect((listFetch.mock.calls[0] as [string, RequestInit])[0]).toBe('/api/v1/api-keys');

    const issueFetch = stubFetchResolved(
      jsonResponse({ code: 'OK', message: 'ok', data: { ...key, secret: 'astrabox_ak_secret' } }, { status: 201 }),
    );
    await expect(
      issueApiKey({ name: 'ci-runner', scopes: ['astrabox:read', 'astrabox:write'], expires_in_days: 90 }),
    ).resolves.toEqual({ ...key, secret: 'astrabox_ak_secret' });
    const [issueUrl, issueInit] = issueFetch.mock.calls[0] as [string, RequestInit];
    expect(issueUrl).toBe('/api/v1/api-keys');
    expect(issueInit.method).toBe('POST');

    const revokeFetch = stubFetchResolved(new Response(null, { status: 204 }));
    await expect(revokeApiKey('apk_1')).resolves.toBeUndefined();
    const [revokeUrl, revokeInit] = revokeFetch.mock.calls[0] as [string, RequestInit];
    expect(revokeUrl).toBe('/api/v1/api-keys/apk_1');
    expect(revokeInit.method).toBe('DELETE');
  });
});

describe('a multipart upload', () => {
  it('passes the original files to fetch without buffering the multipart body', async () => {
    const mockFetch = stubFetchResolved(jsonResponse({
      code: 'OK',
      message: 'ok',
      data: { path: '/workspace', paths: ['note.bin'] },
    }));
    const raw = new Uint8Array([0x00, 0xff, 0xfe, 0x41]);
    const file = new File([raw], 'note.bin', { type: 'application/octet-stream' });

    await uploadSessionFiles('session-1', { path: '/workspace', files: [file] });

    const [url, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/sessions/session-1/files/upload');
    expect(new Headers(init.headers).has('content-type')).toBe(false);
    expect(init.body).toBeInstanceOf(FormData);
    const form = init.body as FormData;
    expect(form.get('files')).toBe(file);
    expect(form.get('path')).toBe('/workspace');
    const received = form.get('files') as File;
    expect(new Uint8Array(await received.arrayBuffer())).toEqual(raw);
  });
});

describe('isRequestAbortError', () => {
  it('recognizes any object whose name is exactly "AbortError"', () => {
    expect(isRequestAbortError(new DOMException('aborted', 'AbortError'))).toBe(true);
    expect(isRequestAbortError({ name: 'AbortError' })).toBe(true);
  });

  it('rejects everything else, including near-misses', () => {
    expect(isRequestAbortError(new Error('AbortError'))).toBe(false); // message, not name
    expect(isRequestAbortError(null)).toBe(false);
    expect(isRequestAbortError(undefined)).toBe(false);
    expect(isRequestAbortError('AbortError')).toBe(false);
    expect(isRequestAbortError({ name: 'abortError' })).toBe(false);
  });
});

describe('managed credential requests', () => {
  it('reads the admin Vault catalog from its named response field', async () => {
    stubFetchResolved(jsonResponse({
      code: 'OK',
      message: 'ok',
      data: {
        vaults: [{
          vault_id: 'vault-1',
          display_name: 'Production',
          archived_at: null,
          credentials: [{
            credential_id: 'credential-1',
            vault_id: 'vault-1',
            display_name: 'Issue tracker',
            auth: { type: 'static_bearer', mcp_server_url: 'https://mcp.example.test' },
          }],
        }],
        credential_delivery: {
          deployment_mode: 'local_development',
          model_credentials: 'egress_placeholder',
          mcp_credentials: 'egress_injection',
          environment_credentials: 'egress_placeholder',
        },
      },
    }));

    await expect(getAdminVaultCatalog()).resolves.toMatchObject({
      vaults: [{
        vault_id: 'vault-1',
        display_name: 'Production',
        archived_at: null,
        credentials: [{
          credential_id: 'credential-1',
          vault_id: 'vault-1',
          display_name: 'Issue tracker',
          auth: { type: 'static_bearer', mcp_server_url: 'https://mcp.example.test' },
        }],
      }],
    });
    expect(fetch).toHaveBeenCalledWith('/api/v1/admin/vaults', expect.any(Object));
  });

  it('starts an Agent conversation without exposing Vault selection', async () => {
    const mockFetch = stubFetchResolved(jsonResponse({
      code: 'OK',
      message: 'ok',
      data: { session_id: 'session-1', agent_id: 'agent/1' },
    }));

    await startAgentConversation('agent/1');

    const [url, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/agents/agent%2F1/conversations');
    expect(init.method).toBe('POST');
    expect(init.body).toBeUndefined();
    expect((init.headers as Headers).get('idempotency-key')).toMatch(/\S+/);
  });

  it('retries a transport-lost create with the same idempotency key', async () => {
    const mockFetch = vi.fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(jsonResponse({
        code: 'OK',
        message: 'ok',
        data: { session_id: 'session-1', agent_id: 'agent/1' },
      }));
    vi.stubGlobal('fetch', mockFetch);

    await expect(startAgentConversation('agent/1')).resolves.toMatchObject({
      session_id: 'session-1',
    });

    expect(mockFetch).toHaveBeenCalledTimes(2);
    const first = mockFetch.mock.calls[0][1] as RequestInit;
    const second = mockFetch.mock.calls[1][1] as RequestInit;
    const firstKey = (first.headers as Headers).get('idempotency-key');
    expect(firstKey).toMatch(/\S+/);
    expect((second.headers as Headers).get('idempotency-key')).toBe(firstKey);
  });

  it('does not retry an HTTP refusal from conversation create', async () => {
    const mockFetch = stubFetchResolved(jsonResponse({
      code: 'FORBIDDEN',
      message: 'not allowed',
      data: null,
    }, { status: 403 }));

    await expect(startAgentConversation('agent/1')).rejects.toThrow('FORBIDDEN: not allowed');
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });
});

describe('Agent authoring wire boundary', () => {
  it('creates the Agent first, then writes access without leaking it into POST', async () => {
    const mockFetch = stubFetchJson({
      code: 'OK',
      message: 'ok',
      data: { agent_id: 'agent/1', name: 'Operator', version: 1 },
    });

    await createAgent(
      {
        name: 'Operator',
        model: 'model-1',
        runtime_profile_name: 'default',
        visibility: 'allowlist',
        admins: ['manager'],
        allowed_user_ids: ['member'],
      },
      AGENT_SCHEMA,
    );

    expect(mockFetch).toHaveBeenCalledTimes(2);
    const [createUrl, createInit] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(createUrl).toBe('/api/v1/agents');
    expect(JSON.parse(sentBody(createInit))).toEqual({
      name: 'Operator',
      model: 'model-1',
      runtime_profile_name: 'default',
    });
    const [accessUrl, accessInit] = mockFetch.mock.calls[1] as [string, RequestInit];
    expect(accessUrl).toBe('/api/v1/agents/agent%2F1/access');
    expect(JSON.parse(sentBody(accessInit))).toEqual({
      visibility: 'allowlist',
      admins: ['manager'],
      allowed_user_ids: ['member'],
    });
  });

  it('makes the secure private access default an explicit second create phase', async () => {
    const mockFetch = stubFetchJson({
      code: 'OK',
      message: 'ok',
      data: { agent_id: 'agent-1', name: 'Private', version: 1 },
    });

    await createAgent(
      { name: 'Private', model: 'model-1', runtime_profile_name: 'default' },
      AGENT_SCHEMA,
    );

    expect(mockFetch).toHaveBeenCalledTimes(2);
    const [accessUrl, accessInit] = mockFetch.mock.calls[1] as [string, RequestInit];
    expect(accessUrl).toBe('/api/v1/agents/agent-1/access');
    expect(JSON.parse(sentBody(accessInit))).toEqual({
      visibility: 'private',
      admins: [],
      allowed_user_ids: [],
    });
  });

  it('validates access before creating so a malformed second phase cannot orphan a harness', async () => {
    const mockFetch = stubFetchJson({ code: 'OK', message: 'ok', data: {} });

    await expect(
      createAgent(
        {
          name: 'Invalid access',
          model: 'model-1',
          runtime_profile_name: 'default',
          admins: [''],
        },
        AGENT_SCHEMA,
      ),
    ).rejects.toThrow('Invalid Agent admins: expected non-empty user IDs');
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('fails the create when the dedicated access write is refused', async () => {
    const mockFetch = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({
        code: 'OK',
        message: 'ok',
        data: { agent_id: 'agent-1', name: 'Private', version: 1 },
      }))
      .mockResolvedValueOnce(jsonResponse(
        { code: 'FORBIDDEN', message: 'access denied', data: null },
        { status: 403 },
      ));
    vi.stubGlobal('fetch', mockFetch);

    await expect(
      createAgent(
        { name: 'Private', model: 'model-1', runtime_profile_name: 'default' },
        AGENT_SCHEMA,
      ),
    ).rejects.toThrow('FORBIDDEN: access denied');
    expect(mockFetch).toHaveBeenCalledTimes(2);
  });

  it('projects a fetched Agent record to authoring fields before PUT', async () => {
    const mockFetch = stubFetchResolved(jsonResponse({
      code: 'OK',
      message: 'ok',
      data: { agent_id: 'agent-1', name: 'Operator', version: 4 },
    }));

    await updateAgent(
      'agent-1',
      {
        agent_id: 'agent-1',
        name: 'Operator',
        model: 'model-1',
        runtime_profile_name: 'default',
        version: 3,
        created_by: 'owner',
        state: 'ACTIVE',
        visibility: 'private',
        can_manage: true,
      },
      AGENT_SCHEMA,
    );

    const [url, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/agents/agent-1');
    expect(JSON.parse(sentBody(init))).toEqual({
      name: 'Operator',
      model: 'model-1',
      runtime_profile_name: 'default',
      version: 3,
    });
  });
});


it('retains only the validated user operation on a preparation refusal', async () => {
  const action = { status: 'pending', message: 'Please grant access', url: 'https://identity.example/consent' };
  stubFetchJson({ code: 'TURN_PREPARATION_USER_ACTION_REQUIRED', error: {
    code: 'TURN_PREPARATION_USER_ACTION_REQUIRED', retryable: false,
    user_message: action.message, evidence: { user_action: action, private: 'not an operation' },
  } });
  await expect(getCurrentUser()).rejects.toMatchObject({ userAction: action, retryable: false });
  stubFetchJson({ code: 'TURN_PREPARATION_USER_ACTION_REQUIRED', error: {
    evidence: { user_action: { ...action, url: 'javascript:alert(1)' } },
  } });
  await expect(getCurrentUser()).rejects.toMatchObject({ userAction: null });
});

describe('probeAuthSession links', () => {
  it('omits links when absent or invalid', async () => {
    stubFetchJson({ authenticated: true, user: { user_id: 'u-1', display_name: 'Alice' } });
    expect(await probeAuthSession()).toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Alice' },
    });

    stubFetchJson({
      authenticated: true,
      user: { user_id: 'u-1' },
      links: {
        account: 'https://evil.example/account',
        billing: '//evil.example/billing',
      },
    });
    expect(await probeAuthSession()).toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: null },
    });
  });

  it('retains only safe same-origin relative links', async () => {
    stubFetchJson({
      authenticated: true,
      user: { user_id: 'u-1', display_name: 'Alice' },
      links: {
        account: '/account/settings',
        billing: '/billing?tab=plan',
        support: '/support',
      },
    });
    expect(await probeAuthSession()).toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Alice' },
      links: {
        account: '/account/settings',
        billing: '/billing?tab=plan',
        support: '/support',
      },
    });

    stubFetchJson({
      authenticated: true,
      user: { user_id: 'u-1' },
      links: {
        account: '/account',
        billing: 'javascript:alert(1)',
        support: 'https://evil.example/support',
      },
    });
    expect(await probeAuthSession()).toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: null },
      links: { account: '/account' },
    });

    stubFetchJson({
      authenticated: true,
      user: { user_id: 'u-1' },
      links: {
        account: '/\\evil.example',
        billing: '/billing\n',
        support: '//evil.example/support',
      },
    });
    expect(await probeAuthSession()).toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: null },
    });
  });
});

describe('quota error interception and session billing link', () => {
  it('emits quota events on HTTP 402 and quota error codes without altering the thrown ApiError', async () => {
    const events: unknown[] = [];
    const unsubscribe = onQuotaExceeded((event) => events.push(event));
    try {
      stubFetchResolved(
        jsonResponse(
          {
            code: 'CREDITS_EXHAUSTED',
            message: 'Out of credits',
            data: null,
            error: {
              code: 'CREDITS_EXHAUSTED',
              user_message: 'Out of credits',
              evidence: { billing_url: '/billing/topup' },
            },
          },
          { status: 402 },
        ),
      );
      await expect(startAgentConversation('agent-1')).rejects.toMatchObject({
        name: 'ApiError',
        status: 402,
        code: 'CREDITS_EXHAUSTED',
      });

      stubFetchResolved(
        jsonResponse(
          {
            code: 'CONCURRENT_SANDBOX_LIMIT',
            message: 'Limit reached',
            data: null,
            error: {
              code: 'CONCURRENT_SANDBOX_LIMIT',
              user_message: 'Limit reached',
              evidence: { billing_url: '//evil.example/billing' },
            },
          },
          { status: 409 },
        ),
      );
      await expect(startAgentConversation('agent-1')).rejects.toMatchObject({
        name: 'ApiError',
        status: 409,
        code: 'CONCURRENT_SANDBOX_LIMIT',
      });

      stubFetchResolved(
        jsonResponse(
          {
            code: 'QUOTA_EXCEEDED',
            message: 'Quota exceeded',
            data: { billing_url: '/account/billing' },
          },
          { status: 429 },
        ),
      );
      await expect(getCurrentUser()).rejects.toMatchObject({
        name: 'ApiError',
        status: 429,
        code: 'QUOTA_EXCEEDED',
      });

      expect(events).toEqual([
        { status: 402, code: 'CREDITS_EXHAUSTED', billingUrl: '/billing/topup' },
        { status: 409, code: 'CONCURRENT_SANDBOX_LIMIT', billingUrl: null },
        { status: 429, code: 'QUOTA_EXCEEDED', billingUrl: '/account/billing' },
      ]);
    } finally {
      unsubscribe();
    }
  });

  it('does not emit quota events on regular HTTP errors', async () => {
    const events: unknown[] = [];
    const unsubscribe = onQuotaExceeded((event) => events.push(event));
    try {
      stubFetchResolved(
        jsonResponse({ code: 'RATE_LIMITED', message: 'Slow down', data: null }, { status: 429 }),
      );
      await expect(getCurrentUser()).rejects.toMatchObject({ status: 429, code: 'RATE_LIMITED' });
      stubFetchResolved(
        jsonResponse({ code: 'FORBIDDEN', message: 'Denied', data: null }, { status: 403 }),
      );
      await expect(getCurrentUser()).rejects.toMatchObject({ status: 403, code: 'FORBIDDEN' });
      expect(events).toEqual([]);
    } finally {
      unsubscribe();
    }
  });

  it('keeps only safe relative billing links from /api/v1/auth/session', async () => {
    stubFetchResolved(
      jsonResponse({
        authenticated: true,
        user: { user_id: 'u-1', display_name: 'Ada' },
        links: { billing: '/billing' },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
      links: { billing: '/billing' },
    });

    stubFetchResolved(
      jsonResponse({
        authenticated: true,
        user: { user_id: 'u-1', display_name: 'Ada' },
        links: { billing: '//evil.example/pay' },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
    });
  });

  it('sanitizes settings_extension urls, section ids, and icons from /api/v1/auth/session', async () => {
    stubFetchResolved(
      jsonResponse({
        authenticated: true,
        user: { user_id: 'u-1', display_name: 'Ada' },
        settings_extension: {
          script_url: '/beta/settings-extension.js',
          css_url: '/beta/settings-extension.css',
          sections: [
            { id: 'account', label: 'Account', label_zh: '账号与安全', icon: 'user', order: 20 },
            { id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 },
            { id: 'BAD_ID', label: 'Bad', icon: 'user' },
            { id: 'account', label: 'Duplicate', icon: 'shield' },
            { id: 'bad-icon', label: 'Nope', icon: 'invalid' },
            { id: 'bad-order', label: 'Float', icon: 'settings', order: 1.5 },
          ],
        },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: '/beta/settings-extension.js',
        css_url: '/beta/settings-extension.css',
        sections: [
          { id: 'account', label: 'Account', label_zh: '账号与安全', icon: 'user', order: 20 },
          { id: 'billing', label: 'Billing', icon: 'credit-card', order: 30 },
          { id: 'bad-order', label: 'Float', icon: 'settings' },
        ],
      },
    });

    stubFetchResolved(
      jsonResponse({
        authenticated: true,
        user: { user_id: 'u-1', display_name: 'Ada' },
        settings_extension: {
          script_url: 'https://evil.example/ext.js',
          sections: [{ id: 'account', label: 'Account', icon: 'user' }],
        },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
    });

    stubFetchResolved(
      jsonResponse({
        authenticated: true,
        user: { user_id: 'u-1', display_name: 'Ada' },
        settings_extension: {
          script_url: '/beta/ext.js',
          css_url: '//evil.example/ext.css',
          sections: [{ id: 'support', label: 'Support', icon: 'life-buoy' }],
        },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'signed-in',
      user: { user_id: 'u-1', display_name: 'Ada' },
      settings_extension: {
        script_url: '/beta/ext.js',
        sections: [{ id: 'support', label: 'Support', icon: 'life-buoy' }],
      },
    });
  });

  it('distinguishes guest from signed-in and parses cloud_extension across states', async () => {
    stubFetchResolved(
      jsonResponse({
        authenticated: false,
        guest: true,
        user: { user_id: 'anon-123', display_name: 'Guest' },
        cloud_extension: {
          script_url: '/cloud/cloud-extension.js?v=abc',
          css_url: '/cloud/cloud-extension.css?v=def',
          public_routes: ['/login', '/signup', 'https://evil.example/x', '/legal/'],
          authed_routes: ['/billing', '/account', '/../secret'],
          has_guest_banner: true,
          auto_guest: true,
        },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'guest',
      user: { user_id: 'anon-123', display_name: 'Guest' },
      cloud_extension: {
        script_url: '/cloud/cloud-extension.js?v=abc',
        css_url: '/cloud/cloud-extension.css?v=def',
        public_routes: ['/login', '/signup', '/legal'],
        authed_routes: ['/billing', '/account'],
        has_guest_banner: true,
        auto_guest: true,
      },
    });

    stubFetchResolved(
      jsonResponse({
        authenticated: false,
        guest: false,
        cloud_extension: {
          script_url: '/cloud/cloud-extension.js',
          public_routes: ['/login'],
          authed_routes: ['/billing'],
          auto_guest: true,
        },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({
      mode: 'signed-out',
      cloud_extension: {
        script_url: '/cloud/cloud-extension.js',
        public_routes: ['/login'],
        authed_routes: ['/billing'],
        auto_guest: true,
      },
    });

    // Rejects external script URLs in cloud_extension.
    stubFetchResolved(
      jsonResponse({
        authenticated: false,
        cloud_extension: {
          script_url: 'https://evil.example/cloud.js',
          public_routes: ['/login'],
          authed_routes: ['/billing'],
        },
      }),
    );
    await expect(probeAuthSession()).resolves.toEqual({ mode: 'signed-out' });
  });
});
