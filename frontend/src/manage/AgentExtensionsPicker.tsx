import { useMemo, useState } from 'react';
import { Link } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { ChevronRightIcon, Code2, ExternalLink, Plus, Trash2 } from 'lucide-react';

import { ErrorNote } from '@/components/shell';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { cn } from '@/lib/utils';
import { useOptionalSettings } from '@/settings';
import {
  skillSourceLabel,
  type EnginePackageKind,
  type SkillDescriptor,
  type UserMcpServer,
  type UserPlugin,
  type UserSkill,
} from '@/types';
import { ConsoleJsonField } from './console/ConsoleForm';

const MCP_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/;

/** Parse a Git skill descriptor `repo[@ref][#path]` into editable parts. */
export function parseSkillDescriptorParts(raw: string): {
  repo: string;
  ref: string;
  path: string;
  name: string;
} {
  const trimmed = raw.trim();
  const hashIdx = trimmed.indexOf('#');
  const repoRef = hashIdx >= 0 ? trimmed.slice(0, hashIdx) : trimmed;
  const path = hashIdx >= 0 ? trimmed.slice(hashIdx + 1).trim().replace(/^\/+|\/+$/g, '') : '';

  let searchFrom = 0;
  const schemeMatch = repoRef.match(/^[A-Za-z][A-Za-z0-9+.-]*:\/\//);
  if (schemeMatch) {
    const authStart = schemeMatch[0].length;
    const slashIdx = repoRef.indexOf('/', authStart);
    const authEnd = slashIdx >= 0 ? slashIdx : repoRef.length;
    const userAt = repoRef.lastIndexOf('@', authEnd);
    searchFrom = userAt >= authStart ? userAt + 1 : authStart;
  } else {
    const colonIdx = repoRef.indexOf(':');
    const firstAt = repoRef.indexOf('@');
    searchFrom = firstAt >= 0 && (colonIdx < 0 || firstAt < colonIdx) ? firstAt + 1 : 0;
  }

  const refAt = repoRef.indexOf('@', searchFrom);
  const repo = (refAt >= 0 ? repoRef.slice(0, refAt) : repoRef).trim();
  const ref = (refAt >= 0 ? repoRef.slice(refAt + 1) : '').trim();

  let name = '';
  if (path) {
    name = path.split('/').filter(Boolean).pop() ?? '';
  } else {
    const cleanRepo = repo.endsWith('.git') ? repo.slice(0, -4) : repo;
    name = cleanRepo.split(/[/:]/).filter(Boolean).pop() ?? trimmed;
  }

  return { repo, ref, path, name };
}

/** Build a canonical Git skill descriptor `<repo>[@<ref>][#<path>]`. */
export function buildSkillDescriptor(repoInput: string, refInput: string, pathInput: string): string {
  const rawRepo = repoInput.trim();
  if (!rawRepo) return '';
  const parsed = parseSkillDescriptorParts(rawRepo);
  const repo = parsed.repo;
  const ref = refInput.trim() || parsed.ref;
  const path = pathInput.trim().replace(/^\/+|\/+$/g, '') || parsed.path;
  let out = repo;
  if (ref) out += `@${ref}`;
  if (path) out += `#${path}`;
  return out;
}

function normalizeMcpMap(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const record = value as Record<string, unknown>;
  const inner = record.mcp_servers;
  const map = inner && typeof inner === 'object' && !Array.isArray(inner)
    ? (inner as Record<string, unknown>)
    : record;
  return { ...map };
}

function sanitizeEndpoint(raw: unknown): string {
  if (typeof raw !== 'string') return '';
  const trimmed = raw.trim();
  if (!trimmed) return '';
  try {
    const parsed = new URL(trimmed);
    return `${parsed.origin}${parsed.pathname}`;
  } catch {
    return trimmed.split(/[?#]/, 1)[0] || trimmed;
  }
}

function transportLabel(raw: unknown): string {
  const t = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  if (t === 'sse' || t === 'server_sent_events') return 'SSE';
  if (t === 'streamable_http' || t === 'streamablehttp' || t === 'http') return 'HTTP';
  return t ? t.toUpperCase() : 'MCP';
}

function authBadgeLabel(server: UserMcpServer, t: (k: string, o?: Record<string, unknown>) => string): string {
  if (server.auth_type === 'bearer') return t('misc:connections.mcp.personal_auth_bearer');
  if (server.auth_type === 'header') {
    return server.header_name
      ? t('misc:connections.mcp.personal_auth_header_named', { name: server.header_name })
      : t('misc:connections.mcp.personal_auth_header');
  }
  return t('misc:connections.mcp.personal_auth_none');
}

function ConnectionsShortcut({
  tab,
  label,
}: {
  tab: 'mcp' | 'skills' | 'plugins';
  label: string;
}) {
  const settings = useOptionalSettings();
  if (settings) {
    return (
      <Button
        type="button"
        variant="link"
        size="sm"
        className="h-auto p-0 text-xs"
        onClick={() => settings.openSettings('connections', tab)}
      >
        {label}
        <ExternalLink className="ml-1 size-3" aria-hidden />
      </Button>
    );
  }
  return (
    <Link
      to={`/connections?tab=${tab}`}
      className="inline-flex items-center gap-1 text-xs font-medium text-primary underline-offset-4 hover:underline"
    >
      {label}
      <ExternalLink className="size-3" aria-hidden />
    </Link>
  );
}

/**
 * Visual picker for an Agent's `mcp_servers` field:
 * checkbox cards from personal Connections, structured inline custom add,
 * and a collapsible JSON escape hatch.
 */
export function AgentMcpServersField({
  id,
  value,
  onChange,
  onInvalid,
  disabled,
  invalid,
  personalServers,
}: {
  id: string;
  value: unknown;
  onChange: (next: unknown) => void;
  onInvalid: (bad: boolean) => void;
  disabled: boolean;
  invalid?: boolean;
  personalServers: UserMcpServer[];
}) {
  const { t } = useTranslation();
  const [adding, setAdding] = useState(false);
  const [customName, setCustomName] = useState('');
  const [customUrl, setCustomUrl] = useState('');
  const [customTransport, setCustomTransport] = useState<'http' | 'sse'>('http');
  const [addError, setAddError] = useState('');
  const [jsonOpen, setJsonOpen] = useState(false);

  const servers = useMemo(() => normalizeMcpMap(value), [value]);
  const personalNames = useMemo(
    () => new Set(personalServers.map((s) => s.name)),
    [personalServers],
  );
  const customEntries = useMemo(
    () => Object.entries(servers).filter(([name]) => !personalNames.has(name)),
    [servers, personalNames],
  );

  const togglePersonal = (server: UserMcpServer, checked: boolean) => {
    const next = { ...servers };
    if (checked) {
      next[server.name] = {
        type: server.transport === 'sse' ? 'sse' : 'http',
        url: server.url,
      };
    } else {
      delete next[server.name];
    }
    onChange(next);
  };

  const removeServer = (name: string) => {
    const next = { ...servers };
    delete next[name];
    onChange(next);
  };

  const handleAddCustom = () => {
    const name = customName.trim();
    const url = customUrl.trim();
    if (!MCP_NAME_RE.test(name)) {
      setAddError(t('manage:agent_extensions.mcp_err_name'));
      return;
    }
    if (Object.prototype.hasOwnProperty.call(servers, name)) {
      setAddError(t('manage:agent_extensions.mcp_err_exists', { name }));
      return;
    }
    try {
      const parsed = new URL(url);
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        throw new Error('protocol');
      }
    } catch {
      setAddError(t('manage:agent_extensions.mcp_err_url'));
      return;
    }
    setAddError('');
    onChange({
      ...servers,
      [name]: { type: customTransport, url },
    });
    setCustomName('');
    setCustomUrl('');
    setCustomTransport('http');
    setAdding(false);
  };

  return (
    <div id={id} className="flex min-w-0 flex-col gap-3" data-testid="agent-mcp-picker">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-medium text-muted-foreground">
          {t('manage:agent_extensions.mcp_from_connections')}
        </span>
        <ConnectionsShortcut tab="mcp" label={t('manage:agent_extensions.manage_in_connections')} />
      </div>

      {personalServers.length > 0 ? (
        <ul className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2" data-testid="agent-mcp-personal-list">
          {personalServers.map((server) => {
            const checked = Object.prototype.hasOwnProperty.call(servers, server.name);
            const checkboxId = `${id}-personal-${server.server_id}`;
            return (
              <li key={server.server_id}>
                <label
                  htmlFor={checkboxId}
                  className={cn(
                    'flex h-full cursor-pointer items-start gap-3 rounded-lg border p-3 transition-colors',
                    checked ? 'border-primary bg-primary/5' : 'border-border bg-card hover:bg-muted/40',
                    disabled && 'cursor-not-allowed opacity-60',
                  )}
                >
                  <Checkbox
                    id={checkboxId}
                    checked={checked}
                    disabled={disabled}
                    onCheckedChange={(state) => togglePersonal(server, state === true)}
                    className="mt-0.5"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                      <span className="t-mono truncate text-xs font-medium text-foreground">
                        {server.name}
                      </span>
                      <Badge variant="secondary" className="text-[11px]">
                        {transportLabel(server.transport)}
                      </Badge>
                      <Badge variant="outline" className="text-[11px]">
                        {authBadgeLabel(server, t)}
                      </Badge>
                      {!server.enabled && (
                        <Badge variant="outline" className="text-[11px] text-muted-foreground">
                          {t('misc:connections.mcp.personal_status_disabled')}
                        </Badge>
                      )}
                    </div>
                    <p className="t-mono truncate text-[11px] text-muted-foreground">
                      {sanitizeEndpoint(server.url)}
                    </p>
                    {server.description && (
                      <p className="line-clamp-2 text-xs text-muted-foreground">
                        {server.description}
                      </p>
                    )}
                  </div>
                </label>
              </li>
            );
          })}
        </ul>
      ) : (
        <div className="rounded-lg border border-dashed border-border bg-muted/20 px-3 py-2.5 text-xs text-muted-foreground">
          {t('manage:agent_extensions.mcp_empty_personal')}
        </div>
      )}

      {customEntries.length > 0 && (
        <div className="flex flex-col gap-1.5" data-testid="agent-mcp-custom-list">
          <span className="text-xs font-medium text-muted-foreground">
            {t('manage:agent_extensions.mcp_custom_attached')}
          </span>
          <ul className="divide-y rounded-lg border border-border bg-card">
            {customEntries.map(([name, rawCfg]) => {
              const cfg = rawCfg && typeof rawCfg === 'object' && !Array.isArray(rawCfg)
                ? (rawCfg as Record<string, unknown>)
                : {};
              const url = sanitizeEndpoint(cfg.url);
              const cmd = typeof cfg.command === 'string' ? cfg.command : '';
              return (
                <li key={name} className="flex min-w-0 items-center gap-2.5 px-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                      <span className="t-mono truncate text-xs font-medium text-foreground">{name}</span>
                      <Badge variant="secondary" className="text-[11px]">
                        {cmd ? 'STDIO' : transportLabel(cfg.transport ?? cfg.type)}
                      </Badge>
                    </div>
                    {(url || cmd) && (
                      <p className="t-mono truncate text-[11px] text-muted-foreground">
                        {url || cmd}
                      </p>
                    )}
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-7 shrink-0 text-muted-foreground hover:text-destructive"
                    disabled={disabled}
                    aria-label={t('manage:agent_extensions.remove_item', { name })}
                    onClick={() => removeServer(name)}
                  >
                    <Trash2 className="size-3.5" aria-hidden />
                  </Button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {adding ? (
        <div className="flex flex-col gap-2.5 rounded-lg border border-border bg-muted/20 p-3" data-testid="agent-mcp-add-form">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_110px]">
            <Input
              value={customName}
              onChange={(e) => setCustomName(e.target.value)}
              placeholder={t('manage:agent_extensions.mcp_name_placeholder')}
              aria-label={t('manage:agent_extensions.mcp_name_label')}
              disabled={disabled}
              className="h-8 text-xs"
            />
            <Select
              value={customTransport}
              onValueChange={(v) => setCustomTransport(v === 'sse' ? 'sse' : 'http')}
              disabled={disabled}
            >
              <SelectTrigger className="h-8 text-xs" aria-label={t('manage:agent_extensions.mcp_transport_label')}>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="http">HTTP</SelectItem>
                <SelectItem value="sse">SSE</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <Input
            value={customUrl}
            onChange={(e) => setCustomUrl(e.target.value)}
            placeholder={t('manage:agent_extensions.mcp_url_placeholder')}
            aria-label={t('manage:agent_extensions.mcp_url_label')}
            disabled={disabled}
            className="h-8 font-mono text-xs"
          />
          {addError && <ErrorNote>{addError}</ErrorNote>}
          <div className="flex items-center gap-2">
            <Button type="button" size="sm" className="h-7 text-xs" disabled={disabled} onClick={handleAddCustom}>
              {t('manage:agent_extensions.add_confirm')}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 text-xs"
              onClick={() => {
                setAdding(false);
                setAddError('');
              }}
            >
              {t('common:cancel')}
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 gap-1.5 text-xs"
            disabled={disabled}
            onClick={() => setAdding(true)}
            data-testid="agent-mcp-add-toggle"
          >
            <Plus className="size-3.5" aria-hidden />
            {t('manage:agent_extensions.mcp_add_custom')}
          </Button>
        </div>
      )}

      <Collapsible open={jsonOpen || Boolean(invalid)} onOpenChange={setJsonOpen}>
        <CollapsibleTrigger
          render={(props) => (
            <button
              {...props}
              type="button"
              className={cn(
                'flex cursor-pointer items-center gap-1 border-none bg-transparent p-0 text-xs text-muted-foreground hover:text-foreground',
                props.className,
              )}
              data-testid="agent-mcp-json-toggle"
            />
          )}
        >
          <ChevronRightIcon className={cn('size-3.5 transition-transform', (jsonOpen || invalid) && 'rotate-90')} />
          <Code2 className="size-3.5" aria-hidden />
          {t('manage:agent_extensions.advanced_json')}
        </CollapsibleTrigger>
        <CollapsibleContent className="pt-2">
          <ConsoleJsonField
            id={`${id}-json`}
            value={servers}
            rows={6}
            placeholder='{"docs": {"type": "http", "url": "https://mcp.example.com/mcp"}}'
            onChange={(next) => onChange(next ?? {})}
            onValidityChange={(ok) => onInvalid(!ok)}
            disabled={disabled}
          />
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}

/**
 * Visual picker for an Agent's `skills` field:
 * checkbox cards from personal Skills library and existing Agents, structured
 * inline Git Skill add, and a collapsible JSON escape hatch.
 */
export function AgentSkillsField({
  id,
  value,
  onChange,
  onInvalid,
  disabled,
  invalid,
  personalSkills,
  peerSkills = [],
}: {
  id: string;
  value: unknown;
  onChange: (next: unknown) => void;
  onInvalid: (bad: boolean) => void;
  disabled: boolean;
  invalid?: boolean;
  personalSkills: UserSkill[];
  peerSkills?: string[];
}) {
  const { t } = useTranslation();
  const [adding, setAdding] = useState(false);
  const [repo, setRepo] = useState('');
  const [ref, setRef] = useState('');
  const [path, setPath] = useState('');
  const [addError, setAddError] = useState('');
  const [jsonOpen, setJsonOpen] = useState(false);

  const items: SkillDescriptor[] = useMemo(
    () => (Array.isArray(value) ? (value as SkillDescriptor[]) : []),
    [value],
  );
  const selectedStrings = useMemo(
    () => new Set(items.filter((item): item is string => typeof item === 'string').map((s) => s.trim())),
    [items],
  );
  const personalSources = useMemo(
    () => new Set(personalSkills.map((s) => s.source.trim())),
    [personalSkills],
  );
  const reusablePeerSkills = useMemo(
    () => peerSkills.filter((src) => !personalSources.has(src.trim())),
    [peerSkills, personalSources],
  );
  const peerSourceSet = useMemo(
    () => new Set(reusablePeerSkills.map((s) => s.trim())),
    [reusablePeerSkills],
  );
  const customItems = useMemo(
    () =>
      items.filter((item) => {
        if (typeof item !== 'string') return true;
        const clean = item.trim();
        return !personalSources.has(clean) && !peerSourceSet.has(clean);
      }),
    [items, personalSources, peerSourceSet],
  );

  const toggleSource = (source: string, checked: boolean) => {
    const clean = source.trim();
    if (checked) {
      if (selectedStrings.has(clean)) return;
      onChange([...items, clean]);
    } else {
      onChange(items.filter((item) => !(typeof item === 'string' && item.trim() === clean)));
    }
  };

  const removeItem = (target: SkillDescriptor) => {
    const targetKey = typeof target === 'string' ? target.trim() : JSON.stringify(target);
    onChange(
      items.filter((item) => {
        const key = typeof item === 'string' ? item.trim() : JSON.stringify(item);
        return key !== targetKey;
      }),
    );
  };

  const handleAddCustom = () => {
    const descriptor = buildSkillDescriptor(repo, ref, path);
    if (!descriptor) {
      setAddError(t('manage:agent_extensions.skill_err_repo'));
      return;
    }
    if (selectedStrings.has(descriptor)) {
      setAddError(t('manage:agent_extensions.skill_err_exists'));
      return;
    }
    setAddError('');
    onChange([...items, descriptor]);
    setRepo('');
    setRef('');
    setPath('');
    setAdding(false);
  };

  return (
    <div id={id} className="flex min-w-0 flex-col gap-3" data-testid="agent-skills-picker">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-medium text-muted-foreground">
          {t('manage:agent_extensions.skills_from_library')}
        </span>
        <ConnectionsShortcut tab="skills" label={t('manage:agent_extensions.manage_skills_in_connections')} />
      </div>

      {personalSkills.length > 0 ? (
        <ul className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2" data-testid="agent-skills-personal-list">
          {personalSkills.map((skill) => {
            const checked = selectedStrings.has(skill.source.trim());
            const checkboxId = `${id}-personal-${skill.skill_id}`;
            return (
              <li key={skill.skill_id}>
                <label
                  htmlFor={checkboxId}
                  className={cn(
                    'flex h-full cursor-pointer items-start gap-3 rounded-lg border p-3 transition-colors',
                    checked ? 'border-primary bg-primary/5' : 'border-border bg-card hover:bg-muted/40',
                    disabled && 'cursor-not-allowed opacity-60',
                  )}
                >
                  <Checkbox
                    id={checkboxId}
                    checked={checked}
                    disabled={disabled}
                    onCheckedChange={(state) => toggleSource(skill.source, state === true)}
                    className="mt-0.5"
                  />
                  <div className="min-w-0 flex-1 space-y-1">
                    <span className="t-mono block truncate text-xs font-medium text-foreground">
                      {skill.name}
                    </span>
                    <p className="t-mono truncate text-[11px] text-muted-foreground" title={skill.source}>
                      {skill.source}
                    </p>
                    {skill.description && (
                      <p className="line-clamp-2 text-xs text-muted-foreground">
                        {skill.description}
                      </p>
                    )}
                  </div>
                </label>
              </li>
            );
          })}
        </ul>
      ) : reusablePeerSkills.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border bg-muted/20 px-3 py-2.5 text-xs text-muted-foreground">
          {t('manage:agent_extensions.skills_empty_personal')}
        </div>
      ) : null}

      {reusablePeerSkills.length > 0 && (
        <div className="flex flex-col gap-1.5" data-testid="agent-skills-peer-list">
          <span className="text-xs font-medium text-muted-foreground">
            {t('manage:agent_extensions.skills_from_agents')}
          </span>
          <ul className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2">
            {reusablePeerSkills.map((source, index) => {
              const checked = selectedStrings.has(source.trim());
              const parts = parseSkillDescriptorParts(source);
              const checkboxId = `${id}-peer-${index}`;
              return (
                <li key={source}>
                  <label
                    htmlFor={checkboxId}
                    className={cn(
                      'flex h-full cursor-pointer items-start gap-3 rounded-lg border p-2.5 transition-colors',
                      checked ? 'border-primary bg-primary/5' : 'border-border bg-card hover:bg-muted/40',
                      disabled && 'cursor-not-allowed opacity-60',
                    )}
                  >
                    <Checkbox
                      id={checkboxId}
                      checked={checked}
                      disabled={disabled}
                      onCheckedChange={(state) => toggleSource(source, state === true)}
                      className="mt-0.5"
                    />
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <span className="t-mono block truncate text-xs font-medium text-foreground">
                        {parts.name}
                      </span>
                      <p className="t-mono truncate text-[11px] text-muted-foreground" title={source}>
                        {source}
                      </p>
                    </div>
                  </label>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {customItems.length > 0 && (
        <div className="flex flex-col gap-1.5" data-testid="agent-skills-custom-list">
          <span className="text-xs font-medium text-muted-foreground">
            {t('manage:agent_extensions.skills_custom_attached')}
          </span>
          <ul className="divide-y rounded-lg border border-border bg-card">
            {customItems.map((item, idx) => {
              const label = skillSourceLabel(item);
              const sub = typeof item === 'string' ? item : String(item.source ?? '');
              return (
                <li key={`${label}-${idx}`} className="flex min-w-0 items-center gap-2.5 px-3 py-2">
                  <div className="min-w-0 flex-1">
                    <span className="t-mono block truncate text-xs font-medium text-foreground">
                      {label}
                    </span>
                    <p className="t-mono truncate text-[11px] text-muted-foreground" title={sub}>
                      {sub}
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-7 shrink-0 text-muted-foreground hover:text-destructive"
                    disabled={disabled}
                    aria-label={t('manage:agent_extensions.remove_item', { name: label })}
                    onClick={() => removeItem(item)}
                  >
                    <Trash2 className="size-3.5" aria-hidden />
                  </Button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {adding ? (
        <div className="flex flex-col gap-2.5 rounded-lg border border-border bg-muted/20 p-3" data-testid="agent-skills-add-form">
          <Input
            value={repo}
            onChange={(e) => setRepo(e.target.value)}
            placeholder={t('manage:agent_extensions.skill_repo_placeholder')}
            aria-label={t('manage:agent_extensions.skill_repo_label')}
            disabled={disabled}
            className="h-8 font-mono text-xs"
          />
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <Input
              value={ref}
              onChange={(e) => setRef(e.target.value)}
              placeholder={t('manage:agent_extensions.skill_ref_placeholder')}
              aria-label={t('manage:agent_extensions.skill_ref_label')}
              disabled={disabled}
              className="h-8 font-mono text-xs"
            />
            <Input
              value={path}
              onChange={(e) => setPath(e.target.value)}
              placeholder={t('manage:agent_extensions.skill_path_placeholder')}
              aria-label={t('manage:agent_extensions.skill_path_label')}
              disabled={disabled}
              className="h-8 font-mono text-xs"
            />
          </div>
          {addError && <ErrorNote>{addError}</ErrorNote>}
          <div className="flex items-center gap-2">
            <Button type="button" size="sm" className="h-7 text-xs" disabled={disabled} onClick={handleAddCustom}>
              {t('manage:agent_extensions.add_confirm')}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-7 text-xs"
              onClick={() => {
                setAdding(false);
                setAddError('');
              }}
            >
              {t('common:cancel')}
            </Button>
          </div>
        </div>
      ) : (
        <div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 gap-1.5 text-xs"
            disabled={disabled}
            onClick={() => setAdding(true)}
            data-testid="agent-skills-add-toggle"
          >
            <Plus className="size-3.5" aria-hidden />
            {t('manage:agent_extensions.skill_add_custom')}
          </Button>
        </div>
      )}

      <Collapsible open={jsonOpen || Boolean(invalid)} onOpenChange={setJsonOpen}>
        <CollapsibleTrigger
          render={(props) => (
            <button
              {...props}
              type="button"
              className={cn(
                'flex cursor-pointer items-center gap-1 border-none bg-transparent p-0 text-xs text-muted-foreground hover:text-foreground',
                props.className,
              )}
              data-testid="agent-skills-json-toggle"
            />
          )}
        >
          <ChevronRightIcon className={cn('size-3.5 transition-transform', (jsonOpen || invalid) && 'rotate-90')} />
          <Code2 className="size-3.5" aria-hidden />
          {t('manage:agent_extensions.advanced_json')}
        </CollapsibleTrigger>
        <CollapsibleContent className="pt-2">
          <ConsoleJsonField
            id={`${id}-json`}
            value={items}
            rows={5}
            placeholder='["https://github.com/anthropics/skills.git@main#skills/skill-creator"]'
            onChange={(next) => onChange(Array.isArray(next) ? next : [])}
            onValidityChange={(ok) => onInvalid(!ok)}
            disabled={disabled}
          />
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}

/**
 * Determine whether a saved plugin format can be mounted on the selected engine.
 * Codex natively reads `.codex-plugin`, `.claude-plugin`, and Agent Plugins v1.0
 * manifests, so `claude-plugin` and `agent-plugin` adapt cleanly to `codex-plugin`.
 */
export function resolveCompatiblePackageKind(
  pluginKind: string,
  supportedKinds: string[],
): { targetKind: string; adapted: boolean } | null {
  if (supportedKinds.includes(pluginKind)) {
    return { targetKind: pluginKind, adapted: false };
  }
  if (
    supportedKinds.includes('codex-plugin')
    && (pluginKind === 'claude-plugin' || pluginKind === 'agent-plugin')
  ) {
    return { targetKind: 'codex-plugin', adapted: true };
  }
  return null;
}

function packageKey(pkg: { url?: unknown; paths?: unknown }): string {
  const url = String(pkg.url ?? '').trim().replace(/\/+$/, '');
  const paths = Array.isArray(pkg.paths)
    ? pkg.paths.map((p) => String(p).trim().replace(/^\/+|\/+$/g, '')).filter(Boolean).sort()
    : [];
  return `${url}|${paths.join(',')}`;
}

function packageLabel(pkg: { url?: unknown; paths?: unknown }): string {
  const paths = Array.isArray(pkg.paths)
    ? pkg.paths.map((p) => String(p).trim().replace(/^\/+|\/+$/g, '')).filter(Boolean)
    : [];
  if (paths.length > 0) {
    return paths[0].split('/').filter(Boolean).pop() ?? paths[0];
  }
  const url = String(pkg.url ?? '').trim().replace(/\/+$/, '').replace(/\.git$/, '');
  return url.split(/[/:]/).filter(Boolean).pop() ?? String(pkg.url ?? '');
}

/**
 * Engine-aware visual picker for an Agent's `packages` (Plugins) field:
 * checkbox cards from Connections → Plugins (auto-adapting compatible formats
 * for Codex), reusable plugins from other Agents, structured inline custom add,
 * and a collapsible JSON escape hatch.
 */
export function AgentPackagesField({
  id,
  value,
  onChange,
  onInvalid,
  disabled,
  invalid,
  personalPlugins,
  peerPackages = [],
  supportedKinds = [],
}: {
  id: string;
  value: unknown;
  onChange: (next: unknown) => void;
  onInvalid: (bad: boolean) => void;
  disabled: boolean;
  invalid?: boolean;
  personalPlugins: UserPlugin[];
  peerPackages?: Record<string, unknown>[];
  supportedKinds?: EnginePackageKind[];
}) {
  const { t } = useTranslation();
  const supportedNames = useMemo(
    () => supportedKinds.map((k) => k.name),
    [supportedKinds],
  );
  const [adding, setAdding] = useState(false);
  const [customKind, setCustomKind] = useState(supportedNames[0] ?? 'claude-plugin');
  const [customUrl, setCustomUrl] = useState('');
  const [customBranch, setCustomBranch] = useState('main');
  const [customPaths, setCustomPaths] = useState('');
  const [addError, setAddError] = useState('');
  const [jsonOpen, setJsonOpen] = useState(false);

  const effectiveCustomKind = supportedNames.includes(customKind)
    ? customKind
    : (supportedNames[0] ?? customKind);

  const items: Record<string, unknown>[] = useMemo(
    () =>
      Array.isArray(value)
        ? (value.filter((item) => item && typeof item === 'object') as Record<string, unknown>[])
        : [],
    [value],
  );

  const attachedKeys = useMemo(
    () => new Set(items.map((item) => packageKey(item))),
    [items],
  );

  const personalKeys = useMemo(
    () => new Set(personalPlugins.map((p) => packageKey(p))),
    [personalPlugins],
  );

  const reusablePeerPackages = useMemo(() => {
    const out: Array<{ pkg: Record<string, unknown>; targetKind: string; adapted: boolean }> = [];
    const seen = new Set<string>();
    for (const pkg of peerPackages) {
      const k = packageKey(pkg);
      if (personalKeys.has(k) || seen.has(k)) continue;
      const compat = resolveCompatiblePackageKind(String(pkg.kind ?? ''), supportedNames);
      if (!compat) continue;
      seen.add(k);
      out.push({ pkg, ...compat });
    }
    return out;
  }, [peerPackages, personalKeys, supportedNames]);

  const peerKeys = useMemo(
    () => new Set(reusablePeerPackages.map((entry) => packageKey(entry.pkg))),
    [reusablePeerPackages],
  );

  const customItems = useMemo(
    () =>
      items.filter((item) => {
        const k = packageKey(item);
        return !personalKeys.has(k) && !peerKeys.has(k);
      }),
    [items, personalKeys, peerKeys],
  );

  const togglePackage = (
    pkg: { url: string; protocol?: string; branch?: string | null; depth?: number | null; paths?: string[] },
    targetKind: string,
    checked: boolean,
  ) => {
    const key = packageKey(pkg);
    if (checked) {
      if (attachedKeys.has(key)) return;
      const entry: Record<string, unknown> = {
        kind: targetKind,
        url: pkg.url,
        protocol: pkg.protocol ?? (pkg.url.startsWith('https://') ? 'https' : 'ssh'),
      };
      if (pkg.branch) entry.branch = pkg.branch;
      if (pkg.depth) entry.depth = pkg.depth;
      if (pkg.paths && pkg.paths.length > 0) entry.paths = pkg.paths;
      onChange([...items, entry]);
    } else {
      onChange(items.filter((item) => packageKey(item) !== key));
    }
  };

  const removeItem = (target: Record<string, unknown>) => {
    const key = packageKey(target);
    onChange(items.filter((item) => packageKey(item) !== key));
  };

  const handleAddCustom = () => {
    const url = customUrl.trim();
    if (!url) {
      setAddError(t('manage:agent_extensions.plugin_err_url'));
      return;
    }
    const paths = customPaths
      .split(/[\n,]/)
      .map((p) => p.trim().replace(/^\/+|\/+$/g, ''))
      .filter(Boolean);
    const entry: Record<string, unknown> = {
      kind: effectiveCustomKind,
      url,
      protocol: url.startsWith('https://') ? 'https' : 'ssh',
      depth: 1,
    };
    if (customBranch.trim()) entry.branch = customBranch.trim();
    if (paths.length > 0) entry.paths = paths;
    const key = packageKey(entry);
    if (attachedKeys.has(key)) {
      setAddError(t('manage:agent_extensions.plugin_err_exists'));
      return;
    }
    setAddError('');
    onChange([...items, entry]);
    setCustomUrl('');
    setCustomBranch('main');
    setCustomPaths('');
    setAdding(false);
  };

  return (
    <div id={id} className="flex min-w-0 flex-col gap-3" data-testid="agent-packages-picker">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-medium text-muted-foreground">
          {t('manage:agent_extensions.plugins_from_library')}
        </span>
        <ConnectionsShortcut tab="plugins" label={t('manage:agent_extensions.manage_plugins_in_connections')} />
      </div>

      {supportedNames.length === 0 ? (
        <div
          className="rounded-lg border border-dashed border-border bg-muted/20 px-3 py-2.5 text-xs text-muted-foreground"
          data-testid="agent-packages-unsupported"
        >
          {t('manage:agent_extensions.plugins_engine_unsupported')}
        </div>
      ) : (
        <>
          {personalPlugins.length > 0 ? (
            <ul className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2" data-testid="agent-packages-personal-list">
              {personalPlugins.map((plugin) => {
                const key = packageKey(plugin);
                const checked = attachedKeys.has(key);
                const compat = resolveCompatiblePackageKind(plugin.kind, supportedNames);
                const isDisabled = disabled || (!compat && !checked);
                const checkboxId = `${id}-personal-${plugin.plugin_id}`;
                return (
                  <li key={plugin.plugin_id}>
                    <label
                      htmlFor={checkboxId}
                      className={cn(
                        'flex h-full items-start gap-3 rounded-lg border p-3 transition-colors',
                        checked ? 'border-primary bg-primary/5' : 'border-border bg-card hover:bg-muted/40',
                        isDisabled ? 'cursor-not-allowed opacity-60' : 'cursor-pointer',
                      )}
                    >
                      <Checkbox
                        id={checkboxId}
                        checked={checked}
                        disabled={isDisabled}
                        onCheckedChange={(state) =>
                          togglePackage(plugin, compat?.targetKind ?? plugin.kind, state === true)
                        }
                        className="mt-0.5"
                      />
                      <div className="min-w-0 flex-1 space-y-1">
                        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                          <span className="t-mono truncate text-xs font-medium text-foreground">
                            {plugin.name}
                          </span>
                          <Badge variant="secondary" className="t-mono text-[11px]">
                            {plugin.kind}
                          </Badge>
                          {compat?.adapted && (
                            <Badge variant="outline" className="t-mono text-[11px]">
                              → {compat.targetKind}
                            </Badge>
                          )}
                          {!compat && (
                            <Badge variant="outline" className="text-[11px] text-muted-foreground">
                              {t('manage:agent_extensions.plugin_incompatible')}
                            </Badge>
                          )}
                        </div>
                        <p className="t-mono truncate text-[11px] text-muted-foreground" title={plugin.url}>
                          {plugin.url}
                        </p>
                        {plugin.paths.length > 0 && (
                          <p className="t-mono truncate text-[11px] text-muted-foreground">
                            {plugin.paths.join(', ')}
                          </p>
                        )}
                      </div>
                    </label>
                  </li>
                );
              })}
            </ul>
          ) : reusablePeerPackages.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border bg-muted/20 px-3 py-2.5 text-xs text-muted-foreground">
              {t('manage:agent_extensions.plugins_empty_personal')}
            </div>
          ) : null}

          {reusablePeerPackages.length > 0 && (
            <div className="flex flex-col gap-1.5" data-testid="agent-packages-peer-list">
              <span className="text-xs font-medium text-muted-foreground">
                {t('manage:agent_extensions.plugins_from_agents')}
              </span>
              <ul className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2">
                {reusablePeerPackages.map(({ pkg, targetKind, adapted }, index) => {
                  const key = packageKey(pkg);
                  const checked = attachedKeys.has(key);
                  const checkboxId = `${id}-peer-${index}`;
                  const paths = Array.isArray(pkg.paths)
                    ? pkg.paths.map((p) => String(p).trim()).filter(Boolean)
                    : [];
                  return (
                    <li key={key}>
                      <label
                        htmlFor={checkboxId}
                        className={cn(
                          'flex h-full cursor-pointer items-start gap-3 rounded-lg border p-2.5 transition-colors',
                          checked ? 'border-primary bg-primary/5' : 'border-border bg-card hover:bg-muted/40',
                          disabled && 'cursor-not-allowed opacity-60',
                        )}
                      >
                        <Checkbox
                          id={checkboxId}
                          checked={checked}
                          disabled={disabled}
                          onCheckedChange={(state) =>
                            togglePackage(
                              {
                                url: String(pkg.url ?? ''),
                                protocol: typeof pkg.protocol === 'string' ? pkg.protocol : undefined,
                                branch: typeof pkg.branch === 'string' ? pkg.branch : undefined,
                                depth: typeof pkg.depth === 'number' ? pkg.depth : 1,
                                paths,
                              },
                              targetKind,
                              state === true,
                            )
                          }
                          className="mt-0.5"
                        />
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="t-mono truncate text-xs font-medium text-foreground">
                              {packageLabel(pkg)}
                            </span>
                            <Badge variant="secondary" className="t-mono text-[11px]">
                              {adapted ? `${String(pkg.kind)} → ${targetKind}` : targetKind}
                            </Badge>
                          </div>
                          <p className="t-mono truncate text-[11px] text-muted-foreground">
                            {String(pkg.url ?? '')}
                          </p>
                        </div>
                      </label>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          {customItems.length > 0 && (
            <div className="flex flex-col gap-1.5" data-testid="agent-packages-custom-list">
              <span className="text-xs font-medium text-muted-foreground">
                {t('manage:agent_extensions.plugins_custom_attached')}
              </span>
              <ul className="divide-y rounded-lg border border-border bg-card">
                {customItems.map((item, idx) => {
                  const label = packageLabel(item);
                  const paths = Array.isArray(item.paths)
                    ? item.paths.map((p) => String(p)).filter(Boolean)
                    : [];
                  return (
                    <li key={`${packageKey(item)}-${idx}`} className="flex min-w-0 items-center gap-2.5 px-3 py-2">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="t-mono truncate text-xs font-medium text-foreground">
                            {label}
                          </span>
                          <Badge variant="secondary" className="t-mono text-[11px]">
                            {String(item.kind ?? '')}
                          </Badge>
                        </div>
                        <p className="t-mono truncate text-[11px] text-muted-foreground">
                          {String(item.url ?? '')}
                          {paths.length > 0 ? ` · ${paths.join(', ')}` : ''}
                        </p>
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-7 shrink-0 text-muted-foreground hover:text-destructive"
                        disabled={disabled}
                        aria-label={t('manage:agent_extensions.remove_item', { name: label })}
                        onClick={() => removeItem(item)}
                      >
                        <Trash2 className="size-3.5" aria-hidden />
                      </Button>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}

          {adding ? (
            <div className="flex flex-col gap-2.5 rounded-lg border border-border bg-muted/20 p-3" data-testid="agent-packages-add-form">
              {supportedKinds.length > 1 && (
                <Select
                  value={effectiveCustomKind}
                  onValueChange={(v) => v && setCustomKind(v)}
                  disabled={disabled}
                >
                  <SelectTrigger className="h-8 text-xs" aria-label={t('manage:agent_extensions.plugin_kind_label')}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {supportedKinds.map((k) => (
                      <SelectItem key={k.name} value={k.name}>
                        {k.name} ({k.label})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )}
              <Input
                value={customUrl}
                onChange={(e) => setCustomUrl(e.target.value)}
                placeholder={t('manage:agent_extensions.plugin_url_placeholder')}
                aria-label={t('manage:agent_extensions.plugin_url_label')}
                disabled={disabled}
                className="h-8 font-mono text-xs"
              />
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <Input
                  value={customBranch}
                  onChange={(e) => setCustomBranch(e.target.value)}
                  placeholder={t('manage:agent_extensions.plugin_branch_placeholder')}
                  aria-label={t('manage:agent_extensions.plugin_branch_label')}
                  disabled={disabled}
                  className="h-8 font-mono text-xs"
                />
                <Input
                  value={customPaths}
                  onChange={(e) => setCustomPaths(e.target.value)}
                  placeholder={t('manage:agent_extensions.plugin_paths_placeholder')}
                  aria-label={t('manage:agent_extensions.plugin_paths_label')}
                  disabled={disabled}
                  className="h-8 font-mono text-xs"
                />
              </div>
              {addError && <ErrorNote>{addError}</ErrorNote>}
              <div className="flex items-center gap-2">
                <Button type="button" size="sm" className="h-7 text-xs" disabled={disabled} onClick={handleAddCustom}>
                  {t('manage:agent_extensions.add_confirm')}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  className="h-7 text-xs"
                  onClick={() => {
                    setAdding(false);
                    setAddError('');
                  }}
                >
                  {t('common:cancel')}
                </Button>
              </div>
            </div>
          ) : (
            <div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 text-xs"
                disabled={disabled}
                onClick={() => setAdding(true)}
                data-testid="agent-packages-add-toggle"
              >
                <Plus className="size-3.5" aria-hidden />
                {t('manage:agent_extensions.plugin_add_custom')}
              </Button>
            </div>
          )}
        </>
      )}

      <Collapsible open={jsonOpen || Boolean(invalid)} onOpenChange={setJsonOpen}>
        <CollapsibleTrigger
          render={(props) => (
            <button
              {...props}
              type="button"
              className={cn(
                'flex cursor-pointer items-center gap-1 border-none bg-transparent p-0 text-xs text-muted-foreground hover:text-foreground',
                props.className,
              )}
              data-testid="agent-packages-json-toggle"
            />
          )}
        >
          <ChevronRightIcon className={cn('size-3.5 transition-transform', (jsonOpen || invalid) && 'rotate-90')} />
          <Code2 className="size-3.5" aria-hidden />
          {t('manage:agent_extensions.advanced_json')}
        </CollapsibleTrigger>
        <CollapsibleContent className="pt-2">
          <ConsoleJsonField
            id={`${id}-json`}
            value={items}
            rows={6}
            placeholder='[{"kind": "claude-plugin", "url": "https://github.com/anthropics/claude-plugins-official.git", "protocol": "https", "branch": "main", "depth": 1, "paths": ["plugins/frontend-design"]}]'
            onChange={(next) => onChange(Array.isArray(next) ? next : [])}
            onValidityChange={(ok) => onInvalid(!ok)}
            disabled={disabled}
          />
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}
