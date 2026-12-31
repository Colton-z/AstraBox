import { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';

import i18n from '@/i18n';

import {
  createAgent,
  getAgentSchema,
  listAgentCategories,
  listAgentRuntimeProfiles,
  listAgentTags,
  listAgents,
  listConnectors,
  listMyMcpServers,
  listMyPlugins,
  listMySkills,
  setAgentConnector,
} from '@/api';
import type {
  AgentCategory,
  AgentConfig,
  AgentDraft,
  Connector,
  FormSchema,
  RuntimeProfileConfig,
  UserMcpServer,
  UserPlugin,
  UserSkill,
} from '@/types';
import { Checkbox } from '@/components/ui/checkbox';

import {
  ConsoleCard,
  ConsoleCreatePage,
  ConsoleErrorState,
  ConsoleRecordLoading,
  ConsoleRecordPage,
  fieldNamedByRefusal,
  useRecordCrumb,
} from './console';
import { buildAgentDraft, buildClonedAgentDraft } from './agentConfig';
import { agentPayloadForProfile, buildAgentEditSections, ownerAccountVendor } from './agentEditConfig';
import { useAgentModelChoices } from './useAgentModelChoices';
import { MANAGE_NAV_COUNT_KEYS } from './navCounts';

/**
 * A new Agent, on its own page.
 *
 * Same fields and same sections as the record page it becomes (§4). The name is
 * editable here and nowhere else: it is the record's identity once the record
 * exists.
 */
export default function AgentCreatePage() {
  const location = useLocation();
  const navigate = useNavigate();
  const { t } = useTranslation();
  const qc = useQueryClient();

  const cloneFrom = useMemo(() => {
    const raw = (location.state as { cloneFrom?: unknown } | null)?.cloneFrom;
    return raw && typeof raw === 'object' ? (raw as AgentConfig) : null;
  }, [location.state]);

  const [draft, setDraft] = useState<AgentDraft | null>(null);
  const [schema, setSchema] = useState<FormSchema | null>(null);
  const [runtime_profiles, setRuntimeProfiles] = useState<RuntimeProfileConfig[]>([]);
  const [categories, setCategories] = useState<AgentCategory[]>([]);
  const [agents, setAgents] = useState<AgentConfig[]>([]);
  const [tagSuggestions, setTagSuggestions] = useState<string[]>([]);
  const [personalMcpServers, setPersonalMcpServers] = useState<UserMcpServer[]>([]);
  const [personalSkills, setPersonalSkills] = useState<UserSkill[]>([]);
  const [personalPlugins, setPersonalPlugins] = useState<UserPlugin[]>([]);
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [selectedConnectorIds, setSelectedConnectorIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [saving, setSaving] = useState(false);
  // A refused create, and the field it names; both stay until the next edit
  // or create, as a refused save on the record page does.
  const [error, setError] = useState('');
  const [refusedKey, setRefusedKey] = useState<string | null>(null);
  const [invalidKeys, setInvalidKeys] = useState<Set<string>>(new Set());

  useRecordCrumb(t('manage:agents.create_title'));

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError('');
    try {
      // None of these is optional to the form: without the schema
      // `buildAgentEditSections` has no sections to return and the page renders
      // a heading over nothing, without the environment list the environment
      // picker offers no environment, and without the categories the category
      // picker offers none. Absorbing any would report a fetch that failed as a
      // product that has nothing to show.
      const [sch, envs, cats, tags, peers, myMcp, mySkills, myPlugins, availConnectors] = await Promise.all([
        getAgentSchema(),
        listAgentRuntimeProfiles(),
        listAgentCategories(),
        listAgentTags(),
        listAgents(),
        listMyMcpServers().catch(() => [] as UserMcpServer[]),
        listMySkills().catch(() => [] as UserSkill[]),
        listMyPlugins().catch(() => [] as UserPlugin[]),
        listConnectors().catch(() => [] as Connector[]),
      ]);
      setSchema(sch);
      setRuntimeProfiles(envs);
      setCategories(cats);
      setAgents(peers);
      setTagSuggestions(tags.map((entry) => entry.tag));
      setPersonalMcpServers(myMcp);
      setPersonalSkills(mySkills);
      setPersonalPlugins(myPlugins);
      setConnectors(availConnectors.filter((c) => c.available));
      if (cloneFrom) {
        setDraft(buildClonedAgentDraft(sch, cloneFrom, i18n.t('manage:agents.clone_name_suffix')));
      } else {
        const nextDraft = buildAgentDraft(sch);
        if (!String(nextDraft.runtime_profile_name || '').trim()) {
          const usable = envs.filter(
            (e) =>
              e.enabled !== false &&
              e.engine_available !== false &&
              e.supported_session_kinds?.includes('agent_chat') === true,
          );
          const preferred = usable.find((e) => !ownerAccountVendor(e)) ?? usable[0];
          if (preferred) nextDraft.runtime_profile_name = preferred.name;
        }
        setDraft(nextDraft);
      }
    } catch (e) {
      setLoadError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [cloneFrom]);

  useEffect(() => {
    void load();
  }, [load]);

  const runtimeProfileName = String(draft?.runtime_profile_name || '').trim();
  const profile = runtime_profiles.find((e) => e.name === runtimeProfileName);
  // Whoever creates the Agent is its creator, so the account is theirs to choose.
  const { models, defaultModel, loading: modelsLoading, ownerAccount } = useAgentModelChoices(
    profile,
    String(draft?.model_account_id || ''),
    true,
  );

  // Auto-select the first real available model once choices load, and never
  // leave an unconfigured model pre-filled on a vendor-locked profile.
  useEffect(() => {
    if (!draft || !runtimeProfileName || modelsLoading) return;
    const current = String(draft.model || '').trim();
    if (models.length > 0) {
      if (!current || !models.some((m) => m.value === current)) {
        const nextModel =
          defaultModel && models.some((m) => m.value === defaultModel)
            ? defaultModel
            : models[0].value;
        setDraft((prev) => (prev ? { ...prev, model: nextModel } : prev));
      }
    } else if (ownerAccount && current) {
      setDraft((prev) => (prev ? { ...prev, model: '' } : prev));
    }
  }, [draft, runtimeProfileName, models, defaultModel, modelsLoading, ownerAccount]);

  // Only `visibility` changes which fields the config produces (it toggles the
  // allowlist), so the memo keys on that value rather than the whole draft —
  // otherwise every keystroke rebuilds every section's closures.
  const draftVisibility = (draft as Record<string, unknown> | null)?.visibility;
  // The engine_options fields come from the engine declaration of whichever
  // environment is selected, and the model and account fields from its model
  // endpoint, so the memo also keys on the chosen profile and its choices.
  const peerSkills = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const agent of agents) {
      for (const raw of agent.skills ?? []) {
        if (typeof raw !== 'string') continue;
        const clean = raw.trim();
        if (!clean || seen.has(clean)) continue;
        seen.add(clean);
        out.push(clean);
      }
    }
    return out;
  }, [agents]);

  const peerPackages = useMemo(() => {
    const out: Record<string, unknown>[] = [];
    for (const agent of agents) {
      for (const raw of agent.packages ?? []) {
        if (raw && typeof raw === 'object') {
          out.push(raw as Record<string, unknown>);
        }
      }
    }
    return out;
  }, [agents]);

  const { sections, advancedKeys } = useMemo(
    () =>
      buildAgentEditSections(schema, { visibility: draftVisibility, a2a_access: draft?.a2a_access }, {
        nameEditable: true,
        runtime_profiles,
        models,
        ownerAccount,
        engineOptionsSchema: profile?.engine_options_schema,
        categories,
        agents,
        tagSuggestions,
        personalMcpServers,
        personalSkills,
        peerSkills,
        personalPlugins,
        peerPackages,
        supportedPackageKinds: profile?.extensions?.packages ?? [],
      }),
    [schema, draftVisibility, draft?.a2a_access, runtime_profiles, models, ownerAccount, profile, categories, agents, tagSuggestions, personalMcpServers, personalSkills, peerSkills, personalPlugins, peerPackages, t],
  );

  if (loading) {
    return (
      <ConsoleRecordPage title={t('manage:agents.create_title')}>
        <ConsoleRecordLoading />
      </ConsoleRecordPage>
    );
  }

  // A draft is built only once the schema has landed, so its absence here is
  // the failed load — the same error card, with the same Retry, that the record
  // page this becomes renders.
  if (!draft || !schema) {
    return (
      <ConsoleRecordPage title={t('manage:agents.create_title')}>
        <ConsoleErrorState detail={loadError} onRetry={() => void load()} />
      </ConsoleRecordPage>
    );
  }

  const name = String(draft.name || '').trim();

  return (
    <ConsoleCreatePage
      title={t('manage:agents.create_title')}
      sections={sections}
      // Creating an Agent is where someone meets this form for the first time;
      // the RuntimeProfile it names has already settled the sandbox, the gateway
      // and the tracing destination, so most of what is advanced here is a
      // question they do not have to answer yet. The record page folds nothing:
      // there each section owns its own save.
      advancedKeys={advancedKeys}
      draft={draft as unknown as Record<string, unknown>}
      onDraftChange={(d) => {
        // A JSON field reports its unchanged value on blur, which is not an
        // edit and must not retire the refusal.
        if (JSON.stringify(d) !== JSON.stringify(draft)) {
          setError('');
          setRefusedKey(null);
        }
        setDraft(d as unknown as AgentDraft);
      }}
      idPrefix="agent-new"
      invalidKeys={invalidKeys}
      onInvalidChange={(key, invalid) =>
        setInvalidKeys((prev) => {
          const next = new Set(prev);
          if (invalid) next.add(key);
          else next.delete(key);
          return next;
        })
      }
      error={error}
      refusedKey={refusedKey}
      saving={saving}
      createLabel={t('common:create')}
      blockedReason={name ? undefined : t('manage:agents.err_name_required')}
      afterSections={
        connectors.length > 0 ? (
          <ConsoleCard
            title={t('manage:connectors.card_title')}
            intro={t('manage:connectors.agent_card_intro')}
            note={t('manage:connectors.agent_card_note')}
          >
            <ul className="grid grid-cols-1 gap-2 sm:grid-cols-2" data-testid="agent-create-connectors">
              {connectors.map((connector) => {
                const checked = selectedConnectorIds.includes(connector.connector_id);
                const checkboxId = `agent-new-connector-${connector.connector_id}`;
                return (
                  <li key={connector.connector_id}>
                    <label
                      htmlFor={checkboxId}
                      className="flex cursor-pointer items-center gap-3 rounded-lg border border-border bg-card p-3 transition-colors hover:bg-muted/40"
                    >
                      <Checkbox
                        id={checkboxId}
                        checked={checked}
                        disabled={saving}
                        onCheckedChange={(state) =>
                          setSelectedConnectorIds((prev) =>
                            state === true
                              ? prev.includes(connector.connector_id)
                                ? prev
                                : [...prev, connector.connector_id]
                              : prev.filter((item) => item !== connector.connector_id),
                          )
                        }
                      />
                      <span className="t-label min-w-0 truncate font-medium">{connector.name}</span>
                    </label>
                  </li>
                );
              })}
            </ul>
          </ConsoleCard>
        ) : undefined
      }
      onCancel={() => navigate('/manage/agents')}
      onCreate={() => {
        setSaving(true);
        setError('');
        setRefusedKey(null);
        void createAgent(agentPayloadForProfile({ ...draft, name }, profile), schema)
          // Straight to the record: what the reader wanted was the agent, and
          // the list they came from cannot show them the one they just made
          // any better than its own page can.
          .then(async (created) => {
            if (selectedConnectorIds.length > 0) {
              await Promise.allSettled(
                selectedConnectorIds.map((connectorId) =>
                  setAgentConnector(created.agent_id, connectorId, true),
                ),
              );
            }
            void qc.invalidateQueries({ queryKey: [MANAGE_NAV_COUNT_KEYS.agents] });
            navigate(`/manage/agents/${encodeURIComponent(created.agent_id)}`);
          })
          .catch((e: unknown) => {
            setError((e as Error).message);
            setRefusedKey(fieldNamedByRefusal(e, sections));
          })
          .finally(() => setSaving(false));
      }}
    />
  );
}
