// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useLocation } from '@/router/navigation';
import { TestRouter } from '@/test/TestRouter';
import { TestQueryProvider } from '@/test/TestQueryProvider';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '@/i18n';
import { installGetAnimationsShim } from '@/test/animations';
import type {
  AgentConfig,
  AgentExtensionCatalog,
  Connector,
  ExtensionProviderView,
  IssuedMcpClientToken,
  IssuedUserApiKey,
  McpClientToken,
  ModelAccount,
  SessionRecord,
  UserApiKey,
  UserInfo,
  UserMcpServer,
} from '@/types';
import type { AssistantExtensionCatalog, AssistantRecord } from '@/assistant/types';

// Fake test placeholders only (never real credentials or emails).
const FAKE_ANTHROPIC_INPUT = 'fake-anthropic-input-value';
const FAKE_API_KEY_SECRET = 'fake-issued-api-key-once';
const FAKE_MCP_TOKEN_SECRET = 'fake-issued-mcp-token-once';
const FAKE_SESSION_CRED_SECRET = 'fake-session-cred-value';

class MockApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

const mocks = vi.hoisted(() => ({
  getCurrentUser: vi.fn<() => Promise<UserInfo>>(),
  listModelAccounts: vi.fn<() => Promise<ModelAccount[]>>(),
  getModelAccountTeamPool: vi.fn<() => Promise<{ enabled: boolean }>>(),
  addAnthropicApiKey: vi.fn(),
  addByokModelAccount: vi.fn(),
  startChatgptDeviceAuthorization: vi.fn(),
  pollChatgptDeviceAuthorization: vi.fn(),
  updateModelAccount: vi.fn(),
  deleteModelAccount: vi.fn(),
  listModelAccountModels: vi.fn(),
  listConnectors: vi.fn<() => Promise<Connector[]>>(),
  authorizeConnector: vi.fn(),
  disconnectConnector: vi.fn(),
  offerConnectorInAssistants: vi.fn(),
  listAgents: vi.fn<() => Promise<AgentConfig[]>>(),
  listSessions: vi.fn<() => Promise<SessionRecord[]>>(),
  getExtensionProvider: vi.fn<() => Promise<ExtensionProviderView | null>>(),
  getAgentExtensions: vi.fn<(id: string) => Promise<AgentExtensionCatalog>>(),
  listMcpClientTokens: vi.fn<() => Promise<McpClientToken[]>>(),
  issueMcpClientToken: vi.fn<(payload: { name: string; scope: 'read' | 'converse' }) => Promise<IssuedMcpClientToken>>(),
  revokeMcpClientToken: vi.fn(),
  listMyMcpServers: vi.fn<() => Promise<UserMcpServer[]>>(),
  createMyMcpServer: vi.fn(),
  updateMyMcpServer: vi.fn(),
  deleteMyMcpServer: vi.fn(),
  listMySkills: vi.fn<() => Promise<import('@/types').UserSkill[]>>(),
  createMySkill: vi.fn(),
  updateMySkill: vi.fn(),
  deleteMySkill: vi.fn(),
  listMyPlugins: vi.fn<() => Promise<import('@/types').UserPlugin[]>>(),
  createMyPlugin: vi.fn(),
  updateMyPlugin: vi.fn(),
  deleteMyPlugin: vi.fn(),
  listApiKeys: vi.fn<() => Promise<UserApiKey[]>>(),
  issueApiKey: vi.fn<(payload: { name: string; scopes: string[]; expires_in_days?: number | null }) => Promise<IssuedUserApiKey>>(),
  revokeApiKey: vi.fn(),
  listAssistants: vi.fn<() => Promise<AssistantRecord[]>>(),
  getAssistantExtensions: vi.fn<(id: string) => Promise<AssistantExtensionCatalog>>(),
  apiGet: vi.fn(),
  apiPut: vi.fn(),
  apiDelete: vi.fn(),
  probeAuthSession: vi.fn(async () => ({ mode: 'local' as const })),
}));

