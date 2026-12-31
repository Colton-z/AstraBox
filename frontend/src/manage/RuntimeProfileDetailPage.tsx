import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';

import i18n from '@/i18n';
import {
  adminDescribeSandboxIdleAction,
  deleteAdminRuntimeProfile,
  getRuntimeProfileSchema,
  listAdminRuntimeProfiles,
  upsertAdminRuntimeProfile,
} from '@/api';
import type { RuntimeProfileConfig, FormSchema } from '@/types';

import { ErrorNote } from '@/components/shell';
import {
  ConsoleEditSections,
  ConsoleDangerButton,
  ConsoleFact,
  ConsoleFactRail,
  ConsoleRecordLoading,
  ConsoleRecordPage,
  ConsoleErrorState,
  useRecordCrumb,
  sectionIsDirty,
  missingRequiredFields,
  revertFields,
  type EditFieldSpec,
  type EditSectionSpec,
} from './console';
import { runtimeProfileDisplayName, formatDateTime } from './runtimeProfileConfig';
import { buildEnvEditSections } from './runtimeProfileEditConfig';
import { useFrontendReleaseHold } from '@/hooks/useFrontendReleaseHold';
import { MANAGE_NAV_COUNT_KEYS } from './navCounts';

/** The edit helpers speak plain records; a typed draft is one. */
const draftRecordOf = (v: unknown) => (v ?? null) as Record<string, unknown> | null;

/**
 * One RuntimeProfile, on its own page.
 *
 * The list hands the record over completely (docs/frontend-design.md §3): this
 * is a form, and a form wants its labels beside its controls and its controls
 * wide enough to read a value in — which a panel sharing the width with a table
 * cannot give it.
 *
 * Each schema group is a card that owns its own save (§4). Nothing here has a
 * view mode: the fields are the controls from the moment the page opens.
 */
