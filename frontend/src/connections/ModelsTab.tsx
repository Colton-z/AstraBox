import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  ArrowUpRight,
  CheckCircle2,
  KeyRound,
  LoaderCircle,
  Plus,
  RefreshCw,
  Trash2,
} from 'lucide-react';

import {
  addAnthropicApiKey,
  addByokModelAccount,
  deleteModelAccount,
  getModelAccountTeamPool,
  listModelAccountModels,
  listModelAccounts,
  pollChatgptDeviceAuthorization,
  startChatgptDeviceAuthorization,
  updateModelAccount,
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
import type { ModelAccount, ModelAccountModel, ModelAccountVendor } from '@/types';
import { ConnectionsCopyButton } from './ConnectionsCopyButton';
import { formatHubDateTime, isFeatureUnavailableError } from './helpers';

const LABEL_MAX_CHARS = 200;
const CHATGPT_USAGE_URL = 'https://chatgpt.com/codex/settings/usage';
const CHATGPT_DEFAULT_VERIFY_URL = 'https://auth.openai.com/codex/device';
const CHATGPT_SECURITY_URL = 'https://chatgpt.com/#settings/Security';

export interface ProviderUsageLink {
  url: string;
  labelKey: string;
}

export function providerUsageLink(
  account: Pick<ModelAccount, 'vendor' | 'provider_type'>,
): ProviderUsageLink | null {
  if (account.vendor === 'chatgpt_plan') {
    return {
      url: CHATGPT_USAGE_URL,
      labelKey: 'misc:connections.models.usage_link_chatgpt',
    };
  }
  if (account.vendor === 'anthropic_api_key') {
    return {
      url: 'https://console.anthropic.com/settings/billing',
      labelKey: 'misc:connections.models.usage_link_anthropic',
    };
  }
  const slug = String(account.provider_type || '').trim().toLowerCase();
  switch (slug) {
    case 'chatgpt_plan':
      return {
        url: CHATGPT_USAGE_URL,
        labelKey: 'misc:connections.models.usage_link_chatgpt',
      };
    case 'deepseek':
      return {
        url: 'https://platform.deepseek.com/usage',
        labelKey: 'misc:connections.models.usage_link_deepseek',
      };
    case 'anthropic':
    case 'anthropic_api_key':
      return {
        url: 'https://console.anthropic.com/settings/billing',
        labelKey: 'misc:connections.models.usage_link_anthropic',
      };
    case 'openai':
      return {
        url: 'https://platform.openai.com/usage',
        labelKey: 'misc:connections.models.usage_link_openai',
      };
    case 'gemini':
      return {
        url: 'https://aistudio.google.com/apikey',
        labelKey: 'misc:connections.models.usage_link_gemini',
      };
    case 'openrouter':
      return {
        url: 'https://openrouter.ai/activity',
        labelKey: 'misc:connections.models.usage_link_openrouter',
      };
    default:
      return null;
  }
}

type ProviderId =
  | 'deepseek'
  | 'openai'
  | 'anthropic'
  | 'gemini'
  | 'openrouter'
  | 'dashscope'
  | 'zai'
  | 'moonshot'
  | 'xai'
  | 'groq'
  | 'chatgpt'
  | 'custom';

interface ProviderSpec {
  id: ProviderId;
  mode: 'direct' | 'device' | 'custom';
  defaultBaseUrl?: string;
  defaultModelsHint?: string;
  keyPlaceholder?: string;
}

const PROVIDERS: ProviderSpec[] = [
  {
    id: 'deepseek',
    mode: 'direct',
    defaultBaseUrl: 'https://api.deepseek.com/v1',
    defaultModelsHint: 'deepseek-chat, deepseek-reasoner',
    keyPlaceholder: 'sk-…',
  },
  {
    id: 'openai',
    mode: 'direct',
    defaultBaseUrl: 'https://api.openai.com/v1',
    defaultModelsHint: 'gpt-5, gpt-4.1, o3-mini',
    keyPlaceholder: 'sk-…',
  },
  {
    id: 'anthropic',
    mode: 'direct',
    keyPlaceholder: 'sk-ant-…',
  },
  {
    id: 'gemini',
    mode: 'direct',
    defaultBaseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai/',
    defaultModelsHint: 'gemini-2.5-pro, gemini-2.5-flash',
    keyPlaceholder: 'AIza…',
  },
  {
    id: 'openrouter',
    mode: 'direct',
    defaultBaseUrl: 'https://openrouter.ai/api/v1',
    defaultModelsHint: 'openai/gpt-4.1, anthropic/claude-sonnet-4',
    keyPlaceholder: 'sk-or-…',
  },
  {
    id: 'dashscope',
    mode: 'direct',
    defaultBaseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    defaultModelsHint: 'qwen-max, qwen-plus',
    keyPlaceholder: 'sk-…',
  },
  {
    id: 'zai',
    mode: 'direct',
    defaultBaseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    defaultModelsHint: 'glm-4.5, glm-4-plus',
    keyPlaceholder: '…',
  },
  {
    id: 'moonshot',
    mode: 'direct',
    defaultBaseUrl: 'https://api.moonshot.cn/v1',
    defaultModelsHint: 'moonshot-v1-8k, kimi-k2',
    keyPlaceholder: 'sk-…',
  },
  {
    id: 'xai',
    mode: 'direct',
    defaultBaseUrl: 'https://api.x.ai/v1',
    defaultModelsHint: 'grok-3, grok-3-mini',
    keyPlaceholder: 'xai-…',
  },
  {
    id: 'groq',
    mode: 'direct',
    defaultBaseUrl: 'https://api.groq.com/openai/v1',
    defaultModelsHint: 'llama-3.3-70b-versatile',
    keyPlaceholder: 'gsk_…',
  },
  {
    id: 'chatgpt',
    mode: 'device',
  },
  {
    id: 'custom',
    mode: 'custom',
    defaultBaseUrl: '',
    defaultModelsHint: 'model-id-1, model-id-2',
    keyPlaceholder: 'sk-…',
  },
];

const PROVIDER_MAP: Record<ProviderId, ProviderSpec> = Object.fromEntries(
  PROVIDERS.map((spec) => [spec.id, spec]),
) as Record<ProviderId, ProviderSpec>;

const PROVIDER_SLUG_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;

type TestResult =
  | { status: 'testing' }
  | { status: 'ok'; models: ModelAccountModel[] }
  | { status: 'error'; message: string };

type DeviceSessionState = {
  authorizationId: string;
  userCode: string;
  verificationUrl: string;
  intervalSeconds: number;
  expiresAtMs: number;
};

function formatDeviceCountdown(remainingSeconds: number): string {
  const clamped = Math.max(0, Math.floor(remainingSeconds));
  return `${String(Math.floor(clamped / 60)).padStart(2, '0')}:${String(clamped % 60).padStart(2, '0')}`;
}

function parseModelListInput(raw: string): string[] {
  return raw
    .split(/[\n,]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function byokProviderBadge(account: ModelAccount, t: (key: string) => string): string {
  if (account.vendor === 'anthropic_api_key') {
    return t('manage:model_accounts.vendor_anthropic_api_key');
  }
  if (account.vendor === 'chatgpt_plan') {
    return t('manage:model_accounts.vendor_chatgpt_plan');
  }
  const slug = String(account.provider_type || '').trim().toLowerCase();
  if (slug && slug in PROVIDER_MAP) {
    return t(`misc:connections.models.provider_${slug}`);
  }
  return slug || t('manage:model_accounts.vendor_byok_api_key');
}

export function ModelsTab({ isAdmin }: { isAdmin: boolean }) {
  void isAdmin;
  const { t } = useTranslation();
  const [accounts, setAccounts] = useState<ModelAccount[] | null>(null);
  const [poolEnabled, setPoolEnabled] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [actionError, setActionError] = useState('');
  const [notice, setNotice] = useState('');
  const [busyId, setBusyId] = useState<string | null>(null);
  const [tests, setTests] = useState<Record<string, TestResult>>({});

  // Add account dialog state
  const [addOpen, setAddOpen] = useState(false);
  const [provider, setProvider] = useState<ProviderId>('deepseek');
  const [customSlug, setCustomSlug] = useState('openai_compatible');
  const [newLabel, setNewLabel] = useState('');
  const [newBaseUrl, setNewBaseUrl] = useState('');
  const [newModels, setNewModels] = useState('');
  const [newKey, setNewKey] = useState('');
  const [addError, setAddError] = useState('');
  const [adding, setAdding] = useState(false);

  // ChatGPT device-code authorization state
  const [deviceTargetAccountId, setDeviceTargetAccountId] = useState<string | null>(null);
  const [deviceSession, setDeviceSession] = useState<DeviceSessionState | null>(null);
  const [deviceStarting, setDeviceStarting] = useState(false);
  const [deviceError, setDeviceError] = useState('');
  const [devicePollWarning, setDevicePollWarning] = useState('');
  const [deviceExpired, setDeviceExpired] = useState(false);
  const [deviceConnectedLabel, setDeviceConnectedLabel] = useState('');
  const [deviceNowMs, setDeviceNowMs] = useState(() => Date.now());

  // Rename dialog state
  const [renameTarget, setRenameTarget] = useState<ModelAccount | null>(null);
  const [renameValue, setRenameValue] = useState('');
  const [renameError, setRenameError] = useState('');
  const [renaming, setRenaming] = useState(false);

  // Replace key / update BYOK config dialog state
  const [replaceTarget, setReplaceTarget] = useState<ModelAccount | null>(null);
  const [replaceKey, setReplaceKey] = useState('');
  const [replaceBaseUrl, setReplaceBaseUrl] = useState('');
  const [replaceModels, setReplaceModels] = useState('');
  const [replaceError, setReplaceError] = useState('');
  const [replacing, setReplacing] = useState(false);

  // Remove confirmation dialog state
  const [removeTarget, setRemoveTarget] = useState<ModelAccount | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError('');
    setUnavailable(false);
    try {
      const [listed, pool] = await Promise.all([
        listModelAccounts(),
        getModelAccountTeamPool().catch(() => ({ enabled: false })),
      ]);
      setAccounts(listed);
      setPoolEnabled(pool.enabled);
    } catch (failure) {
      if (isFeatureUnavailableError(failure)) {
        setUnavailable(true);
        setAccounts([]);
      } else {
        setLoadError((failure as Error).message);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const resetDeviceFlow = useCallback(() => {
    setDeviceTargetAccountId(null);
    setDeviceSession(null);
    setDeviceStarting(false);
    setDeviceError('');
    setDevicePollWarning('');
    setDeviceExpired(false);
    setDeviceConnectedLabel('');
  }, []);

  const startDeviceFlow = useCallback(async (targetAccountId?: string) => {
    setDeviceStarting(true);
    setDeviceError('');
    setDevicePollWarning('');
    setDeviceExpired(false);
    setDeviceConnectedLabel('');
    setDeviceSession(null);
    try {
      const data = await startChatgptDeviceAuthorization(targetAccountId);
      const parsedExpiry = data.expires_at ? Date.parse(data.expires_at) : NaN;
      setDeviceSession({
        authorizationId: String(data.authorization_id),
        userCode: String(data.user_code),
        verificationUrl:
          typeof data.verification_url === 'string' && data.verification_url.startsWith('https://')
            ? data.verification_url
            : CHATGPT_DEFAULT_VERIFY_URL,
        intervalSeconds:
          typeof data.interval_seconds === 'number' && data.interval_seconds >= 3
            ? data.interval_seconds
            : 5,
        expiresAtMs: Number.isFinite(parsedExpiry) ? parsedExpiry : Date.now() + 15 * 60 * 1000,
      });
      setDeviceNowMs(Date.now());
    } catch (failure) {
      setDeviceError((failure as Error).message);
    } finally {
      setDeviceStarting(false);
    }
  }, []);

  useEffect(() => {
    if (!addOpen || provider !== 'chatgpt' || !deviceSession || deviceExpired) return;
    setDeviceNowMs(Date.now());
    const id = window.setInterval(() => {
      const now = Date.now();
      setDeviceNowMs(now);
      if (now >= deviceSession.expiresAtMs) {
        setDeviceExpired(true);
        setDevicePollWarning('');
      }
    }, 1000);
    return () => window.clearInterval(id);
  }, [addOpen, provider, deviceSession, deviceExpired]);

  useEffect(() => {
    if (!addOpen || provider !== 'chatgpt' || !deviceSession || deviceExpired) return;
    let cancelled = false;
    let timerId: number | undefined;
    const baseDelayMs = Math.max(3, deviceSession.intervalSeconds) * 1000;
    const schedule = (ms: number) => {
      if (!cancelled) timerId = window.setTimeout(() => void runPoll(), ms);
    };

    const runPoll = async () => {
      if (cancelled) return;
      if (Date.now() >= deviceSession.expiresAtMs) {
        setDeviceExpired(true);
        setDevicePollWarning('');
        return;
      }
      try {
        const result = await pollChatgptDeviceAuthorization(deviceSession.authorizationId);
        if (cancelled) return;
        if (result.status === 'completed') {
          const linked = result.account;
          setDeviceConnectedLabel(
            linked?.email || linked?.label || t('manage:model_accounts.vendor_chatgpt_plan'),
          );
          setDeviceSession(null);
          setDeviceExpired(false);
          setDevicePollWarning('');
          await load();
          return;
        }
        if (result.status === 'expired') {
          setDeviceExpired(true);
          setDevicePollWarning('');
          return;
        }
        setDevicePollWarning('');
        const nextDelayMs =
          typeof result.interval_seconds === 'number' && result.interval_seconds >= 3
            ? result.interval_seconds * 1000
            : baseDelayMs;
        schedule(nextDelayMs);
      } catch (failure) {
        if (cancelled) return;
        const status = (failure as { status?: number })?.status;
        if (status === 404 || status === 410) {
          setDeviceExpired(true);
          setDevicePollWarning('');
          return;
        }
        setDevicePollWarning((failure as Error).message || t('misc:connections.models.chatgpt_device_poll_warning'));
        schedule(baseDelayMs);
      }
    };

    schedule(baseDelayMs);
    return () => {
      cancelled = true;
      if (timerId !== undefined) window.clearTimeout(timerId);
    };
  }, [addOpen, provider, deviceSession, deviceExpired, load, t]);

  const applyProviderDefaults = (selectedProvider: ProviderId) => {
    const spec = PROVIDER_MAP[selectedProvider];
    setProvider(selectedProvider);
    setNewBaseUrl(spec.defaultBaseUrl ?? '');
    setNewModels('');
    setCustomSlug(selectedProvider === 'custom' ? 'openai_compatible' : selectedProvider);
    setAddError('');
    if (selectedProvider !== 'chatgpt') {
      resetDeviceFlow();
    }
  };

  const openAddDialog = (selectedProvider: ProviderId = 'deepseek') => {
    applyProviderDefaults(selectedProvider);
    setNewLabel('');
    setNewKey('');
    resetDeviceFlow();
    setAddOpen(true);
  };

  const openChatgptReconnectDialog = (accountId: string) => {
    applyProviderDefaults('chatgpt');
    setNewLabel('');
    setNewKey('');
    setDeviceTargetAccountId(accountId);
    setAddOpen(true);
    void startDeviceFlow(accountId);
  };

  const handleCopyAndOpenChatgpt = () => {
    if (!deviceSession) return;
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(deviceSession.userCode).catch(() => {});
    }
    window.open(deviceSession.verificationUrl, '_blank', 'noopener,noreferrer');
  };

  const submitAddAnthropic = async (event: React.FormEvent) => {
    event.preventDefault();
    const apiKey = newKey.trim();
    if (!apiKey) return;
    setAdding(true);
    setAddError('');
    try {
      const label = newLabel.trim();
      await addAnthropicApiKey(label ? { api_key: apiKey, label } : { api_key: apiKey });
      setNewKey('');
      setNewLabel('');
      setAddOpen(false);
      await load();
    } catch (failure) {
      setAddError((failure as Error).message);
    } finally {
      setAdding(false);
    }
  };

  const submitAddByok = async (event: React.FormEvent) => {
    event.preventDefault();
    const apiKey = newKey.trim();
    if (!apiKey) return;
    const providerType = provider === 'custom' ? customSlug.trim().toLowerCase() : provider;
    if (!PROVIDER_SLUG_RE.test(providerType)) {
      setAddError(t('misc:connections.models.provider_slug_hint'));
      return;
    }
    setAdding(true);
    setAddError('');
    try {
      const label = newLabel.trim();
      const baseUrl = newBaseUrl.trim();
      const models = parseModelListInput(newModels);
      const created = await addByokModelAccount({
        provider_type: providerType,
        api_key: apiKey,
        ...(baseUrl ? { base_url: baseUrl } : {}),
        ...(label ? { label } : {}),
        ...(models.length > 0 ? { models } : {}),
      });
      setNewKey('');
      setNewLabel('');
      setNewModels('');
      setAddOpen(false);
      if (created.models && created.models.length > 0) {
        setTests((prev) => ({
          ...prev,
          [created.account_id]: {
            status: 'ok',
            models: created.models!.map((id) => ({ id, display_name: id })),
          },
        }));
      }
      await load();
    } catch (failure) {
      setAddError((failure as Error).message);
    } finally {
      setAdding(false);
    }
  };

  const testAccount = async (account: ModelAccount) => {
    const vendor: ModelAccountVendor =
      account.vendor === 'anthropic_api_key'
        ? 'anthropic_api_key'
        : account.vendor === 'byok_api_key'
          ? 'byok_api_key'
          : 'chatgpt_plan';
    setTests((prev) => ({ ...prev, [account.account_id]: { status: 'testing' } }));
    try {
      const models = await listModelAccountModels(account.account_id, vendor);
      setTests((prev) => ({ ...prev, [account.account_id]: { status: 'ok', models } }));
    } catch (failure) {
      setTests((prev) => ({
        ...prev,
        [account.account_id]: { status: 'error', message: (failure as Error).message },
      }));
    }
  };

  const makeDefault = async (account: ModelAccount) => {
    setBusyId(account.account_id);
    setActionError('');
    try {
      await updateModelAccount(account.account_id, { is_default: true });
      await load();
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      setBusyId(null);
    }
  };

  const toggleShared = async (account: ModelAccount, shared: boolean) => {
    setBusyId(account.account_id);
    setActionError('');
    try {
      const updated = await updateModelAccount(account.account_id, { shared });
      setAccounts((prev) =>
        prev ? prev.map((row) => (row.account_id === updated.account_id ? updated : row)) : prev,
      );
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      setBusyId(null);
    }
  };

  const submitRename = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!renameTarget) return;
    const label = renameValue.trim();
    if (!label) return;
    if (label === renameTarget.label) {
      setRenameTarget(null);
      return;
    }
    setRenaming(true);
    setRenameError('');
    try {
      const updated = await updateModelAccount(renameTarget.account_id, { label });
      setAccounts((prev) =>
        prev ? prev.map((row) => (row.account_id === updated.account_id ? updated : row)) : prev,
      );
      setRenameTarget(null);
    } catch (failure) {
      setRenameError((failure as Error).message);
    } finally {
      setRenaming(false);
    }
  };

  const submitReplaceKey = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!replaceTarget) return;
    const isByok = replaceTarget.vendor === 'byok_api_key';
    const apiKey = replaceKey.trim();
    if (!apiKey && !isByok) return;
    const baseUrl = replaceBaseUrl.trim();
    const models = parseModelListInput(replaceModels);
    if (!apiKey && !baseUrl && models.length === 0) return;
    setReplacing(true);
    setReplaceError('');
    try {
      const updated = await updateModelAccount(
        replaceTarget.account_id,
        isByok
          ? {
              ...(apiKey ? { api_key: apiKey } : {}),
              ...(baseUrl ? { base_url: baseUrl } : {}),
              ...(replaceModels.trim() ? { models } : {}),
            }
          : { api_key: apiKey },
      );
      setAccounts((prev) =>
        prev ? prev.map((row) => (row.account_id === updated.account_id ? updated : row)) : prev,
      );
      setReplaceKey('');
      setReplaceBaseUrl('');
      setReplaceModels('');
      setReplaceTarget(null);
      setTests((prev) => {
        const next = { ...prev };
        delete next[updated.account_id];
        return next;
      });
    } catch (failure) {
      setReplaceError((failure as Error).message);
    } finally {
      setReplacing(false);
    }
  };

  const confirmRemove = async () => {
    if (!removeTarget) return;
    const target = removeTarget;
    setRemoveTarget(null);
    setBusyId(target.account_id);
    setActionError('');
    setNotice('');
    try {
      const removed = await deleteModelAccount(target.account_id);
      if (removed.revocation_confirmed === false) {
        setNotice(t('manage:model_accounts.revocation_unconfirmed', { account: target.label }));
      }
      await load();
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      setBusyId(null);
    }
  };

  const hasChatgpt = (accounts ?? []).some((row) => row.vendor === 'chatgpt_plan');
  const activeSpec = PROVIDER_MAP[provider];

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="connections-tab-models">
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle>{t('misc:connections.models.title')}</CardTitle>
            <CardDescription className="break-words">{t('misc:connections.models.intro')}</CardDescription>
          </div>
          <CardAction className="flex shrink-0 flex-wrap items-center gap-2">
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
            {!unavailable && (
              <Button
                type="button"
                size="sm"
                className="h-10 sm:h-8"
                data-testid="add-model-account-button"
                onClick={() => openAddDialog('deepseek')}
              >
                <Plus className="size-4" aria-hidden />
                {t('misc:connections.models.add_button')}
              </Button>
            )}
          </CardAction>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {loadError && (
            <div className="flex flex-col gap-2">
              <ErrorNote>{loadError}</ErrorNote>
              <div>
                <Button type="button" variant="outline" size="sm" onClick={() => void load()}>
                  {t('common:retry')}
                </Button>
              </div>
            </div>
          )}
          {actionError && <ErrorNote>{actionError}</ErrorNote>}
          {notice && <ErrorNote>{notice}</ErrorNote>}

          {loading && accounts === null ? (
            <p className="t-copy-sm flex items-center gap-2 text-muted-foreground" role="status">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </p>
          ) : unavailable ? (
            <Empty className="border border-dashed" data-testid="models-unavailable-empty">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <KeyRound aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('misc:connections.models.unavailable_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.models.unavailable_hint')}</EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (accounts ?? []).length === 0 ? (
            <Empty className="border border-dashed">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <KeyRound aria-hidden />
                </EmptyMedia>
                <EmptyTitle>{t('manage:model_accounts.empty_title')}</EmptyTitle>
                <EmptyDescription>{t('misc:connections.models.empty_hint')}</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button type="button" size="sm" onClick={() => openAddDialog('deepseek')}>
                  <Plus className="size-4" aria-hidden />
                  {t('misc:connections.models.add_button')}
                </Button>
              </EmptyContent>
            </Empty>
          ) : (
            <ul className="flex flex-col divide-y divide-border" data-testid="model-accounts-list">
              {(accounts ?? []).map((account) => {
                const isByok = account.vendor === 'byok_api_key';
                const isApiKey = account.vendor === 'anthropic_api_key' || isByok;
                const signInRequired = account.status === 'sign_in_required';
                const working = busyId === account.account_id;
                const result = tests[account.account_id];
                const vendorLabel = byokProviderBadge(account, t);
                const usageLink = providerUsageLink(account);
                const storedModels = Array.isArray(account.models) ? account.models : [];
                return (
                  <li
                    key={account.account_id}
                    data-testid="model-account-item"
                    data-account-id={account.account_id}
                    className="flex min-w-0 flex-col gap-3 py-3.5 first:pt-0 last:pb-0"
                  >
                    <div className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex min-w-0 flex-wrap items-center gap-2">
                          <span className="t-label min-w-0 break-words font-medium">{account.label}</span>
                          <Badge variant="outline">{vendorLabel}</Badge>
                          {account.is_default && (
                            <Badge variant="secondary">{t('manage:model_accounts.default_badge')}</Badge>
                          )}
                          {poolEnabled && account.shared && (
                            <Badge variant="secondary">{t('manage:model_accounts.shared_badge')}</Badge>
                          )}
                          {signInRequired ? (
                            <StatusPill tone="approval">{t('manage:model_accounts.status_sign_in_required')}</StatusPill>
                          ) : (
                            <StatusPill tone="done">{t('manage:model_accounts.status_active')}</StatusPill>
                          )}
                        </div>
                        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                          <p className="t-copy-sm break-words text-xs text-muted-foreground">
                            {t(isApiKey ? 'manage:model_accounts.added_at' : 'manage:model_accounts.linked_at', {
                              at: formatHubDateTime(account.created_at),
                            })}
                            {isByok && account.base_url ? ` · ${account.base_url}` : ''}
                          </p>
                          {usageLink && (
                            <a
                              href={usageLink.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              data-testid="model-account-usage-link"
                              className="inline-flex shrink-0 items-center gap-1 text-xs text-primary underline-offset-4 hover:underline"
                            >
                              {t(usageLink.labelKey)}
                              <ArrowUpRight className="size-3.5" aria-hidden />
                              <span className="sr-only">{t('manage:nav.opens_new_tab')}</span>
                            </a>
                          )}
                        </div>
                        {isByok && storedModels.length > 0 && result?.status !== 'ok' && (
                          <div className="flex min-w-0 flex-wrap items-center gap-1.5 pt-0.5">
                            {storedModels.slice(0, 4).map((mid) => (
                              <Badge key={mid} variant="outline" className="t-mono max-w-full truncate">
                                {mid}
                              </Badge>
                            ))}
                            {storedModels.length > 4 && (
                              <span className="text-xs text-muted-foreground">
                                {t('misc:connections.models.more_models', { count: storedModels.length - 4 })}
                              </span>
                            )}
                          </div>
                        )}
                        {poolEnabled && (account.shared || account.usage_limited_until) && (
                          <p className="t-copy-sm break-words text-xs text-muted-foreground">
                            {[
                              account.shared
                                ? account.pool_last_used_at
                                  ? t('manage:model_accounts.pool_last_used', {
                                      at: formatHubDateTime(account.pool_last_used_at),
                                    })
                                  : t('manage:model_accounts.pool_never_used')
                                : '',
                              account.usage_limited_until
                                ? t('manage:model_accounts.usage_limited', {
                                    at: formatHubDateTime(account.usage_limited_until),
                                  })
                                : '',
                            ].filter(Boolean).join(' · ')}
                          </p>
                        )}
                        {poolEnabled && !isApiKey && (
                          <label className="t-label-sm inline-flex min-h-8 cursor-pointer items-center gap-2 pt-0.5 sm:min-h-0">
                            <Switch
                              checked={account.shared}
                              disabled={working}
                              aria-label={t('manage:model_accounts.share_button', { account: account.label })}
                              onCheckedChange={(next: boolean) => void toggleShared(account, next)}
                            />
                            <span>{t('manage:model_accounts.share')}</span>
                          </label>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-2 sm:justify-end">
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-9 sm:h-7"
                          disabled={working || result?.status === 'testing'}
                          onClick={() => void testAccount(account)}
                        >
                          {result?.status === 'testing' ? (
                            <LoaderCircle className="size-3.5 animate-spin" aria-hidden />
                          ) : (
                            <CheckCircle2 className="size-3.5" aria-hidden />
                          )}
                          {result?.status === 'testing'
                            ? t('misc:connections.models.testing')
                            : t('misc:connections.models.test_button')}
                        </Button>
                        {!account.is_default && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="h-9 sm:h-7"
                            disabled={working}
                            onClick={() => void makeDefault(account)}
                          >
                            {t('manage:model_accounts.make_default')}
                          </Button>
                        )}
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="h-9 sm:h-7"
                          disabled={working}
                          aria-label={t('manage:model_accounts.rename_button', { account: account.label })}
                          onClick={() => {
                            setRenameTarget(account);
                            setRenameValue(account.label);
                            setRenameError('');
                          }}
                        >
                          {t('manage:model_accounts.rename')}
                        </Button>
                        {isApiKey && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="h-9 sm:h-7"
                            disabled={working}
                            onClick={() => {
                              setReplaceTarget(account);
                              setReplaceKey('');
                              setReplaceBaseUrl(account.base_url ?? '');
                              setReplaceModels(storedModels.join(', '));
                              setReplaceError('');
                            }}
                          >
                            {t('misc:connections.models.replace_key')}
                          </Button>
                        )}
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-9 text-crimson-fg hover:text-crimson-fg sm:h-7"
                          disabled={working}
                          aria-label={t('manage:model_accounts.remove_button', { account: account.label })}
                          onClick={() => setRemoveTarget(account)}
                        >
                          <Trash2 className="size-3.5" aria-hidden />
                          {t('manage:model_accounts.remove')}
                        </Button>
                      </div>
                    </div>

                    {result?.status === 'ok' && (
                      <div
                        className="flex min-w-0 flex-wrap items-center gap-2 rounded-lg border border-border bg-muted/40 px-3 py-2 text-xs"
                        data-testid="model-test-result"
                      >
                        <StatusPill tone="done">
                          {t('misc:connections.models.test_ok', { count: result.models.length })}
                        </StatusPill>
                        {result.models.slice(0, 6).map((item) => (
                          <Badge key={item.id} variant="outline" className="t-mono max-w-full truncate">
                            {item.id}
                          </Badge>
                        ))}
                        {result.models.length > 6 && (
                          <span className="text-muted-foreground">
                            {t('misc:connections.models.more_models', { count: result.models.length - 6 })}
                          </span>
                        )}
                      </div>
                    )}
                    {result?.status === 'error' && <ErrorNote>{result.message}</ErrorNote>}

                    {signInRequired && (
                      <div className="flex min-w-0 flex-col gap-2.5 rounded-lg border border-border bg-muted/40 p-3 sm:flex-row sm:items-center sm:justify-between">
                        <p className="t-copy-sm min-w-0 break-words text-xs text-muted-foreground">
                          {t('manage:model_accounts.sign_in_again_intro', {
                            reason: account.last_error_code ?? '—',
                          })}
                        </p>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="h-9 shrink-0 sm:h-7"
                          data-testid="reconnect-chatgpt-button"
                          onClick={() => openChatgptReconnectDialog(account.account_id)}
                        >
                          {t('misc:connections.models.chatgpt_device_reconnect')}
                        </Button>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {(hasChatgpt || poolEnabled) && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
              <span className="min-w-0 break-words">
                {poolEnabled ? t('manage:model_accounts.pool_note') : t('misc:connections.models.usage_note')}
              </span>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t('misc:connections.models.providers_title')}</CardTitle>
          <CardDescription>{t('misc:connections.models.providers_intro')}</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {PROVIDERS.map((item) => (
              <button
                key={item.id}
                type="button"
                data-testid={`provider-card-${item.id}`}
                onClick={() => openAddDialog(item.id)}
                className="flex min-w-0 flex-col items-start gap-1.5 rounded-lg border border-border bg-card p-3.5 text-left transition-colors outline-none hover:bg-muted/50 focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
              >
                <div className="flex w-full min-w-0 items-center justify-between gap-2">
                  <span className="truncate text-sm font-medium">
                    {t(`misc:connections.models.provider_${item.id}`)}
                  </span>
                  <Badge variant={item.mode === 'direct' ? 'secondary' : 'outline'}>
                    {t(`misc:connections.models.mode_${item.mode}`)}
                  </Badge>
                </div>
                <span className="t-copy-sm break-words text-xs text-muted-foreground">
                  {t(`misc:connections.models.provider_${item.id}_desc`)}
                </span>
              </button>
            ))}
          </div>
        </CardContent>
      </Card>

      {/* Add / Connect model account dialog */}
      <Dialog
        open={addOpen}
        onOpenChange={(open) => {
          setAddOpen(open);
          if (!open) {
            setNewKey('');
            setAddError('');
            resetDeviceFlow();
          }
        }}
      >
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{t('misc:connections.models.add_dialog_title')}</DialogTitle>
            <DialogDescription>{t('misc:connections.models.add_dialog_desc')}</DialogDescription>
          </DialogHeader>

          <Field>
            <FieldLabel htmlFor="connections-model-provider">
              {t('misc:connections.models.provider_label')}
            </FieldLabel>
            <Select
              value={provider}
              onValueChange={(value) => {
                if (typeof value === 'string') {
                  applyProviderDefaults(value as ProviderId);
                }
              }}
            >
              <SelectTrigger id="connections-model-provider" className="w-full">
                <SelectValue>{t(`misc:connections.models.provider_${provider}`)}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {PROVIDERS.map((item) => (
                  <SelectItem key={item.id} value={item.id}>
                    {t(`misc:connections.models.provider_${item.id}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          {provider === 'anthropic' ? (
            <form className="flex flex-col gap-4" onSubmit={(event) => void submitAddAnthropic(event)}>
              <Field>
                <FieldLabel htmlFor="connections-anthropic-label">
                  {t('manage:model_accounts.key_label')}
                </FieldLabel>
                <Input
                  id="connections-anthropic-label"
                  maxLength={LABEL_MAX_CHARS}
                  value={newLabel}
                  placeholder={t('manage:model_accounts.key_label_placeholder')}
                  readOnly={adding}
                  onChange={(event) => {
                    setNewLabel(event.target.value);
                    setAddError('');
                  }}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="connections-anthropic-key">
                  {t('manage:model_accounts.key_value')}
                </FieldLabel>
                <Input
                  id="connections-anthropic-key"
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={newKey}
                  placeholder="sk-ant-…"
                  aria-invalid={addError ? true : undefined}
                  aria-describedby={addError ? 'connections-anthropic-error' : undefined}
                  readOnly={adding}
                  onChange={(event) => {
                    setNewKey(event.target.value);
                    setAddError('');
                  }}
                />
                <FieldDescription>{t('manage:model_accounts.key_note')}</FieldDescription>
                {addError && <FieldError id="connections-anthropic-error">{addError}</FieldError>}
              </Field>
              <DialogFooter>
                <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                  {t('common:cancel')}
                </DialogClose>
                <Button type="submit" disabled={adding || !newKey.trim()}>
                  {adding ? t('misc:connections.models.saving') : t('manage:model_accounts.key_add')}
                </Button>
              </DialogFooter>
            </form>
          ) : provider === 'chatgpt' ? (
            <div className="flex min-w-0 flex-col gap-3">
              <p className="t-copy-sm break-words text-muted-foreground">
                {t('misc:connections.models.chatgpt_device_intro')}
              </p>

              {deviceError && <ErrorNote>{deviceError}</ErrorNote>}

              {deviceConnectedLabel ? (
                <div
                  className="flex min-w-0 items-center gap-2 rounded-lg border border-border bg-muted/40 p-4 text-sm"
                  data-testid="chatgpt-device-connected"
                >
                  <StatusPill tone="done">
                    {t('misc:connections.models.chatgpt_device_connected', {
                      account: deviceConnectedLabel,
                    })}
                  </StatusPill>
                </div>
              ) : deviceSession && !deviceExpired ? (
                <div className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-muted/40 p-4">
                  <div className="flex min-w-0 flex-col items-center gap-1.5 text-center">
                    <span className="text-xs font-medium text-muted-foreground">
                      {t('misc:connections.models.chatgpt_device_code_label')}
                    </span>
                    <code
                      data-testid="chatgpt-device-code"
                      className="t-mono max-w-full break-all rounded-md border border-border bg-card px-4 py-2 text-2xl font-semibold tracking-widest select-all"
                    >
                      {deviceSession.userCode}
                    </code>
                    <span className="text-xs text-muted-foreground">
                      {t('misc:connections.models.chatgpt_device_expires', {
                        time: formatDeviceCountdown((deviceSession.expiresAtMs - deviceNowMs) / 1000),
                      })}
                    </span>
                  </div>

                  <div className="flex min-w-0 flex-wrap items-center justify-center gap-2">
                    <Button
                      type="button"
                      size="sm"
                      onClick={handleCopyAndOpenChatgpt}
                    >
                      {t('misc:connections.models.chatgpt_device_copy_and_open')}
                      <ArrowUpRight className="size-3.5" aria-hidden />
                    </Button>
                    <ConnectionsCopyButton value={deviceSession.userCode} />
                  </div>

                  <p
                    className="t-copy-sm flex min-w-0 items-center justify-center gap-1.5 text-center text-xs text-muted-foreground"
                    role="status"
                  >
                    <LoaderCircle className="size-3.5 shrink-0 animate-spin" aria-hidden />
                    <span className="break-words">
                      {devicePollWarning || t('misc:connections.models.chatgpt_device_waiting')}
                    </span>
                  </p>
                </div>
              ) : deviceExpired ? (
                <div className="flex min-w-0 flex-col gap-3 rounded-lg border border-border bg-muted/40 p-4">
                  <p className="t-copy-sm break-words text-xs text-muted-foreground">
                    {t('misc:connections.models.chatgpt_device_expired')}
                  </p>
                  <div>
                    <Button
                      type="button"
                      size="sm"
                      disabled={deviceStarting}
                      data-testid="chatgpt-device-start"
                      onClick={() => void startDeviceFlow(deviceTargetAccountId ?? undefined)}
                    >
                      {deviceStarting && <LoaderCircle className="size-3.5 animate-spin" aria-hidden />}
                      {deviceStarting
                        ? t('misc:connections.models.chatgpt_device_starting')
                        : t('misc:connections.models.chatgpt_device_retry')}
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex min-w-0 flex-col gap-2">
                  <Button
                    type="button"
                    disabled={deviceStarting}
                    data-testid="chatgpt-device-start"
                    onClick={() => void startDeviceFlow(deviceTargetAccountId ?? undefined)}
                  >
                    {deviceStarting && <LoaderCircle className="size-4 animate-spin" aria-hidden />}
                    {deviceStarting
                      ? t('misc:connections.models.chatgpt_device_starting')
                      : t('misc:connections.models.chatgpt_device_start')}
                  </Button>
                </div>
              )}

              <p className="t-copy-sm break-words text-xs text-muted-foreground">
                {t('misc:connections.models.chatgpt_device_security_hint')}
              </p>
              <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                <a
                  href={CHATGPT_SECURITY_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
                >
                  {t('misc:connections.models.chatgpt_device_security_link')}
                  <ArrowUpRight className="size-3.5" aria-hidden />
                  <span className="sr-only">{t('manage:nav.opens_new_tab')}</span>
                </a>
                <a
                  href={CHATGPT_USAGE_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-xs text-primary underline-offset-4 hover:underline"
                >
                  {t('misc:connections.models.usage_link_chatgpt')}
                  <ArrowUpRight className="size-3.5" aria-hidden />
                  <span className="sr-only">{t('manage:nav.opens_new_tab')}</span>
                </a>
              </div>
              <DialogFooter>
                <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                  {t('common:close')}
                </DialogClose>
              </DialogFooter>
            </div>
          ) : (
            <form
              className="flex flex-col gap-4"
              data-testid="byok-provider-form"
              onSubmit={(event) => void submitAddByok(event)}
            >
              {provider === 'custom' && (
                <Field>
                  <FieldLabel htmlFor="connections-byok-slug">
                    {t('misc:connections.models.provider_slug_label')}
                  </FieldLabel>
                  <Input
                    id="connections-byok-slug"
                    autoComplete="off"
                    spellCheck={false}
                    value={customSlug}
                    placeholder={t('misc:connections.models.provider_slug_placeholder')}
                    readOnly={adding}
                    onChange={(event) => {
                      setCustomSlug(event.target.value);
                      setAddError('');
                    }}
                  />
                  <FieldDescription>{t('misc:connections.models.provider_slug_hint')}</FieldDescription>
                </Field>
              )}
              <Field>
                <FieldLabel htmlFor="connections-byok-label">
                  {t('manage:model_accounts.key_label')}
                </FieldLabel>
                <Input
                  id="connections-byok-label"
                  maxLength={LABEL_MAX_CHARS}
                  value={newLabel}
                  placeholder={t('manage:model_accounts.key_label_placeholder')}
                  readOnly={adding}
                  onChange={(event) => {
                    setNewLabel(event.target.value);
                    setAddError('');
                  }}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="connections-byok-key">
                  {t('manage:model_accounts.key_value')}
                </FieldLabel>
                <Input
                  id="connections-byok-key"
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={newKey}
                  placeholder={activeSpec.keyPlaceholder ?? 'sk-…'}
                  aria-invalid={addError ? true : undefined}
                  aria-describedby={addError ? 'connections-byok-error' : undefined}
                  readOnly={adding}
                  onChange={(event) => {
                    setNewKey(event.target.value);
                    setAddError('');
                  }}
                />
              </Field>
              <Field>
                <FieldLabel htmlFor="connections-byok-base-url">
                  {t('misc:connections.models.base_url_label')}
                </FieldLabel>
                <Input
                  id="connections-byok-base-url"
                  type="url"
                  autoComplete="off"
                  spellCheck={false}
                  value={newBaseUrl}
                  placeholder={t('misc:connections.models.base_url_placeholder')}
                  readOnly={adding}
                  onChange={(event) => {
                    setNewBaseUrl(event.target.value);
                    setAddError('');
                  }}
                />
                <FieldDescription>{t('misc:connections.models.base_url_hint')}</FieldDescription>
              </Field>
              <Field>
                <FieldLabel htmlFor="connections-byok-models">
                  {t('misc:connections.models.models_label')}
                </FieldLabel>
                <Input
                  id="connections-byok-models"
                  autoComplete="off"
                  spellCheck={false}
                  value={newModels}
                  placeholder={activeSpec.defaultModelsHint ?? t('misc:connections.models.models_placeholder')}
                  readOnly={adding}
                  onChange={(event) => {
                    setNewModels(event.target.value);
                    setAddError('');
                  }}
                />
                <FieldDescription>
                  {t('misc:connections.models.models_hint')} {t('misc:connections.models.key_note_byok')}
                </FieldDescription>
                {addError && <FieldError id="connections-byok-error">{addError}</FieldError>}
              </Field>
              <DialogFooter>
                <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                  {t('common:cancel')}
                </DialogClose>
                <Button type="submit" disabled={adding || !newKey.trim()}>
                  {adding ? t('misc:connections.models.saving') : t('misc:connections.models.save_and_verify')}
                </Button>
              </DialogFooter>
            </form>
          )}
        </DialogContent>
      </Dialog>

      {/* Rename account dialog */}
      <Dialog open={renameTarget !== null} onOpenChange={(open) => { if (!open) setRenameTarget(null); }}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t('manage:model_accounts.rename')}</DialogTitle>
            <DialogDescription>
              {renameTarget
                ? t('manage:model_accounts.rename_label', { account: renameTarget.label })
                : ''}
            </DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" onSubmit={(event) => void submitRename(event)}>
            <Field>
              <FieldLabel htmlFor="connections-rename-account">{t('common:name')}</FieldLabel>
              <Input
                id="connections-rename-account"
                maxLength={LABEL_MAX_CHARS}
                value={renameValue}
                readOnly={renaming}
                onChange={(event) => {
                  setRenameValue(event.target.value);
                  setRenameError('');
                }}
              />
              {renameError && <FieldError>{renameError}</FieldError>}
            </Field>
            <DialogFooter>
              <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                {t('common:cancel')}
              </DialogClose>
              <Button type="submit" disabled={renaming || !renameValue.trim()}>
                {t('common:save')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Replace API key / update BYOK settings dialog */}
      <Dialog
        open={replaceTarget !== null}
        onOpenChange={(open) => {
          if (!open) {
            setReplaceTarget(null);
            setReplaceKey('');
            setReplaceBaseUrl('');
            setReplaceModels('');
            setReplaceError('');
          }
        }}
      >
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>{t('misc:connections.models.replace_key_title')}</DialogTitle>
            <DialogDescription>
              {replaceTarget
                ? t('misc:connections.models.replace_key_desc', { account: replaceTarget.label })
                : ''}
            </DialogDescription>
          </DialogHeader>
          <form className="flex flex-col gap-4" onSubmit={(event) => void submitReplaceKey(event)}>
            <Field>
              <FieldLabel htmlFor="connections-replace-key">
                {t('manage:model_accounts.key_value')}
              </FieldLabel>
              <Input
                id="connections-replace-key"
                type="password"
                autoComplete="off"
                spellCheck={false}
                value={replaceKey}
                placeholder={replaceTarget?.vendor === 'anthropic_api_key' ? 'sk-ant-…' : 'sk-…'}
                readOnly={replacing}
                onChange={(event) => {
                  setReplaceKey(event.target.value);
                  setReplaceError('');
                }}
              />
            </Field>
            {replaceTarget?.vendor === 'byok_api_key' && (
              <>
                <Field>
                  <FieldLabel htmlFor="connections-replace-base-url">
                    {t('misc:connections.models.base_url_label')}
                  </FieldLabel>
                  <Input
                    id="connections-replace-base-url"
                    type="url"
                    autoComplete="off"
                    spellCheck={false}
                    value={replaceBaseUrl}
                    placeholder={t('misc:connections.models.base_url_placeholder')}
                    readOnly={replacing}
                    onChange={(event) => {
                      setReplaceBaseUrl(event.target.value);
                      setReplaceError('');
                    }}
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="connections-replace-models">
                    {t('misc:connections.models.models_label')}
                  </FieldLabel>
                  <Input
                    id="connections-replace-models"
                    autoComplete="off"
                    spellCheck={false}
                    value={replaceModels}
                    placeholder={t('misc:connections.models.models_placeholder')}
                    readOnly={replacing}
                    onChange={(event) => {
                      setReplaceModels(event.target.value);
                      setReplaceError('');
                    }}
                  />
                </Field>
              </>
            )}
            {replaceError && <FieldError>{replaceError}</FieldError>}
            <DialogFooter>
              <DialogClose render={(props) => <Button {...(props as React.ComponentProps<typeof Button>)} variant="outline" />}>
                {t('common:cancel')}
              </DialogClose>
              <Button
                type="submit"
                disabled={
                  replacing
                  || (replaceTarget?.vendor === 'byok_api_key'
                    ? !replaceKey.trim() && !replaceBaseUrl.trim() && !replaceModels.trim()
                    : !replaceKey.trim())
                }
              >
                {replacing ? t('misc:connections.models.saving') : t('common:save')}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      {/* Remove confirmation AlertDialog */}
      <AlertDialog open={removeTarget !== null} onOpenChange={(open) => { if (!open) setRemoveTarget(null); }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {removeTarget
                ? t('manage:model_accounts.remove_title', { account: removeTarget.label })
                : ''}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {removeTarget
                ? [
                    t(
                      removeTarget.vendor === 'anthropic_api_key'
                        ? 'manage:model_accounts.remove_description_api_key'
                        : removeTarget.vendor === 'byok_api_key'
                          ? 'manage:model_accounts.remove_description_byok_key'
                          : 'manage:model_accounts.remove_description',
                    ),
                    removeTarget.is_default ? t('manage:model_accounts.remove_default') : '',
                  ].filter(Boolean).join(' ')
                : ''}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('common:cancel')}</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => void confirmRemove()}>
              {t('manage:model_accounts.remove_action')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