vi.mock('@/api', () => ({
  MODULE_BASE: '',
  ApiError: MockApiError,
  isAccessRefusal: (err: unknown) => err instanceof MockApiError && (err.status === 403 || err.status === 404),
  getCurrentUser: () => mocks.getCurrentUser(),
  listModelAccounts: () => mocks.listModelAccounts(),
  getModelAccountTeamPool: () => mocks.getModelAccountTeamPool(),
  addAnthropicApiKey: (...args: unknown[]) => mocks.addAnthropicApiKey(...args),
  addByokModelAccount: (...args: unknown[]) => mocks.addByokModelAccount(...args),
  startChatgptDeviceAuthorization: (...args: unknown[]) => mocks.startChatgptDeviceAuthorization(...args),
  pollChatgptDeviceAuthorization: (...args: unknown[]) => mocks.pollChatgptDeviceAuthorization(...args),
  updateModelAccount: (...args: unknown[]) => mocks.updateModelAccount(...args),
  deleteModelAccount: (...args: unknown[]) => mocks.deleteModelAccount(...args),
  listModelAccountModels: (...args: unknown[]) => mocks.listModelAccountModels(...args),
  listConnectors: () => mocks.listConnectors(),
  authorizeConnector: (...args: unknown[]) => mocks.authorizeConnector(...args),
  disconnectConnector: (...args: unknown[]) => mocks.disconnectConnector(...args),
  offerConnectorInAssistants: (...args: unknown[]) => mocks.offerConnectorInAssistants(...args),
  listAgents: () => mocks.listAgents(),
  listSessions: () => mocks.listSessions(),
  getExtensionProvider: () => mocks.getExtensionProvider(),
  getAgentExtensions: (id: string) => mocks.getAgentExtensions(id),
  listMcpClientTokens: () => mocks.listMcpClientTokens(),
  issueMcpClientToken: (payload: { name: string; scope: 'read' | 'converse' }) => mocks.issueMcpClientToken(payload),
  revokeMcpClientToken: (...args: unknown[]) => mocks.revokeMcpClientToken(...args),
  listMyMcpServers: () => mocks.listMyMcpServers(),
  createMyMcpServer: (...args: unknown[]) => mocks.createMyMcpServer(...args),
  updateMyMcpServer: (...args: unknown[]) => mocks.updateMyMcpServer(...args),
  deleteMyMcpServer: (...args: unknown[]) => mocks.deleteMyMcpServer(...args),
  listMySkills: () => mocks.listMySkills(),
  createMySkill: (...args: unknown[]) => mocks.createMySkill(...args),
  updateMySkill: (...args: unknown[]) => mocks.updateMySkill(...args),
  deleteMySkill: (...args: unknown[]) => mocks.deleteMySkill(...args),
  listMyPlugins: () => mocks.listMyPlugins(),
  createMyPlugin: (...args: unknown[]) => mocks.createMyPlugin(...args),
  updateMyPlugin: (...args: unknown[]) => mocks.updateMyPlugin(...args),
  deleteMyPlugin: (...args: unknown[]) => mocks.deleteMyPlugin(...args),
  listApiKeys: () => mocks.listApiKeys(),
  issueApiKey: (payload: { name: string; scopes: string[]; expires_in_days?: number | null }) => mocks.issueApiKey(payload),
  revokeApiKey: (...args: unknown[]) => mocks.revokeApiKey(...args),
  listPersonalSchedules: () => Promise.resolve([]),
  apiClient: {
    GET: (...args: unknown[]) => mocks.apiGet(...args),
    PUT: (...args: unknown[]) => mocks.apiPut(...args),
    DELETE: (...args: unknown[]) => mocks.apiDelete(...args),
  },
  probeAuthSession: () => mocks.probeAuthSession(),
  sendApi: async (fn: (wire: unknown) => Promise<unknown>) => fn({}),
}));

vi.mock('@/assistant/api', () => ({
  listAssistants: () => mocks.listAssistants(),
  getAssistantExtensions: (id: string) => mocks.getAssistantExtensions(id),
}));

vi.mock('@/components/shell', async () => {
  const actual = await vi.importActual<typeof import('@/components/shell')>('@/components/shell');
  return {
    ...actual,
    AppTopbar: () => <div data-testid="mock-topbar" />,
  };
});

const { ConnectionsPage } = await import('./ConnectionsPage');
const { SettingsProvider } = await import('@/settings');
const { providerUsageLink } = await import('./ModelsTab');

function renderHub(initialEntry = '/connections') {
  return render(
    <TestQueryProvider>
      <TestRouter
        initialEntries={[initialEntry]}
        routes={[
          { path: '/connections', element: <ConnectionsPage /> },
          { path: '/agents', element: <div>Agents Page</div> },
          { path: '/agents/$id', element: <div>Agent Detail</div> },
          { path: '/assistants/$id', element: <div>Assistant Detail</div> },
          { path: '/manage/runtime-profiles', element: <div>Runtime Profiles</div> },
        ]}
      />
    </TestQueryProvider>,
  );
}

const sampleAccounts: ModelAccount[] = [
  {
    account_id: 'acc_anth_1',
    vendor: 'anthropic_api_key',
    label: 'Work Anthropic',
    email: null,
    status: 'active',
    is_default: true,
    scopes: [],
    access_expires_at: null,
    last_error_code: null,
    last_error_at: null,
    shared: false,
    usage_limited_until: null,
    pool_last_used_at: null,
    created_at: '2026-10-01T12:00:00Z',
    updated_at: '2026-10-01T12:00:00Z',
  },
];

let restoreGetAnimations: (() => void) | undefined;

beforeAll(async () => {
  restoreGetAnimations = installGetAnimationsShim();
  await i18n.changeLanguage('en');
});

