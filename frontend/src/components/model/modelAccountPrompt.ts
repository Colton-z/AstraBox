export const MODEL_ACCOUNT_PROMPT_CODES = new Set([
  'MODEL_ACCOUNT_REQUIRED',
  'MODEL_ACCOUNT_SIGN_IN_REQUIRED',
  'MODEL_ACCOUNT_API_KEY_REJECTED',
  'MODEL_ACCOUNT_PLAN_USAGE_NOT_ENABLED',
]);

export const MODEL_ACCOUNT_PROMPT_DOM_EVENT = 'astrabox:model-account-required';

export interface ModelAccountPromptEvent {
  status: number;
  code: string;
  message?: string;
}

export function isModelAccountPromptCode(code?: string | null): boolean {
  const normalized = String(code ?? '').trim().toUpperCase();
  return MODEL_ACCOUNT_PROMPT_CODES.has(normalized);
}

export function isModelAccountPromptError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const candidate = err as { code?: unknown; message?: unknown };
  if (typeof candidate.code === 'string' && isModelAccountPromptCode(candidate.code)) {
    return true;
  }
  if (typeof candidate.message === 'string') {
    return /MODEL_ACCOUNT_(REQUIRED|SIGN_IN_REQUIRED|PLAN_USAGE_NOT_ENABLED)/i.test(candidate.message);
  }
  return false;
}

type PromptListener = (event: ModelAccountPromptEvent) => void;
const listeners = new Set<PromptListener>();

export function onModelAccountPrompt(listener: PromptListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function emitModelAccountPrompt(event: {
  status: number;
  code: string;
  message?: string;
}): void {
  const normalized: ModelAccountPromptEvent = {
    status: event.status,
    code: String(event.code || `HTTP_${event.status}`).trim().toUpperCase(),
    message: event.message,
  };
  for (const listener of listeners) {
    listener(normalized);
  }
  if (
    typeof window !== 'undefined'
    && typeof window.dispatchEvent === 'function'
    && typeof CustomEvent === 'function'
  ) {
    window.dispatchEvent(
      new CustomEvent<ModelAccountPromptEvent>(MODEL_ACCOUNT_PROMPT_DOM_EVENT, {
        detail: normalized,
      }),
    );
  }
}
