import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import {
  KeyRound,
  LoaderCircle,
  Pencil,
  Plus,
  RefreshCw,
  Server,
  ShieldAlert,
  Trash2,
} from 'lucide-react';

import {
  MODULE_BASE,
  authorizeConnector,
  createMyMcpServer,
  deleteMyMcpServer,
  disconnectConnector,
  getAgentExtensions,
  getExtensionProvider,
  isAccessRefusal,
  issueMcpClientToken,
  listAgents,
  listConnectors,
  listMcpClientTokens,
  listMyMcpServers,
  listSessions,
  offerConnectorInAssistants,
  revokeMcpClientToken,
  updateMyMcpServer,
} from '@/api';
import { StatusPill } from '@/components/AstraConsole';
import { ErrorNote } from '@/components/shell/ErrorNote';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty';
import { Field, FieldDescription, FieldError, FieldLabel } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import type {
  AgentConfig,
  Connector,
  IssuedMcpClientToken,
  McpClientToken,
  SessionRecord,
  UserMcpAuthType,
  UserMcpServer,
  UserMcpTransport,
} from '@/types';
import { ConnectionsCopyButton } from './ConnectionsCopyButton';
import {
  type SessionMcpCredential,
  bindSessionMcpCredential,
  formatHubDateTime,
  isFeatureUnavailableError,
  isInternalBrandName,
  listSessionMcpCredentials,
  revokeSessionMcpCredential,
  safeUrlLabel,
} from './helpers';

const MAX_EXTENSION_AGENT_FETCH = 8;

type AttachedMcpRow = {
  id: string;
  serverName: string;
  source: 'agent' | 'catalog';
  transport: string | null;
  endpoint: string | null;
  agentId: string;
  agentName: string;
};

type AuthMode = 'static_bearer' | 'mcp_static_header';

function mcpClientConfigSnippet(secret: string): string {
  return JSON.stringify(
    {
      mcpServers: {
        astrabox: {
          type: 'http',
          url: `${window.location.origin}${MODULE_BASE}/api/v1/mcp`,
          headers: { Authorization: `Bearer ${secret}` },
        },
      },
    },
    null,
    2,
  );
}

function agentDisplayName(agent: AgentConfig): string {
  const meta = agent.display_meta;
  const display = meta && typeof meta.display_name === 'string' ? meta.display_name.trim() : '';
  return display || agent.name || agent.agent_id;
}

function sessionDisplayLabel(session: SessionRecord, fallbackPrefix: string): string {
  const title = session.title?.trim();
  if (title) return title;
  const agent = session.agent_name?.trim();
  const shortId = session.session_id.slice(0, 8);
  return agent ? `${agent} · ${shortId}` : `${fallbackPrefix} ${shortId}`;
}