afterAll(() => {
  restoreGetAnimations?.();
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.getCurrentUser.mockResolvedValue({
    user_id: 'user_1',
    display_name: 'Demo User',
    is_admin: false,
  } as UserInfo);
  mocks.listModelAccounts.mockResolvedValue(sampleAccounts);
  mocks.getModelAccountTeamPool.mockResolvedValue({ enabled: false });
  mocks.addAnthropicApiKey.mockResolvedValue(sampleAccounts[0]);
  mocks.addByokModelAccount.mockResolvedValue({
    ...sampleAccounts[0],
    account_id: 'acc_deepseek_1',
    vendor: 'byok_api_key',
    label: 'My DeepSeek',
    provider_type: 'deepseek',
    base_url: 'https://api.deepseek.com/v1',
    models: ['deepseek-chat', 'deepseek-reasoner'],
  });
  mocks.updateModelAccount.mockImplementation(async (id: string, body: Record<string, unknown>) => ({
    ...sampleAccounts[0],
    account_id: id,
    label: typeof body.label === 'string' ? body.label : sampleAccounts[0].label,
  }));
  mocks.deleteModelAccount.mockResolvedValue({ account_id: 'acc_anth_1', revocation_confirmed: null });
  mocks.listModelAccountModels.mockResolvedValue([
    { id: 'claude-sonnet-4-5', display_name: 'Claude Sonnet' },
    { id: 'claude-opus-4-1', display_name: 'Claude Opus' },
  ]);
  mocks.listConnectors.mockResolvedValue([
    { connector_id: 'slack', name: 'Slack', status: 'connected', available: true } as Connector,
  ]);
  mocks.offerConnectorInAssistants.mockResolvedValue({ connector_id: 'slack', assistant_ids: ['asst_1'] });
  mocks.disconnectConnector.mockResolvedValue(undefined);
  mocks.listAgents.mockResolvedValue([
    {
      agent_id: 'agent_1',
      name: 'researcher',
      display_meta: { display_name: 'Researcher' },
      can_manage: true,
      mcp_servers: {
        linear: { type: 'http', url: 'https://mcp.example.invalid/linear?secret=should-strip' },
      },
      skills: ['https://github.com/example/review-skill.git'],
    } as AgentConfig,
  ]);
  mocks.listSessions.mockResolvedValue([
    {
      session_id: 'sess_12345678',
      title: 'Weekly Review',
      agent_name: 'Researcher',
      state: 'READY',
    } as SessionRecord,
  ]);
  // Intentionally simulate an internal backend brand name to verify UI redaction.
  mocks.getExtensionProvider.mockResolvedValue({
    name: 'litellm',
    display_name: 'LiteLLM',
    management_console: true,
  });
  mocks.getAgentExtensions.mockResolvedValue({
    agent_id: 'agent_1',
    mcp_servers: [{ id: 'srv_1', name: 'docs-search', transport: 'streamable_http' }],
    skills: [
      { id: 'sk_1', name: 'SQL Helper', description: 'Safe read-only queries' },
      { id: 'sk_2', name: 'Diagram Writer', description: 'Generates mermaid diagrams' },
    ],
    selected_mcp_server_ids: ['srv_1'],
    selected_skill_ids: ['sk_1'],
  });
  mocks.listAssistants.mockResolvedValue([
    {
      assistant_id: 'asst_1',
      owner_id: 'user_1',
      display_name: 'My Assistant',
      icon: null,
      description: null,
      engine_kind: 'claude_code',
      runtime_profile_name: 'default',
      permission_mode_default: 'default',
      skills: [],
    },
  ]);
  mocks.getAssistantExtensions.mockResolvedValue({
    assistant_id: 'asst_1',
    mcp_servers: [],
    skills: [{ id: 'sk_1', name: 'SQL Helper', description: 'Safe read-only queries' }],
    selected_mcp_server_ids: [],
    selected_skill_ids: ['sk_1'],
  });
  mocks.apiGet.mockResolvedValue({
    credentials: [
      {
        credential_id: 'cred_1',
        session_id: 'sess_12345678',
        server_name: 'linear',
        target_url: 'https://mcp.example.invalid/linear?token=redacted',
        auth_type: 'static_bearer',
        header_names: ['Authorization'],
        expires_at: null,
      },
    ],
  });
  mocks.apiPut.mockResolvedValue({
    credential_id: 'cred_2',
    session_id: 'sess_12345678',
    server_name: 'github',
    target_url: 'https://mcp.example.invalid/github',
    auth_type: 'static_bearer',
    header_names: ['Authorization'],
    expires_at: null,
  });
  mocks.apiDelete.mockResolvedValue(undefined);
  mocks.listMcpClientTokens.mockResolvedValue([
    {
      token_id: 'mtk_1',
      name: 'Desktop MCP',
      scope: 'converse',
      created_at: '2026-10-01T12:00:00Z',
      last_used_at: null,
    },
  ]);
  mocks.issueMcpClientToken.mockResolvedValue({
    token_id: 'mtk_2',
    name: 'Laptop MCP',
    scope: 'read',
    secret: FAKE_MCP_TOKEN_SECRET,
    created_at: '2026-10-02T12:00:00Z',
    last_used_at: null,
  });
  mocks.revokeMcpClientToken.mockResolvedValue(undefined);
  mocks.listMyMcpServers.mockResolvedValue([]);
  mocks.listMySkills.mockResolvedValue([]);
  mocks.createMySkill.mockResolvedValue({
    skill_id: 'uskill_1',
    name: 'skill-creator',
    source: 'https://github.com/anthropics/skills.git@main#skills/skill-creator',
    description: 'Scaffold skills',
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T00:00:00Z',
  });
  mocks.updateMySkill.mockResolvedValue({
    skill_id: 'uskill_1',
    name: 'skill-creator',
    source: 'https://github.com/anthropics/skills.git@main#skills/skill-creator',
    description: 'Updated',
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T01:00:00Z',
  });
  mocks.deleteMySkill.mockResolvedValue(undefined);
  mocks.listMyPlugins.mockResolvedValue([]);
  mocks.createMyPlugin.mockResolvedValue({
    plugin_id: 'uplug_1',
    name: 'frontend-design',
    kind: 'claude-plugin',
    url: 'https://github.com/anthropics/claude-plugins-official.git',
    protocol: 'https',
    branch: 'main',
    depth: 1,
    paths: ['plugins/frontend-design'],
    description: 'Frontend design plugin',
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T00:00:00Z',
  });
  mocks.updateMyPlugin.mockResolvedValue({
    plugin_id: 'uplug_1',
    name: 'frontend-design',
    kind: 'claude-plugin',
    url: 'https://github.com/anthropics/claude-plugins-official.git',
    protocol: 'https',
    branch: 'main',
    depth: 1,
    paths: ['plugins/frontend-design'],
    description: 'Updated',
    created_at: '2026-12-30T00:00:00Z',
    updated_at: '2026-12-30T01:00:00Z',
  });
  mocks.deleteMyPlugin.mockResolvedValue(undefined);
  mocks.createMyMcpServer.mockResolvedValue({
    server_id: 'umcp_1',
    org_id: 'org_1',
    owner_user_id: 'user_1',
    name: 'example-docs',
    url: 'https://mcp.example.com/mcp',
    transport: 'streamable_http',
    auth_type: 'bearer',
    header_name: null,
    has_secret: true,
    description: 'Docs search',
    enabled: true,
    created_at: '2026-10-01T12:00:00Z',
    updated_at: '2026-10-01T12:00:00Z',
  });
  mocks.updateMyMcpServer.mockImplementation(async (id: string, body: Record<string, unknown>) => ({
    server_id: id,
    org_id: 'org_1',
    owner_user_id: 'user_1',
    name: typeof body.name === 'string' ? body.name : 'example-docs',
    url: typeof body.url === 'string' ? body.url : 'https://mcp.example.com/mcp',
    transport: (body.transport === 'sse' ? 'sse' : 'streamable_http') as 'sse' | 'streamable_http',
    auth_type: (body.auth_type === 'none' || body.auth_type === 'header' ? body.auth_type : 'bearer') as 'none' | 'bearer' | 'header',
    header_name: typeof body.header_name === 'string' ? body.header_name : null,
    has_secret: body.auth_type !== 'none',
    description: typeof body.description === 'string' ? body.description : 'Docs search',
    enabled: typeof body.enabled === 'boolean' ? body.enabled : true,
    created_at: '2026-10-01T12:00:00Z',
    updated_at: '2026-10-02T12:00:00Z',
  }));
  mocks.deleteMyMcpServer.mockResolvedValue(undefined);
  mocks.listApiKeys.mockResolvedValue([
    {
      key_id: 'apk_1',
      name: 'CI Runner',
      key_prefix: 'ab_demo',
      scopes: ['astrabox:read'],
      expires_at: null,
      last_used_at: null,
      created_at: '2026-10-01T12:00:00Z',
    },
  ]);
  mocks.issueApiKey.mockResolvedValue({
    key_id: 'apk_2',
    name: 'Automation Key',
    key_prefix: 'ab_new',
    scopes: ['astrabox:read', 'astrabox:write'],
    secret: FAKE_API_KEY_SECRET,
    expires_at: null,
    last_used_at: null,
    created_at: '2026-10-02T12:00:00Z',
  });
  mocks.revokeApiKey.mockResolvedValue(undefined);
});

