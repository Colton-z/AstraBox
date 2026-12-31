import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { BookOpenText, LoaderCircle, Pencil, Plus, RefreshCw, Search, Trash2 } from 'lucide-react';

import {
  createMySkill,
  deleteMySkill,
  getAgentExtensions,
  getExtensionProvider,
  listAgents,
  listMySkills,
  updateMySkill,
} from '@/api';
import { getAssistantExtensions, listAssistants } from '@/assistant/api';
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
import { buildSkillDescriptor, parseSkillDescriptorParts } from '@/manage/AgentExtensionsPicker';
import type { AgentConfig, UserSkill } from '@/types';
import { useOptionalSettings } from '@/settings';
import { isFeatureUnavailableError, isInternalBrandName, parseSkillDisplay } from './helpers';

const MAX_CATALOG_FANOUT = 8;

type MountedRef = {
  kind: 'agent' | 'assistant';
  id: string;
  name: string;
};

type SkillRow = {
  key: string;
  name: string;
  description: string | null;
  version: string | null;
  source: 'catalog' | 'custom';
  mountedOn: MountedRef[];
};

type FilterMode = 'all' | 'attached' | 'available';

function agentLabel(agent: AgentConfig): string {
  const meta = agent.display_meta;
  const display = meta && typeof meta.display_name === 'string' ? meta.display_name.trim() : '';
  return display || agent.name || agent.agent_id;
}