export default function RuntimeProfileDetailPage() {
  const { name = '' } = useParams();
  const { t } = useTranslation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [deleting, setDeleting] = useState(false);

  const [record, setRecord] = useState<RuntimeProfileConfig | null>(null);
  const [schema, setSchema] = useState<FormSchema | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [draft, setDraft] = useState<RuntimeProfileConfig | null>(null);
  const [savingSection, setSavingSection] = useState<number | null>(null);
  const [savedSection, setSavedSection] = useState<number | null>(null);
  const [saveError, setSaveError] = useState('');
  const [saveErrorSection, setSaveErrorSection] = useState<number | null>(null);
  const [invalidKeys, setInvalidKeys] = useState<Set<string>>(new Set());
  const savedTimer = useRef<number | null>(null);

  useRecordCrumb(record ? runtimeProfileDisplayName(record) : t('common:runtime_profile'));

  const [idleActions, setIdleActions] = useState<string[] | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [list, sch] = await Promise.all([
        listAdminRuntimeProfiles(),
        getRuntimeProfileSchema().catch(() => null),
      ]);
      const found = list.find((e) => e.name === name) ?? null;
      setRecord(found);
      setSchema(sch);
      setError(found ? '' : t('manage:runtime_profiles.not_found', { name }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [name, t]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(
    () => () => {
      if (savedTimer.current) window.clearTimeout(savedTimer.current);
    },
    [],
  );

  // Seeded from the record, and re-seeded only when the record's identity
  // changes — a save reloads the list, and re-seeding on every load would wipe
  // edits pending in another card.
  const seededFor = useRef<string | null>(null);
  useEffect(() => {
    if (seededFor.current === name && draft) return;
    seededFor.current = name;
    setDraft(record ? { ...record } : null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [name, record]);

  const activeBackend = String((draft ?? record)?.sandbox_backend || '').trim();

  useEffect(() => {
    let alive = true;
    setIdleActions(null);
    void adminDescribeSandboxIdleAction(activeBackend || undefined)
      .then((state) => alive && setIdleActions(state.supported_actions ?? null))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [activeBackend]);

  const sections: EditSectionSpec[] = useMemo(
    () =>
      buildEnvEditSections(schema, {
        nameEditable: false,
        idleActions,
      }).sections,
    [schema, idleActions, t],
  );

  const isDirty = (fields: EditFieldSpec[]) =>
    sectionIsDirty(fields, draftRecordOf(draft), draftRecordOf(record));
  useFrontendReleaseHold(sections.some((section) => isDirty(section.fields)));

  const missingRequired = useMemo(
    () => missingRequiredFields(sections, draftRecordOf(draft)),
    [sections, draft],
  );

  const saveSection = async (fields: EditFieldSpec[], index: number) => {
    if (!draft || !record) return;
    setSaveErrorSection(index);
    setSavingSection(index);
    setSaveError('');
    try {
      const payload = fields.reduce(
        (acc, f) =>
          f.editable === false
            ? acc
            : f.set(acc, f.get(draft as unknown as Record<string, unknown>)),
        { ...record } as Record<string, unknown>,
      ) as RuntimeProfileConfig;
      const saved = await upsertAdminRuntimeProfile(record.name, { ...payload, name: record.name });
      await load();
      setDraft((current) => {
        if (!current) return current;
        return revertFields(
          fields,
          draftRecordOf(current)!,
          draftRecordOf(saved)!,
        ) as unknown as RuntimeProfileConfig;
      });
      setSavedSection(index);
      if (savedTimer.current) window.clearTimeout(savedTimer.current);
      savedTimer.current = window.setTimeout(() => setSavedSection(null), 2600);
    } catch (e) {
      setSaveError((e as Error).message);
    } finally {
      setSavingSection(null);
    }
  };

  const revertSection = (fields: EditFieldSpec[]) => {
    if (!draft || !record) return;
    setDraft(
      revertFields(
        fields,
        draftRecordOf(draft)!,
        draftRecordOf(record)!,
      ) as unknown as RuntimeProfileConfig,
    );
  };

  if (loading && !record) {
    return (
      <ConsoleRecordPage title={t('common:runtime_profile')}>
        <ConsoleRecordLoading />
      </ConsoleRecordPage>
    );
  }

  if (!record) {
    return (
      <ConsoleRecordPage title={t('common:runtime_profile')}>
        <ConsoleErrorState
          title={t('manage:runtime_profiles.error_title')}
          detail={error}
          onRetry={() => void load()}
        />
      </ConsoleRecordPage>
    );
  }

  const draftRecord = draft as unknown as Record<string, unknown> | undefined;
  return (
    <ConsoleRecordPage
      title={runtimeProfileDisplayName(record)}
      lede={String(record.description || '') || undefined}
      status={
        record.engine_available === false
          ? { tone: 'failed', label: t('manage:runtime_profiles.engine_missing') }
          : record.enabled !== false
            ? { tone: 'done', label: t('common:enabled') }
            : { tone: 'idle', label: t('common:disabled') }
      }
      actions={
        <ConsoleDangerButton
          disabled={deleting || savingSection !== null}
          confirm={{
            title: t('manage:runtime_profiles.confirm_delete', { name: runtimeProfileDisplayName(record) }),
            action: <span data-testid="environment-delete">{t('common:confirm_delete')}</span>,
            onConfirm: () => {
              setDeleting(true);
              setSaveErrorSection(null);
              setSaveError('');
              void deleteAdminRuntimeProfile(record.name)
                .then(() => {
                  void qc.invalidateQueries({ queryKey: [MANAGE_NAV_COUNT_KEYS.runtime_profiles] });
                  navigate('/manage/runtime-profiles');
                })
                .catch((e: Error) => setSaveError(e.message))
                .finally(() => setDeleting(false));
            },
          }}
        >
          {t('common:delete')}
        </ConsoleDangerButton>
      }
      rail={
        <ConsoleFactRail>
          <ConsoleFact
            label={t('common:updated_at')}
            value={formatDateTime(String(record.updated_at || '')) || '—'}
          />
        </ConsoleFactRail>
      }
    >
      {saveError && saveErrorSection === null && <ErrorNote>{saveError}</ErrorNote>}
      <ConsoleEditSections
        sections={sections}
        draft={draftRecord ?? {}}
        onDraftChange={(d) => setDraft(d as unknown as RuntimeProfileConfig)}
        idPrefix="environment"
        invalidKeys={invalidKeys}
        onInvalidChange={(key, invalid) =>
          setInvalidKeys((prev) => {
            const next = new Set(prev);
            if (invalid) next.add(key);
            else next.delete(key);
            return next;
          })
        }
        cardProps={(section, index) => ({
          intro: schema?.groups[index]?.id
            ? i18n.t(`manage:runtime_profile_form.groups.${schema.groups[index].id}.description`, { defaultValue: '' })
            : undefined,
          note: t('manage:runtime_profiles.card_note'),
          dirty: isDirty(section.fields),
          blocked:
            deleting || section.fields.some((f) => invalidKeys.has(f.key)) || missingRequired.length > 0,
          blockedReason:
            missingRequired.length > 0
              ? t('manage:console.blocked_by_required', {
                  field: String(missingRequired[0].label),
                })
              : undefined,
          error: saveErrorSection === index ? saveError : undefined,
          saving: savingSection === index,
          saved: savedSection === index,
          saveLabel: t('common:save'),
          revertLabel: t('common:revert'),
          onSave: () => void saveSection(section.fields, index),
          onRevert: () => revertSection(section.fields),
        })}
      />
    </ConsoleRecordPage>
  );
}
