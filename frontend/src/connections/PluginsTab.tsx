import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { Blocks, LoaderCircle, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react';

import {
  createMyPlugin,
  deleteMyPlugin,
  listAgents,
  listMyPlugins,
  updateMyPlugin,
} from '@/api';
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
import type { AgentConfig, UserPlugin } from '@/types';
import { useOptionalSettings } from '@/settings';
import { isFeatureUnavailableError } from './helpers';

const PLUGIN_KIND_OPTIONS = [
  { value: 'claude-plugin', label: 'claude-plugin', compat: 'Claude Code · Codex' },
  { value: 'codex-plugin', label: 'codex-plugin', compat: 'Codex' },
  { value: 'agent-plugin', label: 'agent-plugin', compat: 'Codex · Hermes' },
  { value: 'hermes-plugin', label: 'hermes-plugin', compat: 'Hermes' },
] as const;

function compatHintForKind(kind: string): string {
  const found = PLUGIN_KIND_OPTIONS.find((item) => item.value === kind);
  return found ? found.compat : kind;
}

function agentLabel(agent: AgentConfig): string {
  const meta = agent.display_meta;
  const display = meta && typeof meta.display_name === 'string' ? meta.display_name.trim() : '';
  return display || agent.name || agent.agent_id;
}

function parsePathsInput(raw: string): string[] {
  return raw
    .split(/[\n,]/)
    .map((p) => p.trim().replace(/^\/+|\/+$/g, ''))
    .filter(Boolean);
}

type MountedPluginRow = {
  key: string;
  name: string;
  kind: string;
  url: string;
  branch: string;
  paths: string[];
  mountedOn: Array<{ id: string; name: string }>;
};

function derivePackageLabel(url: string, paths: string[]): string {
  if (paths.length > 0) {
    return paths[0].split('/').filter(Boolean).pop() ?? paths[0];
  }
  const clean = url.replace(/\/+$/, '').replace(/\.git$/, '');
  return clean.split(/[/:]/).filter(Boolean).pop() ?? url;
}

export function PluginsTab() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const settings = useOptionalSettings();

  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingPlugin, setEditingPlugin] = useState<UserPlugin | null>(null);
  const [formKind, setFormKind] = useState('claude-plugin');
  const [formUrl, setFormUrl] = useState('');
  const [formBranch, setFormBranch] = useState('main');
  const [formPaths, setFormPaths] = useState('');
  const [formName, setFormName] = useState('');
  const [formDescription, setFormDescription] = useState('');
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<UserPlugin | null>(null);
  const [deleting, setDeleting] = useState(false);

  const myPluginsQuery = useQuery({
    queryKey: ['connections', 'my-plugins'],
    staleTime: 30_000,
    queryFn: async () => {
      try {
        return { items: await listMyPlugins(), unavailable: false, error: '' };
      } catch (failure) {
        if (isFeatureUnavailableError(failure)) {
          return { items: [] as UserPlugin[], unavailable: true, error: '' };
        }
        return { items: [] as UserPlugin[], unavailable: false, error: (failure as Error).message };
      }
    },
  });

  const mountedQuery = useQuery({
    queryKey: ['connections', 'mounted-plugins'],
    staleTime: 30_000,
    queryFn: async () => {
      const agents = await listAgents();
      const map = new Map<string, MountedPluginRow>();
      for (const agent of agents) {
        const pkgs = Array.isArray(agent.packages) ? agent.packages : [];
        for (const raw of pkgs) {
          if (!raw || typeof raw !== 'object') continue;
          const pkg = raw as Record<string, unknown>;
          const kind = String(pkg.kind ?? '').trim();
          const url = String(pkg.url ?? '').trim();
          if (!kind || !url) continue;
          const branch = String(pkg.branch ?? '').trim();
          const paths = Array.isArray(pkg.paths)
            ? pkg.paths.map((p) => String(p).trim()).filter(Boolean)
            : [];
          const key = `${kind}|${url}|${paths.slice().sort().join(',')}`;
          const target = { id: agent.agent_id, name: agentLabel(agent) };
          const existing = map.get(key);
          if (existing) {
            if (!existing.mountedOn.some((m) => m.id === target.id)) {
              existing.mountedOn.push(target);
            }
          } else {
            map.set(key, {
              key,
              name: derivePackageLabel(url, paths),
              kind,
              url,
              branch,
              paths,
              mountedOn: [target],
            });
          }
        }
      }
      return [...map.values()].sort((a, b) => a.name.localeCompare(b.name));
    },
  });

  const openAddDialog = () => {
    setEditingPlugin(null);
    setFormKind('claude-plugin');
    setFormUrl('');
    setFormBranch('main');
    setFormPaths('');
    setFormName('');
    setFormDescription('');
    setFormError('');
    setDialogOpen(true);
  };

  const openEditDialog = (plugin: UserPlugin) => {
    setEditingPlugin(plugin);
    setFormKind(plugin.kind);
    setFormUrl(plugin.url);
    setFormBranch(plugin.branch ?? '');
    setFormPaths((plugin.paths ?? []).join(', '));
    setFormName(plugin.name);
    setFormDescription(plugin.description ?? '');
    setFormError('');
    setDialogOpen(true);
  };

  const savePlugin = async (event: React.FormEvent) => {
    event.preventDefault();
    const url = formUrl.trim();
    if (!url) {
      setFormError(t('misc:connections.plugins.personal_err_url'));
      return;
    }
    const protocol: 'https' | 'ssh' = url.startsWith('https://') ? 'https' : 'ssh';
    const paths = parsePathsInput(formPaths);
    setSaving(true);
    setFormError('');
    try {
      if (editingPlugin) {
        await updateMyPlugin(editingPlugin.plugin_id, {
          kind: formKind,
          url,
          protocol,
          branch: formBranch.trim() || null,
          paths,
          name: formName.trim() || null,
          description: formDescription.trim() || null,
        });
      } else {
        await createMyPlugin({
          kind: formKind,
          url,
          protocol,
          branch: formBranch.trim() || null,
          depth: 1,
          paths,
          name: formName.trim() || null,
          description: formDescription.trim() || null,
        });
      }
      setDialogOpen(false);
      await qc.invalidateQueries({ queryKey: ['connections', 'my-plugins'] });
    } catch (failure) {
      setFormError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    setDeleting(true);
    try {
      await deleteMyPlugin(deleteTarget.plugin_id);
      setDeleteTarget(null);
      await qc.invalidateQueries({ queryKey: ['connections', 'my-plugins'] });
    } finally {
      setDeleting(false);
    }
  };

  const myPlugins = myPluginsQuery.data?.items ?? [];
  const myPluginsUnavailable = myPluginsQuery.data?.unavailable ?? false;
  const myPluginsError = myPluginsQuery.data?.error || '';
  const myPluginsLoading = myPluginsQuery.isFetching;
  const mounted = mountedQuery.data ?? [];

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="connections-tab-plugins">
      <Card data-testid="personal-plugins-card">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.plugins.personal_title')}</CardTitle>
            <CardDescription className="break-words">
              {t('misc:connections.plugins.personal_intro')}
            </CardDescription>
          </div>
          {!myPluginsUnavailable && (
            <CardAction className="shrink-0">
              <Button
                type="button"
                size="sm"
                className="h-9 gap-1.5 sm:h-8"
                onClick={openAddDialog}
                data-testid="add-personal-plugin-button"
              >
                <Plus className="size-4" aria-hidden />
                {t('misc:connections.plugins.personal_add')}
              </Button>
            </CardAction>
          )}
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {myPluginsError && <ErrorNote>{myPluginsError}</ErrorNote>}
          {myPluginsLoading && !myPluginsQuery.data ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : myPluginsUnavailable ? (
            <p className="t-copy-sm text-muted-foreground">
              {t('misc:connections.plugins.personal_unavailable_hint')}
            </p>
          ) : myPlugins.length === 0 ? (
            <Empty className="border border-dashed py-6" data-testid="personal-plugins-empty">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <Blocks aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.plugins.personal_empty_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.plugins.personal_empty_hint')}</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button type="button" size="sm" onClick={openAddDialog}>
                  <Plus className="size-4" aria-hidden />
                  {t('misc:connections.plugins.personal_add')}
                </Button>
              </EmptyContent>
            </Empty>
          ) : (
            <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2" data-testid="personal-plugins-list">
              {myPlugins.map((plugin) => (
                <li
                  key={plugin.plugin_id}
                  data-testid="personal-plugin-item"
                  className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-card p-3.5"
                >
                  <div className="flex min-w-0 items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <span className="t-mono block truncate text-sm font-medium text-foreground">
                        {plugin.name}
                      </span>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="secondary" className="t-mono text-[11px]">
                          {plugin.kind}
                        </Badge>
                        <Badge variant="outline" className="text-[11px]">
                          {compatHintForKind(plugin.kind)}
                        </Badge>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-7"
                        aria-label={t('misc:connections.plugins.personal_edit_aria', { name: plugin.name })}
                        onClick={() => openEditDialog(plugin)}
                      >
                        <Pencil className="size-3.5" aria-hidden />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-7 text-muted-foreground hover:text-destructive"
                        aria-label={t('misc:connections.plugins.personal_delete_aria', { name: plugin.name })}
                        onClick={() => setDeleteTarget(plugin)}
                      >
                        <Trash2 className="size-3.5" aria-hidden />
                      </Button>
                    </div>
                  </div>
                  <p className="t-mono truncate text-xs text-muted-foreground" title={plugin.url}>
                    {plugin.url}
                    {plugin.branch ? ` @ ${plugin.branch}` : ''}
                  </p>
                  {plugin.paths.length > 0 && (
                    <p className="t-mono truncate text-[11px] text-muted-foreground">
                      {plugin.paths.join(', ')}
                    </p>
                  )}
                  {plugin.description && (
                    <p className="t-copy-sm break-words text-xs text-muted-foreground">
                      {plugin.description}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.plugins.mounted_title')}</CardTitle>
            <CardDescription className="break-words">
              {t('misc:connections.plugins.mounted_intro')}
            </CardDescription>
          </div>
          <CardAction className="shrink-0">
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-10 sm:size-8"
              aria-label={t('common:refresh')}
              disabled={mountedQuery.isFetching}
              onClick={() => void mountedQuery.refetch()}
            >
              <RefreshCw className={mountedQuery.isFetching ? 'size-4 animate-spin' : 'size-4'} aria-hidden />
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent>
          {mounted.length === 0 ? (
            <Empty className="border border-dashed py-6" data-testid="mounted-plugins-empty">
              <EmptyHeader>
                <EmptyTitle>{t('misc:connections.plugins.mounted_empty')}</EmptyTitle>
              </EmptyHeader>
              <EmptyContent>
                <Link
                  to="/manage/agents"
                  onClick={() => settings?.closeSettings()}
                  className="inline-flex h-8 items-center justify-center rounded-lg border border-border bg-background px-3 text-xs font-medium hover:bg-muted"
                >
                  {t('misc:connections.open_agents')}
                </Link>
              </EmptyContent>
            </Empty>
          ) : (
            <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2" data-testid="mounted-plugins-list">
              {mounted.map((row) => (
                <li
                  key={row.key}
                  className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-card p-3.5"
                >
                  <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                    <span className="t-mono truncate text-sm font-medium">{row.name}</span>
                    <Badge variant="secondary" className="t-mono text-[11px]">
                      {row.kind}
                    </Badge>
                  </div>
                  <p className="t-mono truncate text-xs text-muted-foreground" title={row.url}>
                    {row.url}
                    {row.branch ? ` @ ${row.branch}` : ''}
                  </p>
                  {row.paths.length > 0 && (
                    <p className="t-mono truncate text-[11px] text-muted-foreground">
                      {row.paths.join(', ')}
                    </p>
                  )}
                  <div className="flex flex-wrap gap-1.5 pt-0.5">
                    {row.mountedOn.map((target) => (
                      <Link
                        key={target.id}
                        to={`/manage/agents/${target.id}`}
                        onClick={() => settings?.closeSettings()}
                        className="inline-flex max-w-full items-center truncate rounded-md border border-border px-2 py-0.5 text-xs text-foreground hover:bg-muted"
                      >
                        {target.name}
                      </Link>
                    ))}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg" data-testid="personal-plugin-dialog">
          <DialogHeader>
            <DialogTitle>
              {t(editingPlugin ? 'misc:connections.plugins.personal_edit_dialog_title' : 'misc:connections.plugins.personal_add_dialog_title')}
            </DialogTitle>
            <DialogDescription>
              {t('misc:connections.plugins.personal_dialog_desc')}
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={(e) => void savePlugin(e)} className="flex flex-col gap-4">
            <Field>
              <FieldLabel htmlFor="personal-plugin-kind">
                {t('misc:connections.plugins.personal_field_kind')}
              </FieldLabel>
              <Select value={formKind} onValueChange={(v) => v && setFormKind(v)}>
                <SelectTrigger id="personal-plugin-kind">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {PLUGIN_KIND_OPTIONS.map((opt) => (
                    <SelectItem key={opt.value} value={opt.value}>
                      {opt.label} ({opt.compat})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <FieldDescription>
                {t('misc:connections.plugins.personal_field_kind_hint')}
              </FieldDescription>
            </Field>
            <Field>
              <FieldLabel htmlFor="personal-plugin-url">
                {t('misc:connections.plugins.personal_field_url')}
              </FieldLabel>
              <Input
                id="personal-plugin-url"
                value={formUrl}
                onChange={(e) => setFormUrl(e.target.value)}
                placeholder="https://github.com/anthropics/claude-plugins-official.git"
                className="font-mono text-xs"
                required
              />
            </Field>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="personal-plugin-branch">
                  {t('misc:connections.plugins.personal_field_branch')}
                </FieldLabel>
                <Input
                  id="personal-plugin-branch"
                  value={formBranch}
                  onChange={(e) => setFormBranch(e.target.value)}
                  placeholder="main"
                  className="font-mono text-xs"
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="personal-plugin-paths">
                  {t('misc:connections.plugins.personal_field_paths')}
                </FieldLabel>
                <Input
                  id="personal-plugin-paths"
                  value={formPaths}
                  onChange={(e) => setFormPaths(e.target.value)}
                  placeholder="plugins/frontend-design"
                  className="font-mono text-xs"
                />
              </Field>
            </div>
            <Field>
              <FieldLabel htmlFor="personal-plugin-name">
                {t('misc:connections.plugins.personal_field_name')}
              </FieldLabel>
              <Input
                id="personal-plugin-name"
                value={formName}
                onChange={(e) => setFormName(e.target.value)}
                placeholder={t('misc:connections.plugins.personal_field_name_placeholder')}
                className="font-mono text-xs"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="personal-plugin-desc">
                {t('misc:connections.plugins.personal_field_description')}
              </FieldLabel>
              <Input
                id="personal-plugin-desc"
                value={formDescription}
                onChange={(e) => setFormDescription(e.target.value)}
                placeholder={t('misc:connections.plugins.personal_field_description_placeholder')}
              />
            </Field>
            {formError && <FieldError>{formError}</FieldError>}
            <DialogFooter>
              <DialogClose render={<Button type="button" variant="outline" disabled={saving} />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={saving}>
                {saving && <LoaderCircle className="size-4 animate-spin" aria-hidden />}
                {t(editingPlugin ? 'misc:connections.plugins.personal_save_edit' : 'misc:connections.plugins.personal_save_new')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <AlertDialog open={Boolean(deleteTarget)} onOpenChange={(open) => !open && setDeleteTarget(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t('misc:connections.plugins.personal_delete_title', { name: deleteTarget?.name ?? '' })}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.plugins.personal_delete_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction disabled={deleting} onClick={() => void confirmDelete()}>
              {t('misc:connections.plugins.personal_delete')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