export function SkillsTab() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const settings = useOptionalSettings();
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState<FilterMode>('all');

  // Personal reusable Git Skills library (/api/v1/me/skills)
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingSkill, setEditingSkill] = useState<UserSkill | null>(null);
  const [formRepo, setFormRepo] = useState('');
  const [formRef, setFormRef] = useState('');
  const [formPath, setFormPath] = useState('');
  const [formName, setFormName] = useState('');
  const [formDescription, setFormDescription] = useState('');
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<UserSkill | null>(null);
  const [deleting, setDeleting] = useState(false);

  const mySkillsQuery = useQuery({
    queryKey: ['connections', 'my-skills'],
    staleTime: 30_000,
    queryFn: async () => {
      try {
        return { items: await listMySkills(), unavailable: false, error: '' };
      } catch (failure) {
        if (isFeatureUnavailableError(failure)) {
          return { items: [] as UserSkill[], unavailable: true, error: '' };
        }
        return { items: [] as UserSkill[], unavailable: false, error: (failure as Error).message };
      }
    },
  });

  const openAddDialog = () => {
    setEditingSkill(null);
    setFormRepo('');
    setFormRef('');
    setFormPath('');
    setFormName('');
    setFormDescription('');
    setFormError('');
    setDialogOpen(true);
  };

  const openEditDialog = (skill: UserSkill) => {
    const parts = parseSkillDescriptorParts(skill.source);
    setEditingSkill(skill);
    setFormRepo(parts.repo);
    setFormRef(parts.ref);
    setFormPath(parts.path);
    setFormName(skill.name);
    setFormDescription(skill.description ?? '');
    setFormError('');
    setDialogOpen(true);
  };

  const saveSkill = async (event: React.FormEvent) => {
    event.preventDefault();
    const source = buildSkillDescriptor(formRepo, formRef, formPath);
    if (!source) {
      setFormError(t('misc:connections.skills.personal_err_source'));
      return;
    }
    setSaving(true);
    setFormError('');
    try {
      if (editingSkill) {
        await updateMySkill(editingSkill.skill_id, {
          source,
          name: formName.trim() || null,
          description: formDescription.trim() || null,
        });
      } else {
        await createMySkill({
          source,
          name: formName.trim() || null,
          description: formDescription.trim() || null,
        });
      }
      setDialogOpen(false);
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['connections', 'my-skills'] }),
        qc.invalidateQueries({ queryKey: ['connections', 'skills'] }),
      ]);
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
      await deleteMySkill(deleteTarget.skill_id);
      setDeleteTarget(null);
      await Promise.all([
        qc.invalidateQueries({ queryKey: ['connections', 'my-skills'] }),
        qc.invalidateQueries({ queryKey: ['connections', 'skills'] }),
      ]);
    } finally {
      setDeleting(false);
    }
  };

  const skillsQuery = useQuery({
    queryKey: ['connections', 'skills'],
    staleTime: 30_000,
    queryFn: async () => {
      const [agentsResult, assistantsResult, providerResult] = await Promise.allSettled([
        listAgents(),
        listAssistants(),
        getExtensionProvider(),
      ]);

      const provider = providerResult.status === 'fulfilled' ? providerResult.value : null;
      const catalogLabel = provider
        ? (isInternalBrandName(provider.display_name) ? t('misc:connections.catalog_neutral') : provider.display_name)
        : null;

      const map = new Map<string, SkillRow>();
      const upsert = (
        key: string,
        incoming: Omit<SkillRow, 'key' | 'mountedOn'>,
        mount?: MountedRef,
      ) => {
        const existing = map.get(key);
        if (!existing) {
          map.set(key, {
            key,
            ...incoming,
            mountedOn: mount ? [mount] : [],
          });
          return;
        }
        if (!existing.description && incoming.description) {
          existing.description = incoming.description;
        }
        if (mount && !existing.mountedOn.some((m) => m.kind === mount.kind && m.id === mount.id)) {
          existing.mountedOn.push(mount);
        }
      };

      let deniedCount = 0;
      let errMessage = '';
      if (agentsResult.status === 'fulfilled') {
        const agents = agentsResult.value;
        for (const agent of agents) {
          const ref: MountedRef = { kind: 'agent', id: agent.agent_id, name: agentLabel(agent) };
          for (const raw of agent.skills ?? []) {
            const parsed = parseSkillDisplay(raw);
            upsert(`custom:${parsed.id}`, {
              name: parsed.name,
              description: null,
              version: parsed.version,
              source: 'custom',
            }, ref);
          }
        }
        if (provider) {
          const manageable = agents.filter((item) => item.can_manage).slice(0, MAX_CATALOG_FANOUT);
          const results = await Promise.allSettled(
            manageable.map(async (agent) => ({
              agent,
              catalog: await getAgentExtensions(agent.agent_id),
            })),
          );
          for (const entry of results) {
            if (entry.status !== 'fulfilled') continue;
            const { agent, catalog } = entry.value;
            const selected = new Set(catalog.selected_skill_ids);
            const ref: MountedRef = { kind: 'agent', id: agent.agent_id, name: agentLabel(agent) };
            for (const item of catalog.skills) {
              upsert(
                `catalog:${item.id}`,
                {
                  name: item.name,
                  description: item.description ?? null,
                  version: null,
                  source: 'catalog',
                },
                selected.has(item.id) ? ref : undefined,
              );
            }
          }
        }
      } else if (isFeatureUnavailableError(agentsResult.reason)) {
        deniedCount += 1;
      } else {
        errMessage = (agentsResult.reason as Error).message;
      }

      if (assistantsResult.status === 'fulfilled') {
        const assistants = assistantsResult.value;
        for (const assistant of assistants) {
          const ref: MountedRef = {
            kind: 'assistant',
            id: assistant.assistant_id,
            name: assistant.display_name || assistant.assistant_id,
          };
          for (const raw of assistant.skills ?? []) {
            const parsed = parseSkillDisplay(raw);
            upsert(`custom:${parsed.id}`, {
              name: parsed.name,
              description: null,
              version: parsed.version,
              source: 'custom',
            }, ref);
          }
        }
        if (provider) {
          const results = await Promise.allSettled(
            assistants.slice(0, MAX_CATALOG_FANOUT).map(async (assistant) => ({
              assistant,
              catalog: await getAssistantExtensions(assistant.assistant_id),
            })),
          );
          for (const entry of results) {
            if (entry.status !== 'fulfilled') continue;
            const { assistant, catalog } = entry.value;
            const selected = new Set(catalog.selected_skill_ids);
            const ref: MountedRef = {
              kind: 'assistant',
              id: assistant.assistant_id,
              name: assistant.display_name || assistant.assistant_id,
            };
            for (const item of catalog.skills) {
              upsert(
                `catalog:${item.id}`,
                {
                  name: item.name,
                  description: item.description ?? null,
                  version: null,
                  source: 'catalog',
                },
                selected.has(item.id) ? ref : undefined,
              );
            }
          }
        }
      } else if (isFeatureUnavailableError(assistantsResult.reason)) {
        deniedCount += 1;
      }

      const skills = [...map.values()].sort((a, b) => {
        const attachDiff = Number(b.mountedOn.length > 0) - Number(a.mountedOn.length > 0);
        if (attachDiff !== 0) return attachDiff;
        return a.name.localeCompare(b.name);
      });
      return {
        skills,
        catalogLabel,
        unavailable: deniedCount === 2 && !provider,
        error: errMessage,
      };
    },
  });

  const skills = skillsQuery.data?.skills ?? null;
  const catalogLabel = skillsQuery.data?.catalogLabel ?? null;
  const loading = skillsQuery.isFetching;
  const unavailable = skillsQuery.data?.unavailable ?? false;
  const error = skillsQuery.data?.error || (skillsQuery.error as Error | null)?.message || '';
  const load = () => skillsQuery.refetch();

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (skills ?? []).filter((row) => {
      if (filter === 'attached' && row.mountedOn.length === 0) return false;
      if (filter === 'available' && row.mountedOn.length > 0) return false;
      if (!q) return true;
      return (
        row.name.toLowerCase().includes(q)
        || (row.description?.toLowerCase().includes(q) ?? false)
        || row.mountedOn.some((m) => m.name.toLowerCase().includes(q))
      );
    });
  }, [filter, query, skills]);

  const attachedCount = (skills ?? []).filter((s) => s.mountedOn.length > 0).length;

  const mySkills = mySkillsQuery.data?.items ?? [];
  const mySkillsUnavailable = mySkillsQuery.data?.unavailable ?? false;
  const mySkillsError = mySkillsQuery.data?.error || '';
  const mySkillsLoading = mySkillsQuery.isFetching;

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="connections-tab-skills">
      <Card data-testid="personal-skills-card">
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.skills.personal_title')}</CardTitle>
            <CardDescription className="break-words">
              {t('misc:connections.skills.personal_intro')}
            </CardDescription>
          </div>
          {!mySkillsUnavailable && (
            <CardAction className="shrink-0">
              <Button
                type="button"
                size="sm"
                className="h-9 gap-1.5 sm:h-8"
                onClick={openAddDialog}
                data-testid="add-personal-skill-button"
              >
                <Plus className="size-4" aria-hidden />
                {t('misc:connections.skills.personal_add')}
              </Button>
            </CardAction>
          )}
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          {mySkillsError && <ErrorNote>{mySkillsError}</ErrorNote>}
          {mySkillsLoading && !mySkillsQuery.data ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : mySkillsUnavailable ? (
            <p className="t-copy-sm text-muted-foreground">
              {t('misc:connections.skills.personal_unavailable_hint')}
            </p>
          ) : mySkills.length === 0 ? (
            <Empty className="border border-dashed py-6" data-testid="personal-skills-empty">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <BookOpenText aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.skills.personal_empty_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.skills.personal_empty_hint')}</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button type="button" size="sm" onClick={openAddDialog}>
                  <Plus className="size-4" aria-hidden />
                  {t('misc:connections.skills.personal_add')}
                </Button>
              </EmptyContent>
            </Empty>
          ) : (
            <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2" data-testid="personal-skills-list">
              {mySkills.map((skill) => (
                <li
                  key={skill.skill_id}
                  data-testid="personal-skill-item"
                  className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-card p-3.5"
                >
                  <div className="flex min-w-0 items-start justify-between gap-2">
                    <span className="t-mono min-w-0 break-words text-sm font-medium text-foreground">
                      {skill.name}
                    </span>
                    <div className="flex shrink-0 items-center gap-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-7"
                        aria-label={t('misc:connections.skills.personal_edit_aria', { name: skill.name })}
                        onClick={() => openEditDialog(skill)}
                      >
                        <Pencil className="size-3.5" aria-hidden />
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="size-7 text-muted-foreground hover:text-destructive"
                        aria-label={t('misc:connections.skills.personal_delete_aria', { name: skill.name })}
                        onClick={() => setDeleteTarget(skill)}
                      >
                        <Trash2 className="size-3.5" aria-hidden />
                      </Button>
                    </div>
                  </div>
                  <p className="t-mono truncate text-xs text-muted-foreground" title={skill.source}>
                    {skill.source}
                  </p>
                  {skill.description && (
                    <p className="t-copy-sm break-words text-xs text-muted-foreground">
                      {skill.description}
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
            <CardTitle>{t('misc:connections.skills.title')}</CardTitle>
            <CardDescription className="break-words">{t('misc:connections.skills.intro')}</CardDescription>
          </div>
          <CardAction className="shrink-0">
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-10 sm:size-8"
              aria-label={t('common:refresh')}
              disabled={loading}
              onClick={() => void load()}
            >
              <RefreshCw className={loading ? 'size-4 animate-spin' : 'size-4'} aria-hidden />
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {error && <ErrorNote>{error}</ErrorNote>}

          {!unavailable && (skills ?? []).length > 0 && (
            <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t('misc:connections.skills.filter_label')}>
                {(['all', 'attached', 'available'] as const).map((mode) => {
                  const active = filter === mode;
                  const count =
                    mode === 'all'
                      ? (skills ?? []).length
                      : mode === 'attached'
                        ? attachedCount
                        : (skills ?? []).length - attachedCount;
                  return (
                    <Button
                      key={mode}
                      type="button"
                      size="sm"
                      variant={active ? 'secondary' : 'ghost'}
                      aria-pressed={active}
                      className="h-8 text-xs"
                      onClick={() => setFilter(mode)}
                    >
                      {t(`misc:connections.skills.filter_${mode}`)}
                      <span className="tabular-nums text-muted-foreground">{count}</span>
                    </Button>
                  );
                })}
              </div>
              <div className="relative w-full min-w-0 sm:w-64">
                <Search
                  className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
                  aria-hidden
                />
                <Input
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t('misc:connections.skills.search_placeholder')}
                  aria-label={t('misc:connections.skills.search_placeholder')}
                  className="h-9 pl-8 sm:h-8"
                />
              </div>
            </div>
          )}

          {loading && skills === null ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : unavailable || (skills ?? []).length === 0 ? (
            <Empty className="border border-dashed" data-testid="skills-empty">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <BookOpenText aria-hidden />
                </EmptyMedia>
                <EmptyTitle>
                  {t(unavailable ? 'misc:connections.skills.unavailable_title' : 'misc:connections.skills.empty_title')}
                </EmptyTitle>
                <EmptyDescription>
                  {t(unavailable ? 'misc:connections.skills.unavailable_hint' : 'misc:connections.skills.empty_hint')}
                </EmptyDescription>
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
          ) : filtered.length === 0 ? (
            <Empty className="border border-dashed py-6">
              <EmptyHeader>
                <EmptyTitle>{t('misc:connections.skills.no_matches')}</EmptyTitle>
              </EmptyHeader>
            </Empty>
          ) : (
            <ul className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2" data-testid="skills-list">
              {filtered.map((skill) => {
                const attached = skill.mountedOn.length > 0;
                return (
                  <li
                    key={skill.key}
                    data-testid="skill-item"
                    className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-card p-3.5"
                  >
                    <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                        <span className="t-label min-w-0 break-words font-medium">{skill.name}</span>
                        {skill.version && (
                          <Badge variant="outline" className="t-mono text-xs">{skill.version}</Badge>
                        )}
                      </div>
                      <StatusPill tone={attached ? 'done' : 'idle'}>
                        {t(attached ? 'misc:connections.skills.status_attached' : 'misc:connections.skills.status_available')}
                      </StatusPill>
                    </div>
                    {skill.description && (
                      <p className="t-copy-sm break-words text-xs text-muted-foreground">
                        {skill.description}
                      </p>
                    )}
                    <div className="mt-auto flex min-w-0 flex-wrap items-center gap-1.5 pt-1">
                      <Badge variant="secondary" className="text-xs">
                        {skill.source === 'catalog'
                          ? (catalogLabel ?? t('misc:connections.catalog_neutral'))
                          : t('misc:connections.skills.source_custom')}
                      </Badge>
                      {skill.mountedOn.map((target) => (
                        <Link
                          key={`${target.kind}:${target.id}`}
                          to={target.kind === 'assistant' ? `/assistants/${target.id}` : `/agents/${target.id}`}
                          onClick={() => settings?.closeSettings()}
                          className="inline-flex max-w-full items-center truncate rounded-md border border-border px-2 py-0.5 text-xs text-foreground hover:bg-muted"
                        >
                          {target.name}
                        </Link>
                      ))}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg" data-testid="personal-skill-dialog">
          <DialogHeader>
            <DialogTitle>
              {t(editingSkill ? 'misc:connections.skills.personal_edit_dialog_title' : 'misc:connections.skills.personal_add_dialog_title')}
            </DialogTitle>
            <DialogDescription>
              {t('misc:connections.skills.personal_dialog_desc')}
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={(e) => void saveSkill(e)} className="flex flex-col gap-4">
            <Field>
              <FieldLabel htmlFor="personal-skill-repo">
                {t('misc:connections.skills.personal_field_repo')}
              </FieldLabel>
              <Input
                id="personal-skill-repo"
                value={formRepo}
                onChange={(e) => setFormRepo(e.target.value)}
                placeholder="https://github.com/anthropics/skills.git@main#skills/skill-creator"
                className="font-mono text-xs"
                required
              />
              <FieldDescription>
                {t('misc:connections.skills.personal_field_repo_hint')}
              </FieldDescription>
            </Field>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field>
                <FieldLabel htmlFor="personal-skill-ref">
                  {t('misc:connections.skills.personal_field_ref')}
                </FieldLabel>
                <Input
                  id="personal-skill-ref"
                  value={formRef}
                  onChange={(e) => setFormRef(e.target.value)}
                  placeholder="main"
                  className="font-mono text-xs"
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="personal-skill-path">
                  {t('misc:connections.skills.personal_field_path')}
                </FieldLabel>
                <Input
                  id="personal-skill-path"
                  value={formPath}
                  onChange={(e) => setFormPath(e.target.value)}
                  placeholder="skills/skill-creator"
                  className="font-mono text-xs"
                />
              </Field>
            </div>
            <Field>
              <FieldLabel htmlFor="personal-skill-name">
                {t('misc:connections.skills.personal_field_name')}
              </FieldLabel>
              <Input
                id="personal-skill-name"
                value={formName}
                onChange={(e) => setFormName(e.target.value)}
                placeholder={t('misc:connections.skills.personal_field_name_placeholder')}
                className="font-mono text-xs"
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="personal-skill-desc">
                {t('misc:connections.skills.personal_field_description')}
              </FieldLabel>
              <Input
                id="personal-skill-desc"
                value={formDescription}
                onChange={(e) => setFormDescription(e.target.value)}
                placeholder={t('misc:connections.skills.personal_field_description_placeholder')}
              />
            </Field>
            {formError && <FieldError>{formError}</FieldError>}
            <DialogFooter>
              <DialogClose render={<Button type="button" variant="outline" disabled={saving} />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={saving}>
                {saving && <LoaderCircle className="size-4 animate-spin" aria-hidden />}
                {t(editingSkill ? 'misc:connections.skills.personal_save_edit' : 'misc:connections.skills.personal_save_new')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <AlertDialog open={Boolean(deleteTarget)} onOpenChange={(open) => !open && setDeleteTarget(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t('misc:connections.skills.personal_delete_title', { name: deleteTarget?.name ?? '' })}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t('misc:connections.skills.personal_delete_desc')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction
              disabled={deleting}
              onClick={() => void confirmDelete()}
            >
              {t('misc:connections.skills.personal_delete')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
