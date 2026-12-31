import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { toast } from 'sonner';
import { listSessionModels, setSessionModel } from '../../api';
import type { SessionModelOption } from '../../types';
import { localizeDisplayText } from '../../utils/format';
import { formatModelDisplayLabel } from '../components/ModelPickerPill';

export function useSessionModelControl({
  sessionId,
  initialModel,
  isAgentChat,
  lifecycleState,
  isTerminated,
  isWorking,
  isSending,
  hasPendingInteraction,
  onModelChanged,
}: {
  sessionId: string;
  initialModel: string | null | undefined;
  isAgentChat: boolean;
  lifecycleState: string;
  isTerminated: boolean;
  isWorking: boolean;
  isSending: boolean;
  hasPendingInteraction: boolean;
  onModelChanged?: () => void;
}) {
  const { t } = useTranslation();
  const [currentModel, setCurrentModel] = useState<string>(initialModel ?? '');
  const [defaultModel, setDefaultModel] = useState<string | null>(null);
  const [models, setModels] = useState<SessionModelOption[]>([]);
  const [allowCustom, setAllowCustom] = useState(false);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [serverCanSwitch, setServerCanSwitch] = useState<boolean>(true);
  const [modelSwitching, setModelSwitching] = useState(false);
  const reqSeqRef = useRef(0);

  useEffect(() => {
    setCurrentModel(initialModel ?? '');
  }, [initialModel]);

  const reloadModels = useCallback(async () => {
    if (!isAgentChat || isTerminated || !sessionId) return;
    const seq = ++reqSeqRef.current;
    setModelsLoading(true);
    try {
      const data = await listSessionModels(sessionId);
      if (seq !== reqSeqRef.current) return;
      setModels(Array.isArray(data.models) ? data.models : []);
      setDefaultModel(data.default_model ?? null);
      setAllowCustom(Boolean(data.allow_custom));
      setServerCanSwitch(data.can_switch !== false);
      setModelsError(data.models_error ? localizeDisplayText(data.models_error) : null);
      if (data.current_model) {
        setCurrentModel(data.current_model);
      }
    } catch (err) {
      if (seq !== reqSeqRef.current) return;
      setModelsError(localizeDisplayText((err as Error).message));
    } finally {
      if (seq === reqSeqRef.current) {
        setModelsLoading(false);
      }
    }
  }, [isAgentChat, isTerminated, sessionId]);

  useEffect(() => {
    if (!isAgentChat || isTerminated || !sessionId) return;
    void reloadModels();
  }, [isAgentChat, isTerminated, reloadModels, sessionId]);

  const isBusy = lifecycleState === 'creating' || isWorking || isSending || hasPendingInteraction;
  const canSwitchModel = isAgentChat && !isTerminated && serverCanSwitch && !isBusy && !modelSwitching;

  const selectModel = useCallback(async (rawNext: string) => {
    const next = rawNext.trim();
    if (!canSwitchModel || !next || next === currentModel) return;
    setModelSwitching(true);
    try {
      const updated = await setSessionModel(sessionId, next);
      const displayName = formatModelDisplayLabel(updated.model_name, models);
      setCurrentModel(updated.model_name);
      setModels((prev) => (
        prev.some((m) => m.id === updated.model_name)
          ? prev
          : [{ id: updated.model_name, display_name: formatModelDisplayLabel(updated.model_name, prev) }, ...prev]
      ));
      toast.success(t('chat:model_picker.switched', { model: displayName }));
      onModelChanged?.();
    } catch (err) {
      toast.error(t('chat:model_picker.switch_failed'), {
        description: localizeDisplayText((err as Error).message),
      });
    } finally {
      setModelSwitching(false);
    }
  }, [canSwitchModel, currentModel, models, onModelChanged, sessionId, t]);

  return {
    currentModel: currentModel || null,
    defaultModel,
    models,
    allowCustom,
    modelsError,
    modelsLoading,
    canSwitchModel,
    isBusy,
    modelSwitching,
    selectModel,
    reloadModels,
  };
}