export function McpTab() {
  const { t } = useTranslation();
  const [params] = useSearchParams();

  // Personal self-serve remote MCP servers (/api/v1/me/mcp-servers)
  const [myServers, setMyServers] = useState<UserMcpServer[] | null>(null);
  const [myServersLoading, setMyServersLoading] = useState(true);
  const [myServersUnavailable, setMyServersUnavailable] = useState(false);
  const [myServersError, setMyServersError] = useState('');
  const [myServerBusyId, setMyServerBusyId] = useState<string | null>(null);
  const [deleteServerTarget, setDeleteServerTarget] = useState<UserMcpServer | null>(null);

  // Add/Edit personal MCP server dialog
  const [serverDialogOpen, setServerDialogOpen] = useState(false);
  const [editingServer, setEditingServer] = useState<UserMcpServer | null>(null);
  const [serverName, setServerName] = useState('');
  const [serverUrl, setServerUrl] = useState('');
  const [serverTransport, setServerTransport] = useState<UserMcpTransport>('streamable_http');
  const [serverAuthType, setServerAuthType] = useState<UserMcpAuthType>('none');
  const [serverHeaderName, setServerHeaderName] = useState('X-API-Key');
  const [serverSecret, setServerSecret] = useState('');
  const [serverDescription, setServerDescription] = useState('');
  const [serverSaving, setServerSaving] = useState(false);
  const [serverFormError, setServerFormError] = useState('');

  // Work app OAuth connections (existing /connections contract)
  const [connectors, setConnectors] = useState<Connector[] | null>(null);
  const [connectorsError, setConnectorsError] = useState('');
  const [connectorBusy, setConnectorBusy] = useState<string | null>(null);
  const [disconnectTarget, setDisconnectTarget] = useState<Connector | null>(null);
  const [adoptedIn, setAdoptedIn] = useState<number | null>(null);
  const adoptedRef = useRef<string | null>(null);

  // Agent-attached MCP servers & session-level credentials
  const [attachedServers, setAttachedServers] = useState<AttachedMcpRow[]>([]);
  const [attachedLoading, setAttachedLoading] = useState(true);
  const [attachedUnavailable, setAttachedUnavailable] = useState(false);
  const [attachedError, setAttachedError] = useState('');
  const [catalogLabel, setCatalogLabel] = useState<string | null>(null);
  const [sessions, setSessions] = useState<SessionRecord[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState('');
  const [sessionCreds, setSessionCreds] = useState<SessionMcpCredential[] | null>(null);
  const [sessionCredsLoading, setSessionCredsLoading] = useState(false);
  const [sessionCredsUnavailable, setSessionCredsUnavailable] = useState(false);
  const [sessionCredsError, setSessionCredsError] = useState('');
  const [revokeCredTarget, setRevokeCredTarget] = useState<SessionMcpCredential | null>(null);

  // Bind session credential dialog
  const [bindOpen, setBindOpen] = useState(false);
  const [bindServer, setBindServer] = useState('');
  const [bindMode, setBindMode] = useState<AuthMode>('static_bearer');
  const [bindHeaderName, setBindHeaderName] = useState('X-API-Key');
  const [bindSecret, setBindSecret] = useState('');
  const [bindError, setBindError] = useState('');
  const [binding, setBinding] = useState(false);

  // Personal MCP client tokens (/api/v1/mcp-tokens)
  const [tokens, setTokens] = useState<McpClientToken[] | null>(null);
  const [tokensUnavailable, setTokensUnavailable] = useState(false);
  const [tokensLoading, setTokensLoading] = useState(true);
  const [tokensError, setTokensError] = useState('');
  const [revokeTokenTarget, setRevokeTokenTarget] = useState<McpClientToken | null>(null);
  const [tokenBusyId, setTokenBusyId] = useState<string | null>(null);
  const [issueOpen, setIssueOpen] = useState(false);
  const [tokenName, setTokenName] = useState('');
  const [tokenScope, setTokenScope] = useState<'read' | 'converse'>('converse');
  const [tokenIssuing, setTokenIssuing] = useState(false);
  const [tokenIssueError, setTokenIssueError] = useState('');
  const [issuedToken, setIssuedToken] = useState<IssuedMcpClientToken | null>(null);

  const loadMyServers = useCallback(async () => {
    setMyServersLoading(true);
    setMyServersError('');
    setMyServersUnavailable(false);
    try {
      setMyServers(await listMyMcpServers());
    } catch (failure) {
      if (isFeatureUnavailableError(failure)) {
        setMyServersUnavailable(true);
        setMyServers([]);
      } else {
        setMyServersError((failure as Error).message);
      }
    } finally {
      setMyServersLoading(false);
    }
  }, []);

  const loadConnectors = useCallback(async () => {
    setConnectorsError('');
    try {
      setConnectors(await listConnectors());
    } catch (failure) {
      if (isFeatureUnavailableError(failure)) {
        setConnectors([]);
      } else {
        setConnectorsError((failure as Error).message);
      }
    }
  }, []);

  const loadAttachedAndSessions = useCallback(async () => {
    setAttachedLoading(true);
    setAttachedError('');
    setAttachedUnavailable(false);
    try {
      const [agentsResult, sessionsResult, providerResult] = await Promise.allSettled([
        listAgents(),
        listSessions(),
        getExtensionProvider(),
      ]);

      const rows: AttachedMcpRow[] = [];
      let allDenied = true;
      const provider = providerResult.status === 'fulfilled' ? providerResult.value : null;
      const safeCatalog = provider
        ? (isInternalBrandName(provider.display_name) ? t('misc:connections.catalog_neutral') : provider.display_name)
        : null;
      setCatalogLabel(safeCatalog);

      if (agentsResult.status === 'fulfilled') {
        allDenied = false;
        const agents = agentsResult.value;
        for (const agent of agents) {
          const name = agentDisplayName(agent);
          const servers = agent.mcp_servers;
          if (servers && typeof servers === 'object') {
            for (const [serverName, rawCfg] of Object.entries(servers)) {
              const cfg = rawCfg && typeof rawCfg === 'object' ? (rawCfg as Record<string, unknown>) : {};
              const transport = typeof cfg.type === 'string'
                ? cfg.type
                : typeof cfg.transport === 'string'
                  ? cfg.transport
                  : null;
              const endpoint = safeUrlLabel(typeof cfg.url === 'string' ? cfg.url : null);
              rows.push({
                id: `agent:${agent.agent_id}:${serverName}`,
                serverName,
                source: 'agent',
                transport,
                endpoint,
                agentId: agent.agent_id,
                agentName: name,
              });
            }
          }
        }

        if (provider) {
          const manageable = agents.filter((item) => item.can_manage).slice(0, MAX_EXTENSION_AGENT_FETCH);
          const catalogs = await Promise.allSettled(
            manageable.map(async (agent) => ({
              agent,
              catalog: await getAgentExtensions(agent.agent_id),
            })),
          );
          for (const entry of catalogs) {
            if (entry.status === 'rejected') {
              if (!isAccessRefusal(entry.reason)) continue;
              continue;
            }
            const { agent, catalog } = entry.value;
            const selectedIds = new Set(catalog.selected_mcp_server_ids);
            for (const item of catalog.mcp_servers) {
              if (!selectedIds.has(item.id)) continue;
              rows.push({
                id: `catalog:${agent.agent_id}:${item.id}`,
                serverName: item.name,
                source: 'catalog',
                transport: item.transport ?? null,
                endpoint: null,
                agentId: agent.agent_id,
                agentName: agentDisplayName(agent),
              });
            }
          }
        }
      } else if (!isFeatureUnavailableError(agentsResult.reason)) {
        allDenied = false;
        setAttachedError((agentsResult.reason as Error).message);
      }

      if (sessionsResult.status === 'fulfilled') {
        allDenied = false;
        const activeFirst = [...sessionsResult.value].sort((a, b) => {
          const aEnded = a.state === 'TERMINATED' || a.state === 'DELETED';
          const bEnded = b.state === 'TERMINATED' || b.state === 'DELETED';
          return Number(aEnded) - Number(bEnded);
        });
        setSessions(activeFirst);
        setSelectedSessionId((current) => {
          if (current && activeFirst.some((item) => item.session_id === current)) return current;
          const usable = activeFirst.find((item) => item.state !== 'TERMINATED' && item.state !== 'DELETED');
          return usable?.session_id ?? activeFirst[0]?.session_id ?? '';
        });
      } else if (!isFeatureUnavailableError(sessionsResult.reason)) {
        allDenied = false;
      }

      if (allDenied && agentsResult.status === 'rejected' && sessionsResult.status === 'rejected') {
        setAttachedUnavailable(true);
      }
      setAttachedServers(rows);
    } finally {
      setAttachedLoading(false);
    }
  }, [t]);

  const loadSessionCreds = useCallback(async (sessionId: string) => {
    if (!sessionId) {
      setSessionCreds([]);
      return;
    }
    setSessionCredsLoading(true);
    setSessionCredsError('');
    setSessionCredsUnavailable(false);
    try {
      setSessionCreds(await listSessionMcpCredentials(sessionId));
    } catch (failure) {
      if (isFeatureUnavailableError(failure)) {
        setSessionCredsUnavailable(true);
        setSessionCreds([]);
      } else {
        setSessionCredsError((failure as Error).message);
      }
    } finally {
      setSessionCredsLoading(false);
    }
  }, []);

  const loadTokens = useCallback(async () => {
    setTokensLoading(true);
    setTokensError('');
    setTokensUnavailable(false);
    try {
      setTokens(await listMcpClientTokens());
    } catch (failure) {
      if (isFeatureUnavailableError(failure)) {
        setTokensUnavailable(true);
        setTokens([]);
      } else {
        setTokensError((failure as Error).message);
      }
    } finally {
      setTokensLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMyServers();
    void loadConnectors();
    void loadAttachedAndSessions();
    void loadTokens();
  }, [loadAttachedAndSessions, loadConnectors, loadMyServers, loadTokens]);

  useEffect(() => {
    void loadSessionCreds(selectedSessionId);
  }, [loadSessionCreds, selectedSessionId]);

  const justConnected = connectors?.find((connector) => connector.connector_id === params.get('connected'));
  const availableConnectors = (connectors ?? []).filter((connector) => connector.available);
  const showConnectorsCard = Boolean(connectorsError || justConnected || availableConnectors.length > 0);

  const openAddServerDialog = () => {
    setEditingServer(null);
    setServerName('');
    setServerUrl('');
    setServerTransport('streamable_http');
    setServerAuthType('none');
    setServerHeaderName('X-API-Key');
    setServerSecret('');
    setServerDescription('');
    setServerFormError('');
    setServerDialogOpen(true);
  };

  const openEditServerDialog = (server: UserMcpServer) => {
    setEditingServer(server);
    setServerName(server.name);
    setServerUrl(server.url);
    setServerTransport(server.transport);
    setServerAuthType(server.auth_type);
    setServerHeaderName(server.header_name || 'X-API-Key');
    setServerSecret('');
    setServerDescription(server.description || '');
    setServerFormError('');
    setServerDialogOpen(true);
  };

  const secretRequiredForForm =
    serverAuthType !== 'none'
    && (!editingServer || editingServer.auth_type !== serverAuthType || !editingServer.has_secret);

  const canSubmitServerForm =
    !serverSaving
    && Boolean(serverName.trim())
    && Boolean(serverUrl.trim())
    && (serverAuthType !== 'header' || Boolean(serverHeaderName.trim()))
    && (!secretRequiredForForm || Boolean(serverSecret.trim()));

  const submitServerForm = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!canSubmitServerForm) return;
    setServerSaving(true);
    setServerFormError('');
    try {
      const trimmedName = serverName.trim();
      const trimmedUrl = serverUrl.trim();
      const trimmedDesc = serverDescription.trim();
      const trimmedSecret = serverSecret.trim();
      const trimmedHeader = serverHeaderName.trim();

      if (editingServer) {
        const body: Parameters<typeof updateMyMcpServer>[1] = {
          name: trimmedName,
          url: trimmedUrl,
          transport: serverTransport,
          auth_type: serverAuthType,
          header_name: serverAuthType === 'header' ? trimmedHeader : null,
          description: trimmedDesc || null,
        };
        if (serverAuthType !== 'none' && trimmedSecret) {
          body.secret = trimmedSecret;
        }
        await updateMyMcpServer(editingServer.server_id, body);
      } else {
        await createMyMcpServer({
          name: trimmedName,
          url: trimmedUrl,
          transport: serverTransport,
          auth_type: serverAuthType,
          header_name: serverAuthType === 'header' ? trimmedHeader : undefined,
          secret: serverAuthType !== 'none' ? trimmedSecret : undefined,
          description: trimmedDesc || undefined,
          enabled: true,
        });
      }
      setServerSecret('');
      setServerDialogOpen(false);
      setEditingServer(null);
      await loadMyServers();
    } catch (failure) {
      setServerFormError((failure as Error).message);
    } finally {
      setServerSaving(false);
    }
  };

  const toggleServerEnabled = async (server: UserMcpServer, nextEnabled: boolean) => {
    setMyServerBusyId(server.server_id);
    setMyServersError('');
    try {
      const updated = await updateMyMcpServer(server.server_id, { enabled: nextEnabled });
      setMyServers((prev) =>
        (prev ?? []).map((item) => (item.server_id === server.server_id ? updated : item)),
      );
    } catch (failure) {
      setMyServersError((failure as Error).message);
    } finally {
      setMyServerBusyId(null);
    }
  };

  const confirmDeleteServer = async () => {
    if (!deleteServerTarget) return;
    const target = deleteServerTarget;
    setDeleteServerTarget(null);
    setMyServerBusyId(target.server_id);
    setMyServersError('');
    try {
      await deleteMyMcpServer(target.server_id);
      await loadMyServers();
    } catch (failure) {
      setMyServersError((failure as Error).message);
    } finally {
      setMyServerBusyId(null);
    }
  };

  useEffect(() => {
    if (justConnected?.status !== 'connected' || adoptedRef.current === justConnected.connector_id) return;
    adoptedRef.current = justConnected.connector_id;
    offerConnectorInAssistants(justConnected.connector_id).then(
      (answer) => setAdoptedIn(answer.assistant_ids.length),
      (failure) => setConnectorsError((failure as Error).message),
    );
  }, [justConnected]);

  const runAuthorize = async (connector: Connector) => {
    setConnectorBusy(connector.connector_id);
    setConnectorsError('');
    try {
      const { authorize_url } = await authorizeConnector(connector.connector_id);
      window.location.assign(authorize_url);
    } catch (failure) {
      setConnectorsError((failure as Error).message);
    } finally {
      setConnectorBusy(null);
    }
  };

  const confirmDisconnect = async () => {
    if (!disconnectTarget) return;
    const target = disconnectTarget;
    setDisconnectTarget(null);
    setConnectorBusy(target.connector_id);
    setConnectorsError('');
    try {
      await disconnectConnector(target.connector_id);
      await loadConnectors();
    } catch (failure) {
      setConnectorsError((failure as Error).message);
    } finally {
      setConnectorBusy(null);
    }
  };

  const selectedSession = useMemo(
    () => sessions.find((item) => item.session_id === selectedSessionId) ?? null,
    [selectedSessionId, sessions],
  );

  const openBindDialog = () => {
    setBindServer('');
    setBindMode('static_bearer');
    setBindHeaderName('X-API-Key');
    setBindSecret('');
    setBindError('');
    setBindOpen(true);
  };

  const submitBindCredential = async (event: React.FormEvent) => {
    event.preventDefault();
    const serverName = bindServer.trim();
    const secret = bindSecret.trim();
    if (!selectedSessionId || !serverName || !secret) return;
    setBinding(true);
    setBindError('');
    try {
      await bindSessionMcpCredential(selectedSessionId, serverName, {
        auth:
          bindMode === 'static_bearer'
            ? { type: 'static_bearer', token: secret }
            : { type: 'mcp_static_header', header_name: bindHeaderName.trim() || 'X-API-Key', value: secret },
      });
      setBindSecret('');
      setBindOpen(false);
      await loadSessionCreds(selectedSessionId);
    } catch (failure) {
      setBindError((failure as Error).message);
    } finally {
      setBinding(false);
    }
  };

  const confirmRevokeCred = async () => {
    if (!revokeCredTarget || !selectedSessionId) return;
    const target = revokeCredTarget;
    setRevokeCredTarget(null);
    setSessionCredsError('');
    try {
      await revokeSessionMcpCredential(selectedSessionId, target.server_name);
      await loadSessionCreds(selectedSessionId);
    } catch (failure) {
      setSessionCredsError((failure as Error).message);
    }
  };

  const openIssueTokenDialog = () => {
    setTokenName('');
    setTokenScope('converse');
    setTokenIssueError('');
    setIssueOpen(true);
  };

  const submitIssueToken = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!tokenName.trim()) return;
    setTokenIssuing(true);
    setTokenIssueError('');
    try {
      const created = await issueMcpClientToken({ name: tokenName.trim(), scope: tokenScope });
      setIssuedToken(created);
      setIssueOpen(false);
      setTokenName('');
      await loadTokens();
    } catch (failure) {
      setTokenIssueError((failure as Error).message);
    } finally {
      setTokenIssuing(false);
    }
  };

  const confirmRevokeToken = async () => {
    if (!revokeTokenTarget) return;
    const target = revokeTokenTarget;
    setRevokeTokenTarget(null);
    setTokenBusyId(target.token_id);
    setTokensError('');
    try {
      await revokeMcpClientToken(target.token_id);
      await loadTokens();
    } catch (failure) {
      setTokensError((failure as Error).message);
    } finally {
      setTokenBusyId(null);
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="connections-tab-mcp">
      {/* Personal self-serve custom remote MCP servers */}
      <Card data-testid="custom-mcp-servers-card">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.mcp.personal_title')}</CardTitle>
            <CardDescription className="break-words">{t('misc:connections.mcp.personal_intro')}</CardDescription>
          </div>
          <CardAction className="flex shrink-0 flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-10 sm:size-8"
              aria-label={t('common:refresh')}
              disabled={myServersLoading}
              onClick={() => void loadMyServers()}
            >
              <RefreshCw className={myServersLoading ? 'size-4 animate-spin' : 'size-4'} aria-hidden />
            </Button>
            {!myServersUnavailable && (
              <Button
                type="button"
                size="sm"
                className="h-10 sm:h-8"
                data-testid="add-user-mcp-button"
                onClick={openAddServerDialog}
              >
                <Plus className="size-4" aria-hidden />
                {t('misc:connections.mcp.personal_add')}
              </Button>
            )}
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {myServersError && <ErrorNote>{myServersError}</ErrorNote>}

          {myServersLoading && myServers === null ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : myServersUnavailable ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <Server aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.mcp.personal_unavailable_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.mcp.personal_unavailable_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (myServers ?? []).length === 0 ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <Server aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.mcp.personal_empty_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.mcp.personal_empty_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <ul className="flex flex-col divide-y divide-border" data-testid="user-mcp-servers-list">
              {(myServers ?? []).map((srv) => {
                const busy = myServerBusyId === srv.server_id;
                const authLabel =
                  srv.auth_type === 'bearer'
                    ? t('misc:connections.mcp.personal_auth_bearer')
                    : srv.auth_type === 'header'
                      ? srv.header_name
                        ? t('misc:connections.mcp.personal_auth_header_named', { name: srv.header_name })
                        : t('misc:connections.mcp.personal_auth_header')
                      : t('misc:connections.mcp.personal_auth_none');
                return (
                  <li
                    key={srv.server_id}
                    className="flex min-w-0 flex-col gap-3 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between"
                    data-testid={`user-mcp-row-${srv.name}`}
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex min-w-0 flex-wrap items-center gap-2">
                        <span className="t-label min-w-0 break-words font-medium">{srv.name}</span>
                        <StatusPill tone={srv.enabled ? 'done' : 'idle'} className="shrink-0">
                          {srv.enabled
                            ? t('misc:connections.mcp.personal_status_enabled')
                            : t('misc:connections.mcp.personal_status_disabled')}
                        </StatusPill>
                        <Badge variant="outline" className="t-mono text-xs">
                          {t(`misc:connections.mcp.personal_transport_${srv.transport}`)}
                        </Badge>
                        <Badge variant="secondary" className="text-xs">
                          {authLabel}
                        </Badge>
                      </div>
                      <p className="t-mono break-all text-xs text-muted-foreground">
                        {safeUrlLabel(srv.url) ?? srv.url}
                      </p>
                      {srv.description && (
                        <p className="t-copy-sm break-words text-xs text-muted-foreground">
                          {srv.description}
                        </p>
                      )}
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                      <Switch
                        checked={srv.enabled}
                        disabled={busy}
                        aria-label={t('misc:connections.mcp.personal_toggle_aria', { name: srv.name })}
                        data-testid={`toggle-user-mcp-${srv.name}`}
                        onCheckedChange={(checked) => void toggleServerEnabled(srv, Boolean(checked))}
                      />
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="h-9 shrink-0 sm:h-7"
                        disabled={busy}
                        aria-label={t('misc:connections.mcp.personal_edit_aria', { name: srv.name })}
                        onClick={() => openEditServerDialog(srv)}
                      >
                        <Pencil className="size-3.5" aria-hidden />
                        {t('misc:connections.mcp.personal_edit')}
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="h-9 shrink-0 text-crimson-fg hover:text-crimson-fg sm:h-7"
                        disabled={busy}
                        aria-label={t('misc:connections.mcp.personal_delete_aria', { name: srv.name })}
                        onClick={() => setDeleteServerTarget(srv)}
                      >
                        <Trash2 className="size-3.5" aria-hidden />
                        {t('misc:connections.mcp.personal_delete')}
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* Show-once issued MCP client token panel */}
      {issuedToken && (
        <Card className="border border-primary/40" data-testid="issued-mcp-token-panel">
          <CardHeader>
            <CardTitle>{t('manage:mcp_tokens.issued_title', { name: issuedToken.name })}</CardTitle>
            <CardDescription>{t('manage:mcp_tokens.issued_intro')}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="flex items-start gap-2 rounded-lg border border-border bg-citrine-tint px-3 py-2 text-xs text-citrine-fg">
              <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
              <span className="break-words">{t('manage:mcp_tokens.issued_once_note')}</span>
            </div>
            <pre className="t-mono max-w-full overflow-x-auto rounded-lg border border-border bg-muted/40 p-3 text-xs">
              {mcpClientConfigSnippet(issuedToken.secret)}
            </pre>
            <div className="flex flex-wrap items-center justify-end gap-2">
              <ConnectionsCopyButton
                value={mcpClientConfigSnippet(issuedToken.secret)}
                label={t('misc:connections.mcp.tokens_copy_config')}
              />
              <Button type="button" size="sm" onClick={() => setIssuedToken(null)}>
                {t('manage:mcp_tokens.issued_done')}
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {/* External MCP client access keys (single home for MCP client tokens) */}
      <Card data-testid="mcp-client-tokens-card">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.mcp.tokens_title')}</CardTitle>
            <CardDescription className="break-words">{t('manage:mcp_tokens.description')}</CardDescription>
          </div>
          <CardAction className="flex shrink-0 flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-10 sm:size-8"
              aria-label={t('common:refresh')}
              disabled={tokensLoading}
              onClick={() => void loadTokens()}
            >
              <RefreshCw className={tokensLoading ? 'size-4 animate-spin' : 'size-4'} aria-hidden />
            </Button>
            {!tokensUnavailable && (
              <Button
                type="button"
                size="sm"
                className="h-10 sm:h-8"
                data-testid="issue-mcp-token-button"
                onClick={openIssueTokenDialog}
              >
                <Plus className="size-4" aria-hidden />
                {t('manage:mcp_tokens.issue')}
              </Button>
            )}
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {tokensError && <ErrorNote>{tokensError}</ErrorNote>}

          {tokensLoading && tokens === null ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : tokensUnavailable ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <KeyRound aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.mcp.tokens_unavailable_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.mcp.tokens_unavailable_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (tokens ?? []).length === 0 ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <KeyRound aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('manage:mcp_tokens.empty_title')}</EmptyTitle>
                <EmptyDescription>{t('manage:mcp_tokens.empty_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <ul className="flex flex-col divide-y divide-border" data-testid="mcp-tokens-list">
              {(tokens ?? []).map((row) => (
                <li
                  key={row.token_id}
                  className="flex min-w-0 flex-col gap-2 py-3 first:pt-0 last:pb-0 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="t-label break-words font-medium">{row.name}</span>
                      <Badge variant="outline">{t(`manage:mcp_tokens.scope_${row.scope}`)}</Badge>
                    </div>
                    <p className="t-copy-sm break-words text-xs text-muted-foreground">
                      {[
                        `${t('manage:mcp_tokens.column_last_used')}: ${row.last_used_at ? formatHubDateTime(row.last_used_at) : t('manage:mcp_tokens.never_used')}`,
                        `${t('manage:mcp_tokens.column_created')}: ${formatHubDateTime(row.created_at)}`,
                      ].join(' · ')}
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="h-9 shrink-0 text-crimson-fg hover:text-crimson-fg sm:h-7"
                    disabled={tokenBusyId === row.token_id}
                    onClick={() => setRevokeTokenTarget(row)}
                  >
                    <Trash2 className="size-3.5" aria-hidden />
                    {t('manage:mcp_tokens.revoke')}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* Work app OAuth connections — rendered only when connectors exist, errored, or just returned */}
      {showConnectorsCard && (
        <Card data-testid="work-app-connections-card">
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0 flex-1 space-y-1">
              <CardTitle>{t('misc:connections.mcp.apps_title')}</CardTitle>
              <CardDescription className="break-words">{t('misc:connections.intro')}</CardDescription>
            </div>
            <CardAction className="shrink-0">
              <Button
                type="button"
                variant="outline"
                size="icon"
                className="size-10 sm:size-8"
                aria-label={t('common:refresh')}
                onClick={() => void loadConnectors()}
              >
                <RefreshCw className="size-4" aria-hidden />
              </Button>
            </CardAction>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            {justConnected?.status === 'connected' && (
              <StatusPill tone="done" className="self-start">
                {t('misc:connections.connected_now', { name: justConnected.name })}
              </StatusPill>
            )}
            {justConnected?.status === 'connected' && adoptedIn !== null && adoptedIn > 0 && (
              <p className="t-label text-muted-foreground" data-testid="connection-adopted">
                {t('misc:connections.adopted', { count: adoptedIn, name: justConnected.name })}
              </p>
            )}
            {connectorsError && <ErrorNote>{connectorsError}</ErrorNote>}

            {availableConnectors.length > 0 && (
              <ul className="flex flex-col divide-y divide-border" data-testid="connections">
                {availableConnectors.map((connector) => {
                  const connected = connector.status === 'connected';
                  const expired = connector.status === 'needs_reauth';
                  return (
                    <li
                      key={connector.connector_id}
                      className="flex flex-col gap-2.5 py-3 first:pt-0 last:pb-0 sm:flex-row sm:flex-wrap sm:items-center sm:gap-3"
                      data-connector-id={connector.connector_id}
                    >
                      <div className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-2">
                        <div className="t-label min-w-0 break-words font-medium">{connector.name}</div>
                        {connected && (
                          <StatusPill tone="done" className="shrink-0">
                            {t('manage:connectors.status_connected')}
                          </StatusPill>
                        )}
                        {expired && (
                          <StatusPill tone="approval" className="shrink-0">
                            {t('manage:connectors.status_needs_reauth')}
                          </StatusPill>
                        )}
                      </div>
                      {connected ? (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-10 w-full shrink-0 justify-center text-crimson-fg hover:text-crimson-fg sm:h-7 sm:w-auto"
                          disabled={connectorBusy !== null}
                          onClick={() => setDisconnectTarget(connector)}
                        >
                          {t('manage:connectors.disconnect')}
                        </Button>
                      ) : (
                        <Button
                          type="button"
                          size="sm"
                          className="h-10 w-full shrink-0 justify-center sm:h-7 sm:w-auto"
                          disabled={connectorBusy !== null}
                          onClick={() => void runAuthorize(connector)}
                        >
                          {connectorBusy === connector.connector_id
                            ? t('manage:connectors.connecting')
                            : expired
                              ? t('manage:connectors.reconnect')
                              : t('manage:connectors.connect')}
                        </Button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </CardContent>
        </Card>
      )}

      {/* Session-scoped MCP credentials + Agent-attached MCP servers */}
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.mcp.session_title')}</CardTitle>
            <CardDescription className="break-words">{t('misc:connections.mcp.session_intro')}</CardDescription>
          </div>
          <CardAction className="flex shrink-0 flex-wrap items-center gap-2">
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-10 sm:size-8"
              aria-label={t('common:refresh')}
              disabled={attachedLoading}
              onClick={() => {
                void loadAttachedAndSessions();
                if (selectedSessionId) void loadSessionCreds(selectedSessionId);
              }}
            >
              <RefreshCw className={attachedLoading ? 'size-4 animate-spin' : 'size-4'} aria-hidden />
            </Button>
            {selectedSessionId && !sessionCredsUnavailable && (
              <Button
                type="button"
                size="sm"
                className="h-10 sm:h-8"
                data-testid="bind-session-mcp-button"
                onClick={openBindDialog}
              >
                <Plus className="size-4" aria-hidden />
                {t('misc:connections.mcp.bind_credential')}
              </Button>
            )}
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {attachedError && <ErrorNote>{attachedError}</ErrorNote>}
          {sessionCredsError && <ErrorNote>{sessionCredsError}</ErrorNote>}

          {attachedLoading ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : attachedUnavailable ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <Server aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.mcp.session_unavailable_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.mcp.session_unavailable_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <>
              <div className="space-y-2.5">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                  <span className="text-xs font-medium text-muted-foreground">
                    {t('misc:connections.mcp.credential_status_label')}
                  </span>
                  {sessions.length > 0 && (
                    <Select
                      value={selectedSessionId}
                      onValueChange={(value) => {
                        if (typeof value === 'string') setSelectedSessionId(value);
                      }}
                    >
                      <SelectTrigger
                        className="w-full sm:w-72"
                        aria-label={t('misc:connections.mcp.select_session')}
                      >
                        <SelectValue>
                          {selectedSession
                            ? sessionDisplayLabel(selectedSession, t('common:session'))
                            : t('misc:connections.mcp.select_session')}
                        </SelectValue>
                      </SelectTrigger>
                      <SelectContent>
                        {sessions.map((session) => (
                          <SelectItem key={session.session_id} value={session.session_id}>
                            {sessionDisplayLabel(session, t('common:session'))}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}
                </div>

                {sessions.length === 0 ? (
                  <Empty className="border border-dashed py-5">
                    <EmptyHeader>
                      <EmptyTitle>{t('misc:connections.mcp.no_sessions_title')}</EmptyTitle>
                      <EmptyDescription>{t('misc:connections.mcp.no_sessions_hint')}</EmptyDescription>
                    </EmptyHeader>
                    <EmptyContent>
                      <Link
                        to="/agents"
                        className="inline-flex h-8 items-center justify-center rounded-lg border border-border bg-background px-3 text-xs font-medium hover:bg-muted"
                      >
                        {t('misc:connections.open_agents')}
                      </Link>
                    </EmptyContent>
                  </Empty>
                ) : sessionCredsLoading ? (
                  <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
                    <LoaderCircle className="size-4 animate-spin" aria-hidden />
                    {t('common:loading')}
                  </p>
                ) : sessionCredsUnavailable ? (
                  <p className="t-copy-sm text-xs text-muted-foreground">
                    {t('misc:connections.mcp.credentials_unavailable')}
                  </p>
                ) : (sessionCreds ?? []).length === 0 ? (
                  <p className="t-copy-sm rounded-lg border border-dashed border-border px-3 py-4 text-center text-xs text-muted-foreground">
                    {t('misc:connections.mcp.credentials_empty')}
                  </p>
                ) : (
                  <ul className="flex flex-col divide-y divide-border rounded-lg border border-border px-3" data-testid="session-mcp-credentials-list">
                    {(sessionCreds ?? []).map((cred) => (
                      <li
                        key={cred.credential_id}
                        className="flex min-w-0 flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0 flex-1 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="t-label break-words font-medium">{cred.server_name}</span>
                            <Badge variant="outline" className="t-mono text-xs">{cred.auth_type}</Badge>
                            <StatusPill tone="done">{t('misc:connections.mcp.status_bound')}</StatusPill>
                          </div>
                          <p className="t-mono break-all text-xs text-muted-foreground">
                            {safeUrlLabel(cred.target_url) ?? cred.target_url}
                          </p>
                          <p className="t-copy-sm break-words text-xs text-muted-foreground">
                            {[
                              cred.header_names.length > 0
                                ? t('misc:connections.mcp.headers_label', { headers: cred.header_names.join(', ') })
                                : '',
                              cred.expires_at
                                ? t('misc:connections.mcp.expires_label', { at: formatHubDateTime(cred.expires_at) })
                                : '',
                            ].filter(Boolean).join(' · ')}
                          </p>
                        </div>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-9 shrink-0 text-crimson-fg hover:text-crimson-fg sm:h-7"
                          onClick={() => setRevokeCredTarget(cred)}
                        >
                          <Trash2 className="size-3.5" aria-hidden />
                          {t('manage:api_keys.revoke')}
                        </Button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="space-y-2 border-t border-border pt-3">
                <span className="text-xs font-medium text-muted-foreground">
                  {t('misc:connections.mcp.attached_label')}
                </span>
                {attachedServers.length === 0 ? (
                  <p className="t-copy-sm text-xs text-muted-foreground">
                    {t('misc:connections.mcp.attached_empty')}
                  </p>
                ) : (
                  <ul className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2" data-testid="attached-mcp-list">
                    {attachedServers.map((row) => (
                      <li
                        key={row.id}
                        className="flex min-w-0 flex-col gap-1 rounded-lg border border-border bg-muted/30 p-3"
                      >
                        <div className="flex min-w-0 flex-wrap items-center gap-2">
                          <span className="t-label min-w-0 break-words font-medium">{row.serverName}</span>
                          {row.transport && (
                            <Badge variant="outline" className="t-mono text-xs">{row.transport}</Badge>
                          )}
                          <Badge variant="secondary" className="text-xs">
                            {row.source === 'catalog'
                              ? (catalogLabel ?? t('misc:connections.catalog_neutral'))
                              : t('misc:connections.mcp.source_agent')}
                          </Badge>
                        </div>
                        {row.endpoint && (
                          <span className="t-mono truncate text-xs text-muted-foreground" title={row.endpoint}>
                            {row.endpoint}
                          </span>
                        )}
                        <Link
                          to={`/agents/${row.agentId}`}
                          className="w-fit text-xs text-primary underline-offset-4 hover:underline"
                        >
                          {row.agentName}
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </>
          )}
        </CardContent>
      </Card>

      {/* Add / Edit personal remote MCP server dialog */}
      <Dialog
        open={serverDialogOpen}
        onOpenChange={(open) => {
          setServerDialogOpen(open);
          if (!open) {
            setServerSecret('');
            setServerFormError('');
            setEditingServer(null);
          }
        }}
      >
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-md">
          <DialogHeader>
            <DialogTitle>
              {editingServer
                ? t('misc:connections.mcp.personal_edit_dialog_title')
                : t('misc:connections.mcp.personal_add_dialog_title')}
            </DialogTitle>
            <DialogDescription>
              {editingServer
                ? t('misc:connections.mcp.personal_edit_dialog_desc')
                : t('misc:connections.mcp.personal_add_dialog_desc')}
            </DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" data-testid="user-mcp-server-form" onSubmit={(event) => void submitServerForm(event)}>
            <Field>
              <FieldLabel htmlFor="user-mcp-name">
                {t('misc:connections.mcp.personal_field_name')}
              </FieldLabel>
              <Input
                id="user-mcp-name"
                value={serverName}
                placeholder={t('misc:connections.mcp.personal_field_name_placeholder')}
                readOnly={serverSaving}
                onChange={(event) => {
                  setServerName(event.target.value);
                  setServerFormError('');
                }}
              />
              <FieldDescription>{t('misc:connections.mcp.personal_field_name_hint')}</FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor="user-mcp-url">
                {t('misc:connections.mcp.personal_field_url')}
              </FieldLabel>
              <Input
                id="user-mcp-url"
                type="url"
                value={serverUrl}
                placeholder={t('misc:connections.mcp.personal_field_url_placeholder')}
                readOnly={serverSaving}
                onChange={(event) => {
                  setServerUrl(event.target.value);
                  setServerFormError('');
                }}
              />
              <FieldDescription>{t('misc:connections.mcp.personal_field_url_hint')}</FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor="user-mcp-transport">
                {t('misc:connections.mcp.personal_field_transport')}
              </FieldLabel>
              <Select
                value={serverTransport}
                onValueChange={(value) => {
                  if (value === 'streamable_http' || value === 'sse') setServerTransport(value);
                }}
              >
                <SelectTrigger id="user-mcp-transport" className="w-full">
                  <SelectValue>
                    {t(`misc:connections.mcp.personal_transport_${serverTransport}`)}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="streamable_http">
                    {t('misc:connections.mcp.personal_transport_streamable_http')}
                  </SelectItem>
                  <SelectItem value="sse">
                    {t('misc:connections.mcp.personal_transport_sse')}
                  </SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field>
              <FieldLabel htmlFor="user-mcp-auth">
                {t('misc:connections.mcp.personal_field_auth')}
              </FieldLabel>
              <Select
                value={serverAuthType}
                onValueChange={(value) => {
                  if (value === 'none' || value === 'bearer' || value === 'header') {
                    setServerAuthType(value);
                    setServerSecret('');
                    setServerFormError('');
                  }
                }}
              >
                <SelectTrigger id="user-mcp-auth" className="w-full">
                  <SelectValue>
                    {t(`misc:connections.mcp.personal_auth_${serverAuthType}`)}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">
                    {t('misc:connections.mcp.personal_auth_none')}
                  </SelectItem>
                  <SelectItem value="bearer">
                    {t('misc:connections.mcp.personal_auth_bearer')}
                  </SelectItem>
                  <SelectItem value="header">
                    {t('misc:connections.mcp.personal_auth_header')}
                  </SelectItem>
                </SelectContent>
              </Select>
            </Field>
            {serverAuthType === 'header' && (
              <Field>
                <FieldLabel htmlFor="user-mcp-header-name">
                  {t('misc:connections.mcp.personal_field_header_name')}
                </FieldLabel>
                <Input
                  id="user-mcp-header-name"
                  value={serverHeaderName}
                  placeholder={t('misc:connections.mcp.personal_field_header_name_placeholder')}
                  readOnly={serverSaving}
                  onChange={(event) => {
                    setServerHeaderName(event.target.value);
                    setServerFormError('');
                  }}
                />
              </Field>
            )}
            {serverAuthType !== 'none' && (
              <Field>
                <FieldLabel htmlFor="user-mcp-secret">
                  {t('misc:connections.mcp.personal_field_secret')}
                </FieldLabel>
                <Input
                  id="user-mcp-secret"
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={serverSecret}
                  placeholder={t('misc:connections.mcp.personal_field_secret_placeholder')}
                  readOnly={serverSaving}
                  onChange={(event) => {
                    setServerSecret(event.target.value);
                    setServerFormError('');
                  }}
                />
                <FieldDescription>
                  {editingServer && editingServer.auth_type === serverAuthType && editingServer.has_secret
                    ? t('misc:connections.mcp.personal_field_secret_keep_hint')
                    : t('misc:connections.mcp.personal_field_secret_write_only')}
                </FieldDescription>
              </Field>
            )}
            <Field>
              <FieldLabel htmlFor="user-mcp-description">
                {t('misc:connections.mcp.personal_field_description')}
              </FieldLabel>
              <Input
                id="user-mcp-description"
                value={serverDescription}
                placeholder={t('misc:connections.mcp.personal_field_description_placeholder')}
                readOnly={serverSaving}
                onChange={(event) => setServerDescription(event.target.value)}
              />
              {serverFormError && <FieldError>{serverFormError}</FieldError>}
            </Field>
            <DialogFooter>
              <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={!canSubmitServerForm}>
                {editingServer
                  ? t('misc:connections.mcp.personal_save_edit')
                  : t('misc:connections.mcp.personal_save_new')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Delete personal MCP server AlertDialog */}
      <AlertDialog open={deleteServerTarget !== null} onOpenChange={(open) => { if (!open) setDeleteServerTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {deleteServerTarget
                ? t('misc:connections.mcp.personal_delete_title', { name: deleteServerTarget.name })
                : ''}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.mcp.personal_delete_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmDeleteServer()}>
              {t('misc:connections.mcp.personal_delete')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* Bind session MCP credential dialog */}
      <Dialog
        open={bindOpen}
        onOpenChange={(open) => {
          setBindOpen(open);
          if (!open) {
            setBindSecret('');
            setBindError('');
          }
        }}
      >
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t('misc:connections.mcp.bind_dialog_title')}</DialogTitle>
            <DialogDescription>{t('misc:connections.mcp.bind_dialog_desc')}</DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" onSubmit={(event) => void submitBindCredential(event)}>
            <Field>
              <FieldLabel htmlFor="connections-mcp-server-name">
                {t('misc:connections.mcp.field_server_name')}
              </FieldLabel>
              <Input
                id="connections-mcp-server-name"
                value={bindServer}
                placeholder="linear"
                readOnly={binding}
                onChange={(event) => {
                  setBindServer(event.target.value);
                  setBindError('');
                }}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="connections-mcp-auth-mode">
                {t('misc:connections.mcp.field_auth_type')}
              </FieldLabel>
              <Select
                value={bindMode}
                onValueChange={(value) => {
                  if (value === 'static_bearer' || value === 'mcp_static_header') setBindMode(value);
                }}
              >
                <SelectTrigger id="connections-mcp-auth-mode" className="w-full">
                  <SelectValue>
                    {bindMode === 'static_bearer'
                      ? t('misc:connections.mcp.auth_bearer')
                      : t('misc:connections.mcp.auth_header')}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="static_bearer">{t('misc:connections.mcp.auth_bearer')}</SelectItem>
                  <SelectItem value="mcp_static_header">{t('misc:connections.mcp.auth_header')}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            {bindMode === 'mcp_static_header' && (
              <Field>
                <FieldLabel htmlFor="connections-mcp-header-name">
                  {t('misc:connections.mcp.field_header_name')}
                </FieldLabel>
                <Input
                  id="connections-mcp-header-name"
                  value={bindHeaderName}
                  placeholder="X-API-Key"
                  readOnly={binding}
                  onChange={(event) => setBindHeaderName(event.target.value)}
                />
              </Field>
            )}
            <Field>
              <FieldLabel htmlFor="connections-mcp-secret">
                {t('misc:connections.mcp.field_secret')}
              </FieldLabel>
              <Input
                id="connections-mcp-secret"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={bindSecret}
                readOnly={binding}
                onChange={(event) => {
                  setBindSecret(event.target.value);
                  setBindError('');
                }}
              />
              <FieldDescription>{t('misc:connections.mcp.secret_write_only')}</FieldDescription>
              {bindError && <FieldError>{bindError}</FieldError>}
            </Field>
            <DialogFooter>
              <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={binding || !bindServer.trim() || !bindSecret.trim()}>
                {t('common:save')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Issue MCP client key dialog */}
      <Dialog open={issueOpen} onOpenChange={setIssueOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t('manage:mcp_tokens.issue_title')}</DialogTitle>
            <DialogDescription>{t('manage:mcp_tokens.issue_intro')}</DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" onSubmit={(event) => void submitIssueToken(event)}>
            <Field>
              <FieldLabel htmlFor="connections-mcp-token-name">{t('manage:mcp_tokens.field_name')}</FieldLabel>
              <Input
                id="connections-mcp-token-name"
                value={tokenName}
                placeholder={t('manage:mcp_tokens.field_name_placeholder')}
                readOnly={tokenIssuing}
                onChange={(event) => {
                  setTokenName(event.target.value);
                  setTokenIssueError('');
                }}
              />
              <FieldDescription>{t('manage:mcp_tokens.field_name_help')}</FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor="connections-mcp-token-scope">{t('manage:mcp_tokens.field_scope')}</FieldLabel>
              <Select
                value={tokenScope}
                onValueChange={(value) => {
                  if (value === 'read' || value === 'converse') setTokenScope(value);
                }}
              >
                <SelectTrigger id="connections-mcp-token-scope" className="w-full">
                  <SelectValue>
                    {t(`manage:mcp_tokens.scope_${tokenScope}`)}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="converse">{t('manage:mcp_tokens.scope_converse')}</SelectItem>
                  <SelectItem value="read">{t('manage:mcp_tokens.scope_read')}</SelectItem>
                </SelectContent>
              </Select>
              <FieldDescription>{t('manage:mcp_tokens.field_scope_help')}</FieldDescription>
              {tokenIssueError && <FieldError>{tokenIssueError}</FieldError>}
            </Field>
            <DialogFooter>
              <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={tokenIssuing || !tokenName.trim()}>
                {t('manage:mcp_tokens.issue')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Disconnect work app AlertDialog */}
      <AlertDialog open={disconnectTarget !== null} onOpenChange={(open) => { if (!open) setDisconnectTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {disconnectTarget
                ? t('misc:connections.mcp.disconnect_title', { name: disconnectTarget.name })
                : ''}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.mcp.disconnect_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmDisconnect()}>
              {t('manage:connectors.disconnect')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* Revoke session MCP credential AlertDialog */}
      <AlertDialog open={revokeCredTarget !== null} onOpenChange={(open) => { if (!open) setRevokeCredTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {revokeCredTarget
                ? t('misc:connections.mcp.revoke_cred_title', { name: revokeCredTarget.server_name })
                : ''}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.mcp.revoke_cred_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmRevokeCred()}>
              {t('manage:api_keys.revoke')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* Revoke MCP client token AlertDialog */}
      <AlertDialog open={revokeTokenTarget !== null} onOpenChange={(open) => { if (!open) setRevokeTokenTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {revokeTokenTarget
                ? t('misc:connections.mcp.revoke_token_title', { name: revokeTokenTarget.name })
                : ''}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.mcp.revoke_token_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmRevokeToken()}>
              {t('manage:mcp_tokens.revoke')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
