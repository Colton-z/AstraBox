export const QUOTA_ERROR_CODES = new Set([
  'QUOTA_EXCEEDED',
  'CREDITS_EXHAUSTED',
  'CONCURRENT_SANDBOX_LIMIT',
]);

export const QUOTA_EXCEEDED_DOM_EVENT = 'astrabox:quota-exceeded';

export interface QuotaExceededEvent {
  status: number;
  code: string;
  billingUrl: string | null;
}

export function isQuotaError(status: number, code?: string | null): boolean {
  if (status === 402) return true;
  const normalized = String(code ?? '').trim().toUpperCase();
  return QUOTA_ERROR_CODES.has(normalized);
}

/**
 * Accepts only same-origin relative paths starting with a single `/`.
 * Rejects protocol-relative URLs (`//`), backslashes (`/\`), external origins,
 * non-HTTP schemes (`javascript:`, `data:`), and control characters.
 */
export function sanitizeSafeBillingUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 2000) return null;
  if (!trimmed.startsWith('/') || trimmed.startsWith('//')) return null;
  if (trimmed.includes('\\') || /[\x00-\x20\x7f]/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed, 'https://same-origin.invalid');
    if (parsed.origin !== 'https://same-origin.invalid') return null;
    if (!parsed.pathname.startsWith('/') || parsed.pathname.startsWith('//')) return null;
  } catch {
    return null;
  }
  return trimmed;
}

export function extractBillingUrlFromPayload(payload: unknown): string | null {
  if (!payload || typeof payload !== 'object') return null;
  const root = payload as Record<string, unknown>;
  const error = root.error && typeof root.error === 'object'
    ? (root.error as Record<string, unknown>)
    : null;
  const evidence = error?.evidence && typeof error.evidence === 'object'
    ? (error.evidence as Record<string, unknown>)
    : null;
  const data = root.data && typeof root.data === 'object'
    ? (root.data as Record<string, unknown>)
    : null;

  for (const candidate of [
    evidence?.billing_url,
    error?.billing_url,
    data?.billing_url,
    root.billing_url,
  ]) {
    const safe = sanitizeSafeBillingUrl(candidate);
    if (safe) return safe;
  }
  return null;
}

type QuotaListener = (event: QuotaExceededEvent) => void;
const listeners = new Set<QuotaListener>();

export function onQuotaExceeded(listener: QuotaListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function emitQuotaExceeded(event: {
  status: number;
  code: string;
  billingUrl?: string | null;
}): void {
  const normalized: QuotaExceededEvent = {
    status: event.status,
    code: String(event.code || `HTTP_${event.status}`).trim().toUpperCase(),
    billingUrl: sanitizeSafeBillingUrl(event.billingUrl),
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
      new CustomEvent<QuotaExceededEvent>(QUOTA_EXCEEDED_DOM_EVENT, { detail: normalized }),
    );
  }
}
