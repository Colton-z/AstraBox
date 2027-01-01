import { useEffect, useMemo, useState } from 'react';

import {
  DEFAULT_MODEL_ACCOUNT,
  listAgentRuntimeProfileModelChoices,
  listModelAccountModels,
  listModelAccounts,
} from '@/api';
import type { ModelAccount, RuntimeProfileConfig } from '@/types';
import { localizeDisplayText } from '@/utils/format';

import { ownerAccountVendor, type ModelChoice, type OwnerAccountChoice } from './agentEditConfig';

export function useAgentModelChoices(
  profile: RuntimeProfileConfig | undefined,
  accountId: string,
  chooseAccount: boolean,
): { models: ModelChoice[]; defaultModel: string | null; loading: boolean; ownerAccount?: OwnerAccountChoice } {
  const name = profile?.name ?? '';
  const vendor = ownerAccountVendor(profile);
  const account = vendor ? (chooseAccount && accountId) || DEFAULT_MODEL_ACCOUNT : '';
  const [models, setModels] = useState<ModelChoice[]>([]);
  const [defaultModel, setDefaultModel] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [modelsError, setModelsError] = useState('');
  const [accounts, setAccounts] = useState<ModelAccount[]>([]);
  const [accountsError, setAccountsError] = useState('');

  useEffect(() => {
    let current = true;
    if (!vendor || !chooseAccount) {
      setAccounts([]);
      setAccountsError('');
      return () => {
        current = false;
      };
    }
    void listModelAccounts()
      .then((rows) => {
        if (!current) return;
        setAccounts(rows.filter((row) => row.vendor === vendor));
        setAccountsError('');
      })
      .catch((e: unknown) => {
        if (!current) return;
        setAccounts([]);
        setAccountsError(localizeDisplayText((e as Error).message));
      });
    return () => {
      current = false;
    };
  }, [vendor, chooseAccount]);

  useEffect(() => {
    let current = true;
    setModelsError('');
    if (!name) {
      setModels([]);
      setDefaultModel(null);
      setLoading(false);
      return () => {
        current = false;
      };
    }
    setLoading(true);
    const load: Promise<{ models: ModelChoice[]; defaultModel: string | null }> = vendor && account
      ? listModelAccountModels(account, vendor).then((rows) => {
          const choices = rows.map((model) => ({ value: model.id, label: model.display_name }));
          return { models: choices, defaultModel: choices[0]?.value ?? null };
        })
      : listAgentRuntimeProfileModelChoices(name).then((res) => ({
          models: res.models.map((model) => ({ value: model.value, label: model.label })),
          defaultModel: res.defaultModel,
        }));
    void load
      .then((res) => {
        if (!current) return;
        setModels(res.models);
        setDefaultModel(res.defaultModel);
      })
      .catch((e: unknown) => {
        if (!current) return;
        setModels([]);
        setDefaultModel(null);
        // A gateway that cannot list its models leaves free entry, as before;
        // an account whose list cannot be read says why (no default account,
        // a sign-in OpenAI ended, a key Anthropic refused), which is what the
        // reader has to fix.
        if (account) setModelsError(localizeDisplayText((e as Error).message));
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [name, vendor, account]);

  const ownerAccount = useMemo<OwnerAccountChoice | undefined>(
    () => (vendor
      ? {
          vendor,
          accounts: chooseAccount ? accounts : undefined,
          accountsError: accountsError || undefined,
          modelsError: modelsError || undefined,
        }
      : undefined),
    [vendor, chooseAccount, accounts, accountsError, modelsError],
  );
  return { models, defaultModel, loading, ownerAccount };
}