afterEach(cleanup);

function assertNoInternalBrands() {
  const text = document.body.textContent ?? '';
  expect(text).not.toMatch(/litellm|casdoor|autumn/i);
}

describe('ConnectionsPage self-serve asset hub', () => {
  it('renders Models tab, tests reachable models, connects DeepSeek and custom BYOK providers without dead-end guidance', async () => {
    renderHub('/connections');

    await waitFor(() => expect(screen.getByText('Work Anthropic')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /Test connection/i }));
    await waitFor(() => expect(screen.getByTestId('model-test-result').textContent).toContain('2 models reachable'));
    expect(mocks.listModelAccountModels).toHaveBeenCalledWith('acc_anth_1', 'anthropic_api_key');

    // DeepSeek preset opens a real interactive BYOK form (zero dead-end guidance)
    fireEvent.click(screen.getByTestId('provider-card-deepseek'));
    const dsDialog = await screen.findByRole('dialog');
    expect(within(dsDialog).queryByTestId('provider-gateway-guidance')).toBeNull();
    expect((within(dsDialog).getByLabelText(/Base URL/i) as HTMLInputElement).value).toBe('https://api.deepseek.com/v1');
    fireEvent.change(within(dsDialog).getByLabelText(/Name/i), { target: { value: 'My DeepSeek' } });
    fireEvent.change(within(dsDialog).getByLabelText(/API key/i), { target: { value: FAKE_ANTHROPIC_INPUT } });
    fireEvent.click(within(dsDialog).getByRole('button', { name: /Save & verify/i }));
    await waitFor(() => expect(mocks.addByokModelAccount).toHaveBeenCalledWith({
      provider_type: 'deepseek',
      api_key: FAKE_ANTHROPIC_INPUT,
      base_url: 'https://api.deepseek.com/v1',
      label: 'My DeepSeek',
    }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    assertNoInternalBrands();

    // Custom OpenAI-Compatible card also opens the interactive BYOK form with slug input
    fireEvent.click(screen.getByTestId('provider-card-custom'));
    const customDialog = await screen.findByRole('dialog');
    expect(within(customDialog).getByTestId('byok-provider-form')).toBeTruthy();
    expect(within(customDialog).getByLabelText(/Provider slug/i)).toBeTruthy();
    expect(within(customDialog).queryByTestId('provider-gateway-guidance')).toBeNull();
    assertNoInternalBrands();
    fireEvent.click(within(customDialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    // Remove account via AlertDialog
    fireEvent.click(screen.getByRole('button', { name: /Remove Work Anthropic/i }));
    const alert = await screen.findByRole('alertdialog');
    fireEvent.click(within(alert).getByRole('button', { name: /Remove account/i }));
    await waitFor(() => expect(mocks.deleteModelAccount).toHaveBeenCalledWith('acc_anth_1'));
  });

  it('degrades gracefully when personal model accounts are disabled (403/404)', async () => {
    mocks.listModelAccounts.mockRejectedValue(new MockApiError('forbidden', 403));
    renderHub('/connections?tab=models');
    await waitFor(() => expect(screen.getByTestId('models-unavailable-empty')).toBeTruthy());
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('opens MCP tab on ?connected= return, adopts in Assistants, strips URL query tokens, and manages session creds & MCP keys', async () => {
    renderHub('/connections?connected=slack');

    await waitFor(() => expect(screen.getByTestId('connections-tab-mcp')).toBeTruthy());
    await waitFor(() => expect(screen.getByTestId('connection-adopted')).toBeTruthy());
    expect(mocks.offerConnectorInAssistants).toHaveBeenCalledWith('slack');

    // Session credential URL query token is stripped, and internal brand name is redacted.
    await waitFor(() => expect(screen.getByTestId('session-mcp-credentials-list')).toBeTruthy());
    expect(document.body.textContent ?? '').not.toContain('token=redacted');
    expect(document.body.textContent ?? '').not.toContain('secret=should-strip');
    assertNoInternalBrands();

    // Bind a session credential via Dialog
    fireEvent.click(screen.getByTestId('bind-session-mcp-button'));
    const bindDialog = await screen.findByRole('dialog');
    fireEvent.change(within(bindDialog).getByLabelText(/MCP server name/i), { target: { value: 'github' } });
    fireEvent.change(within(bindDialog).getByLabelText(/Credential value/i), { target: { value: FAKE_SESSION_CRED_SECRET } });
    fireEvent.click(within(bindDialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.apiPut).toHaveBeenCalled());

    // External client access (MCP tokens) card sits directly beneath Custom MCP Servers.
    const customCard = screen.getByTestId('custom-mcp-servers-card');
    const tokensCard = screen.getByTestId('mcp-client-tokens-card');
    expect(customCard.compareDocumentPosition(tokensCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(tokensCard).getByText('External client access (MCP tokens)')).toBeTruthy();

    // Issue MCP client key and dismiss show-once panel
    fireEvent.click(screen.getByTestId('issue-mcp-token-button'));
    const tokenDialog = await screen.findByRole('dialog');
    fireEvent.change(within(tokenDialog).getByLabelText(/Name/i), { target: { value: 'Laptop MCP' } });
    fireEvent.click(within(tokenDialog).getByRole('button', { name: /Issue key/i }));
    await waitFor(() => expect(screen.getByTestId('issued-mcp-token-panel')).toBeTruthy());
    expect(document.body.textContent ?? '').toContain(FAKE_MCP_TOKEN_SECRET);
    expect(screen.getByRole('button', { name: /Copy JSON config/i })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /I have copied it/i }));
    expect(document.body.textContent ?? '').not.toContain(FAKE_MCP_TOKEN_SECRET);
  });

  it('aggregates Skills across Agents and Assistants with filter & neutral catalog label', async () => {
    renderHub('/connections?tab=skills');

    await waitFor(() => expect(screen.getByTestId('skills-list')).toBeTruthy());
    expect(screen.getByText('SQL Helper')).toBeTruthy();
    expect(screen.getByText('Diagram Writer')).toBeTruthy();
    expect(screen.getByText('review-skill')).toBeTruthy();
    assertNoInternalBrands();

    // Filter to unmounted catalog items only
    fireEvent.click(screen.getByRole('button', { name: /Catalog/i }));
    expect(screen.queryByText('SQL Helper')).toBeNull();
    expect(screen.getByText('Diagram Writer')).toBeTruthy();

    // Search narrows further
    fireEvent.change(screen.getByLabelText(/Search Skills/i), { target: { value: 'missing' } });
    expect(screen.getByText('No Skills match your current filter.')).toBeTruthy();
  });

  it('issues show-once API key, renders CLI & A2A quickstart, hides admin scope for regular users, and revokes via AlertDialog', async () => {
    renderHub('/connections?tab=api-keys');

    await waitFor(() => expect(screen.getByTestId('api-keys-list')).toBeTruthy());
    expect(screen.getByText('CI Runner')).toBeTruthy();
    expect(document.body.textContent ?? '').toContain('A2A-Version: 1.0');
    assertNoInternalBrands();

    fireEvent.click(screen.getByTestId('issue-api-key-button'));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByText('astrabox:admin')).toBeNull();
    fireEvent.change(within(dialog).getByLabelText(/Name/i), { target: { value: 'Automation Key' } });
    fireEvent.click(within(dialog).getByRole('button', { name: /Issue key/i }));

    await waitFor(() => expect(screen.getByTestId('issued-api-key-panel')).toBeTruthy());
    expect(document.body.textContent ?? '').toContain(FAKE_API_KEY_SECRET);
    fireEvent.click(screen.getByRole('button', { name: /I have copied it/i }));
    expect(document.body.textContent ?? '').not.toContain(FAKE_API_KEY_SECRET);

    fireEvent.click(screen.getByRole('button', { name: /Revoke CI Runner/i }));
    const alert = await screen.findByRole('alertdialog');
    fireEvent.click(within(alert).getByRole('button', { name: /^Revoke$/i }));
    await waitFor(() => expect(mocks.revokeApiKey).toHaveBeenCalledWith('apk_1'));
  });

  it('hides empty work app connections card with zero admin copy and supports custom MCP server CRUD', async () => {
    mocks.listConnectors.mockResolvedValue([]);
    let currentServers: UserMcpServer[] = [];
    mocks.listMyMcpServers.mockImplementation(async () => currentServers);
    mocks.createMyMcpServer.mockImplementation(async (body: Record<string, unknown>) => {
      const created: UserMcpServer = {
        server_id: 'umcp_1',
        org_id: 'org_1',
        owner_user_id: 'user_1',
        name: String(body.name),
        url: String(body.url),
        transport: (body.transport === 'sse' ? 'sse' : 'streamable_http'),
        auth_type: (body.auth_type === 'bearer' || body.auth_type === 'header' ? body.auth_type : 'none'),
        header_name: typeof body.header_name === 'string' ? body.header_name : null,
        has_secret: body.auth_type !== 'none',
        description: typeof body.description === 'string' ? body.description : null,
        enabled: true,
        created_at: '2026-10-01T12:00:00Z',
        updated_at: '2026-10-01T12:00:00Z',
      };
      currentServers = [created];
      return created;
    });
    mocks.updateMyMcpServer.mockImplementation(async (id: string, body: Record<string, unknown>) => {
      const existing = currentServers.find((s) => s.server_id === id)!;
      const next: UserMcpServer = {
        ...existing,
        name: typeof body.name === 'string' ? body.name : existing.name,
        url: typeof body.url === 'string' ? body.url : existing.url,
        enabled: typeof body.enabled === 'boolean' ? body.enabled : existing.enabled,
        description: body.description === null ? null : typeof body.description === 'string' ? body.description : existing.description,
      };
      currentServers = [next];
      return next;
    });
    mocks.deleteMyMcpServer.mockImplementation(async () => {
      currentServers = [];
    });

    renderHub('/connections?tab=mcp');
    await waitFor(() => expect(screen.getByTestId('custom-mcp-servers-card')).toBeTruthy());
    expect(screen.queryByTestId('work-app-connections-card')).toBeNull();
    expect(document.body.textContent ?? '').not.toMatch(/administrator|管理员发布/i);
    assertNoInternalBrands();

    // Add custom remote MCP server with Bearer Token
    fireEvent.click(screen.getByTestId('add-user-mcp-button'));
    const addDialog = await screen.findByRole('dialog');
    fireEvent.change(within(addDialog).getByLabelText(/^Name$/i), { target: { value: 'example-docs' } });
    fireEvent.change(within(addDialog).getByLabelText(/Remote URL/i), { target: { value: 'https://mcp.example.com/mcp' } });
    fireEvent.click(within(addDialog).getByLabelText(/Authentication/i));
    fireEvent.click(await screen.findByRole('option', { name: /Bearer Token/i }));
    fireEvent.change(within(addDialog).getByLabelText(/Secret \/ Token/i), { target: { value: 'fake-custom-mcp-secret' } });
    fireEvent.change(within(addDialog).getByLabelText(/Description/i), { target: { value: 'Docs search' } });
    fireEvent.click(within(addDialog).getByRole('button', { name: /Add Server/i }));

    await waitFor(() => expect(mocks.createMyMcpServer).toHaveBeenCalledWith({
      name: 'example-docs',
      url: 'https://mcp.example.com/mcp',
      transport: 'streamable_http',
      auth_type: 'bearer',
      header_name: undefined,
      secret: 'fake-custom-mcp-secret',
      description: 'Docs search',
      enabled: true,
    }));
    await waitFor(() => expect(screen.getByTestId('user-mcp-row-example-docs')).toBeTruthy());
    expect(document.body.textContent ?? '').not.toContain('fake-custom-mcp-secret');

    // Toggle enabled switch
    fireEvent.click(screen.getByTestId('toggle-user-mcp-example-docs'));
    await waitFor(() => expect(mocks.updateMyMcpServer).toHaveBeenCalledWith('umcp_1', { enabled: false }));

    // Edit / rotate secret
    fireEvent.click(screen.getByRole('button', { name: /Edit example-docs/i }));
    const editDialog = await screen.findByRole('dialog');
    fireEvent.change(within(editDialog).getByLabelText(/Secret \/ Token/i), { target: { value: 'fake-rotated-secret' } });
    fireEvent.click(within(editDialog).getByRole('button', { name: /Save Changes/i }));
    await waitFor(() => expect(mocks.updateMyMcpServer).toHaveBeenCalledWith('umcp_1', expect.objectContaining({
      name: 'example-docs',
      secret: 'fake-rotated-secret',
    })));
    expect(document.body.textContent ?? '').not.toContain('fake-rotated-secret');

    // Delete via AlertDialog
    fireEvent.click(screen.getByRole('button', { name: /Delete example-docs/i }));
    const alert = await screen.findByRole('alertdialog');
    fireEvent.click(within(alert).getByRole('button', { name: /^Delete$/i }));
    await waitFor(() => expect(mocks.deleteMyMcpServer).toHaveBeenCalledWith('umcp_1'));
    await waitFor(() => expect(screen.queryByTestId('user-mcp-row-example-docs')).toBeNull());
  });

  it('degrades gracefully when API keys are disabled (404) and switches across all 4 tabs', async () => {
    mocks.listApiKeys.mockRejectedValue(new MockApiError('not found', 404));
    renderHub('/connections');

    await waitFor(() => expect(screen.getByTestId('connections-tab-models')).toBeTruthy());
    fireEvent.click(screen.getByTestId('tab-mcp'));
    await waitFor(() => expect(screen.getByTestId('connections-tab-mcp')).toBeTruthy());
    fireEvent.click(screen.getByTestId('tab-skills'));
    await waitFor(() => expect(screen.getByTestId('connections-tab-skills')).toBeTruthy());
    fireEvent.click(screen.getByTestId('tab-api-keys'));
    await waitFor(() => expect(screen.getByTestId('api-keys-unavailable-empty')).toBeTruthy());
    assertNoInternalBrands();
  });

  it('renders explicit per-provider usage links in account rows without a generic footer link', async () => {
    const accounts: ModelAccount[] = [
      {
        ...sampleAccounts[0],
        account_id: 'acc_chatgpt',
        vendor: 'chatgpt_plan',
        label: 'Codex Plan',
      },
      {
        ...sampleAccounts[0],
        account_id: 'acc_deepseek',
        vendor: 'byok_api_key',
        provider_type: 'deepseek',
        label: 'DeepSeek Key',
      },
      {
        ...sampleAccounts[0],
        account_id: 'acc_anthropic',
        vendor: 'anthropic_api_key',
        label: 'Anthropic Key',
      },
      {
        ...sampleAccounts[0],
        account_id: 'acc_openai',
        vendor: 'byok_api_key',
        provider_type: 'openai',
        label: 'OpenAI Key',
      },
      {
        ...sampleAccounts[0],
        account_id: 'acc_gemini',
        vendor: 'byok_api_key',
        provider_type: 'gemini',
        label: 'Gemini Key',
      },
      {
        ...sampleAccounts[0],
        account_id: 'acc_openrouter',
        vendor: 'byok_api_key',
        provider_type: 'openrouter',
        label: 'OpenRouter Key',
      },
      {
        ...sampleAccounts[0],
        account_id: 'acc_custom',
        vendor: 'byok_api_key',
        provider_type: 'my_private_gateway',
        label: 'Custom Gateway',
      },
    ];
    mocks.listModelAccounts.mockResolvedValue(accounts);
    renderHub('/connections?tab=models');

    await waitFor(() => expect(screen.getByText('DeepSeek Key')).toBeTruthy());
    // Generic bottom "Manage usage" link is gone even when ChatGPT + DeepSeek coexist.
    expect(screen.queryByRole('link', { name: /Manage usage/i })).toBeNull();

    const expected: Array<[string, string, RegExp]> = [
      ['acc_chatgpt', 'https://chatgpt.com/codex/settings/usage', /ChatGPT usage/i],
      ['acc_deepseek', 'https://platform.deepseek.com/usage', /DeepSeek console/i],
      ['acc_anthropic', 'https://console.anthropic.com/settings/billing', /Anthropic console/i],
      ['acc_openai', 'https://platform.openai.com/usage', /OpenAI usage/i],
      ['acc_gemini', 'https://aistudio.google.com/apikey', /AI Studio/i],
      ['acc_openrouter', 'https://openrouter.ai/activity', /OpenRouter activity/i],
    ];
    for (const [id, url, label] of expected) {
      const row = document.querySelector(`[data-account-id="${id}"]`) as HTMLElement;
      expect(row).toBeTruthy();
      const link = within(row).getByTestId('model-account-usage-link') as HTMLAnchorElement;
      expect(link.getAttribute('href')).toBe(url);
      expect(link.textContent).toMatch(label);
    }

    const customRow = document.querySelector('[data-account-id="acc_custom"]') as HTMLElement;
    expect(within(customRow).queryByTestId('model-account-usage-link')).toBeNull();
    expect(providerUsageLink({ vendor: 'byok_api_key', provider_type: 'anthropic' })?.url)
      .toBe('https://console.anthropic.com/settings/billing');
    expect(providerUsageLink({ vendor: 'byok_api_key', provider_type: 'unknown_provider' })).toBeNull();

    // ChatGPT connect dialog uses in-browser device-code flow (no local CLI) and links to Codex usage.
    fireEvent.click(screen.getByTestId('provider-card-chatgpt'));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).not.toMatch(/astrabox model-account login/i);
    expect(within(dialog).getByTestId('chatgpt-device-start')).toBeTruthy();
    const dialogLink = within(dialog).getByRole('link', { name: /ChatGPT usage/i });
    expect(dialogLink.getAttribute('href')).toBe('https://chatgpt.com/codex/settings/usage');
    assertNoInternalBrands();
  });

  it('starts and polls ChatGPT device-code authorization inside ModelsTab', async () => {
    mocks.startChatgptDeviceAuthorization.mockResolvedValue({
      authorization_id: 'dev_123',
      user_code: 'ABCD-1234',
      verification_url: 'https://auth.openai.com/codex/device',
      interval_seconds: 3,
      expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
    });
    mocks.pollChatgptDeviceAuthorization.mockResolvedValue({
      status: 'completed',
      account: {
        account_id: 'acc_chatgpt_new',
        vendor: 'chatgpt_plan',
        label: 'Personal ChatGPT',
        email: 'user@example.com',
        status: 'active',
        is_default: true,
        shared: false,
        created_at: '2026-12-29T00:00:00Z',
        updated_at: '2026-12-29T00:00:00Z',
      },
    });
    mocks.listModelAccounts.mockResolvedValue([]);

    renderHub('/connections?tab=models');
    await screen.findByTestId('connections-tab-models');
    fireEvent.click(screen.getByTestId('provider-card-chatgpt'));
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(within(dialog).getByTestId('chatgpt-device-start'));

    const codeEl = await within(dialog).findByTestId('chatgpt-device-code');
    expect(codeEl.textContent).toBe('ABCD-1234');
    expect(mocks.startChatgptDeviceAuthorization).toHaveBeenCalledTimes(1);

    await waitFor(
      () => {
        expect(mocks.pollChatgptDeviceAuthorization).toHaveBeenCalledWith('dev_123');
      },
      { timeout: 5000 },
    );
    await within(dialog).findByTestId('chatgpt-device-connected');
    expect(mocks.listModelAccounts).toHaveBeenCalledTimes(2);
  }, 10000);

  it('closes the Settings dialog when navigating from SkillsTab links', async () => {
    function LocationProbe() {
      const location = useLocation();
      return <div data-testid="loc">{`${location.pathname}${location.search}`}</div>;
    }
    const view = render(
      <TestQueryProvider>
        <TestRouter
          initialEntries={['/agents?settings=connections&tab=skills']}
          routes={[
            { path: '/agents', element: <SettingsProvider><div>Agents Home</div><LocationProbe /></SettingsProvider> },
            { path: '/agents/$id', element: <SettingsProvider><div>Agent Detail</div><LocationProbe /></SettingsProvider> },
            { path: '/assistants/$id', element: <SettingsProvider><div>Assistant Detail</div><LocationProbe /></SettingsProvider> },
          ]}
        />
      </TestQueryProvider>,
    );

    const dialog1 = await screen.findByTestId('settings-dialog');
    await waitFor(() => expect(within(dialog1).getByTestId('skills-list')).toBeTruthy());
    fireEvent.click(within(dialog1).getAllByRole('link', { name: 'Researcher' })[0]);
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/agents/agent_1'));
    await waitFor(() => expect(screen.queryByTestId('settings-dialog')).toBeNull());
    view.unmount();

    // Empty state "Browse Agents" link also closes the Settings modal.
    mocks.listAgents.mockResolvedValue([]);
    mocks.listAssistants.mockResolvedValue([]);
    mocks.getExtensionProvider.mockResolvedValue(null);
    render(
      <TestQueryProvider>
        <TestRouter
          initialEntries={['/sessions/s-1?settings=connections&tab=skills']}
          routes={[
            { path: '/sessions/$id', element: <SettingsProvider><div>Session Page</div><LocationProbe /></SettingsProvider> },
            { path: '/agents', element: <SettingsProvider><div>Agents Page</div><LocationProbe /></SettingsProvider> },
            { path: '/manage/agents', element: <SettingsProvider><div>Manage Agents</div><LocationProbe /></SettingsProvider> },
          ]}
        />
      </TestQueryProvider>,
    );
    const dialog2 = await screen.findByTestId('settings-dialog');
    await waitFor(() => expect(within(dialog2).getByTestId('skills-empty')).toBeTruthy());
    fireEvent.click(within(dialog2).getByRole('link', { name: /Browse Agents/i }));
    await waitFor(() => expect(screen.getByTestId('loc').textContent).toBe('/manage/agents'));
    await waitFor(() => expect(screen.queryByTestId('settings-dialog')).toBeNull());
  });

  it('creates and deletes personal skills in SkillsTab', async () => {
    let saved: import('@/types').UserSkill[] = [];
    mocks.listMySkills.mockImplementation(async () => saved);
    mocks.createMySkill.mockImplementation(async (body: Record<string, unknown>) => {
      const created: import('@/types').UserSkill = {
        skill_id: 'uskill_bio',
        name: typeof body.name === 'string' && body.name ? body.name : 'bio-research',
        source: String(body.source),
        description: typeof body.description === 'string' ? body.description : null,
        created_at: '2026-12-30T00:00:00Z',
        updated_at: '2026-12-30T00:00:00Z',
      };
      saved = [created];
      return created;
    });
    mocks.deleteMySkill.mockImplementation(async (id: string) => {
      saved = saved.filter((s) => s.skill_id !== id);
    });

    render(
      <TestQueryProvider>
        <TestRouter
          initialEntries={['/connections?tab=skills']}
          routes={[{ path: '/connections', element: <ConnectionsPage /> }]}
        />
      </TestQueryProvider>,
    );

    const card = await screen.findByTestId('personal-skills-card');
    await within(card).findByTestId('personal-skills-empty');
    fireEvent.click(within(card).getByTestId('add-personal-skill-button'));

    const dialog = await screen.findByTestId('personal-skill-dialog');
    fireEvent.change(within(dialog).getByLabelText(/Git repository URL/i), {
      target: { value: 'https://github.com/example/bio-research.git' },
    });
    fireEvent.change(within(dialog).getByLabelText(/Branch \/ Tag/i), {
      target: { value: 'main' },
    });
    fireEvent.change(within(dialog).getByLabelText(/Subdirectory path/i), {
      target: { value: 'skills/fasta' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: /Save Skill/i }));

    await waitFor(() => expect(mocks.createMySkill).toHaveBeenCalledWith({
      source: 'https://github.com/example/bio-research.git@main#skills/fasta',
      name: null,
      description: null,
    }));
    await waitFor(() => expect(within(card).getByTestId('personal-skills-list')).toBeTruthy());

    fireEvent.click(within(card).getByRole('button', { name: /Delete bio-research/i }));
    const confirmBtn = await screen.findByRole('button', { name: /^Delete$/i });
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(mocks.deleteMySkill).toHaveBeenCalledWith('uskill_bio'));
  });

  it('creates and deletes personal plugins in PluginsTab', async () => {
    let saved: import('@/types').UserPlugin[] = [];
    mocks.listMyPlugins.mockImplementation(async () => saved);
    mocks.createMyPlugin.mockImplementation(async (body: Record<string, unknown>) => {
      const created: import('@/types').UserPlugin = {
        plugin_id: 'uplug_fe',
        name: 'frontend-design',
        kind: String(body.kind),
        url: String(body.url),
        protocol: 'https',
        branch: typeof body.branch === 'string' ? body.branch : null,
        depth: 1,
        paths: Array.isArray(body.paths) ? body.paths.map(String) : [],
        description: null,
        created_at: '2026-12-30T00:00:00Z',
        updated_at: '2026-12-30T00:00:00Z',
      };
      saved = [created];
      return created;
    });
    mocks.deleteMyPlugin.mockImplementation(async (id: string) => {
      saved = saved.filter((p) => p.plugin_id !== id);
    });

    render(
      <TestQueryProvider>
        <TestRouter
          initialEntries={['/connections?tab=plugins']}
          routes={[{ path: '/connections', element: <ConnectionsPage /> }]}
        />
      </TestQueryProvider>,
    );

    const card = await screen.findByTestId('personal-plugins-card');
    await within(card).findByTestId('personal-plugins-empty');
    fireEvent.click(within(card).getByTestId('add-personal-plugin-button'));

    const dialog = await screen.findByTestId('personal-plugin-dialog');
    fireEvent.change(within(dialog).getByLabelText(/Git repository URL/i), {
      target: { value: 'https://github.com/anthropics/claude-plugins-official.git' },
    });
    fireEvent.change(within(dialog).getByLabelText(/Subdirectory paths/i), {
      target: { value: 'plugins/frontend-design' },
    });
    fireEvent.click(within(dialog).getByRole('button', { name: /Save Plugin/i }));

    await waitFor(() => expect(mocks.createMyPlugin).toHaveBeenCalledWith({
      kind: 'claude-plugin',
      url: 'https://github.com/anthropics/claude-plugins-official.git',
      protocol: 'https',
      branch: 'main',
      depth: 1,
      paths: ['plugins/frontend-design'],
      name: null,
      description: null,
    }));
    await waitFor(() => expect(within(card).getByTestId('personal-plugins-list')).toBeTruthy());

    fireEvent.click(within(card).getByRole('button', { name: /Delete frontend-design/i }));
    const confirmBtn = await screen.findByRole('button', { name: /^Delete$/i });
    fireEvent.click(confirmBtn);
    await waitFor(() => expect(mocks.deleteMyPlugin).toHaveBeenCalledWith('uplug_fe'));
  });
});
