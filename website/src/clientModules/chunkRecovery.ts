/**
 * Recovers from stale SPA chunk references after a static site deployment.
 *
 * When a reader leaves a tab open across a deploy, clicking a navigation link
 * can request a hashed JS or CSS chunk that is absent from the host.
 * Reloading once fetches the current HTML and chunk manifest, while a short
 * sessionStorage cooldown prevents reload loops on genuine network outages.
 */

const RECOVERY_STORAGE_KEY = 'astrabox:chunk-recovery-ts';
const RECOVERY_COOLDOWN_MS = 15_000;
const INSTALLED_FLAG = '__astraboxChunkRecoveryInstalled__';

const CHUNK_ERROR_PATTERNS = [
  /ChunkLoadError/i,
  /Loading chunk \S+ failed/i,
  /Loading CSS chunk \S+ failed/i,
  /Failed to fetch dynamically imported module/i,
  /error loading dynamically imported module/i,
  /Importing a module script failed/i,
];

function isChunkErrorText(value: string): boolean {
  return CHUNK_ERROR_PATTERNS.some((pattern) => pattern.test(value));
}

function errorMessageFromReason(reason: unknown): string {
  if (typeof reason === 'string') {
    return reason;
  }
  if (reason && typeof reason === 'object') {
    const name = 'name' in reason && typeof reason.name === 'string' ? reason.name : '';
    const message =
      'message' in reason && typeof reason.message === 'string' ? reason.message : '';
    return `${name} ${message}`.trim();
  }
  return '';
}

function isSameOriginAssetUrl(rawUrl: string): boolean {
  if (!rawUrl) {
    return false;
  }
  try {
    const parsed = new URL(rawUrl, window.location.href);
    return parsed.origin === window.location.origin && parsed.pathname.includes('/assets/');
  } catch {
    return false;
  }
}

function isStaleAssetErrorEvent(event: Event): boolean {
  const target = event.target;
  if (target instanceof HTMLScriptElement && isSameOriginAssetUrl(target.src)) {
    return true;
  }
  if (
    target instanceof HTMLLinkElement &&
    (target.rel === 'stylesheet' || target.rel === 'preload' || target.rel === 'modulepreload') &&
    isSameOriginAssetUrl(target.href)
  ) {
    return true;
  }
  if (event instanceof ErrorEvent) {
    const combined = `${event.message ?? ''} ${errorMessageFromReason(event.error)}`.trim();
    return isChunkErrorText(combined);
  }
  return false;
}

function triggerOneShotReload(): void {
  try {
    const now = Date.now();
    const lastAttemptRaw = window.sessionStorage.getItem(RECOVERY_STORAGE_KEY);
    const lastAttempt = lastAttemptRaw ? Number(lastAttemptRaw) : 0;
    if (Number.isFinite(lastAttempt) && lastAttempt > 0 && now - lastAttempt < RECOVERY_COOLDOWN_MS) {
      return;
    }
    window.sessionStorage.setItem(RECOVERY_STORAGE_KEY, String(now));
  } catch {
    // Without per-tab storage, reloading could loop indefinitely.
    return;
  }
  window.location.reload();
}

function installChunkRecovery(): void {
  if (typeof window === 'undefined') {
    return;
  }
  const win = window as Window & {[INSTALLED_FLAG]?: boolean};
  if (win[INSTALLED_FLAG]) {
    return;
  }
  win[INSTALLED_FLAG] = true;

  // Resource load errors do not bubble, so capture is required for <script> and <link>.
  window.addEventListener(
    'error',
    (event) => {
      if (isStaleAssetErrorEvent(event)) {
        triggerOneShotReload();
      }
    },
    true,
  );

  window.addEventListener('unhandledrejection', (event) => {
    if (isChunkErrorText(errorMessageFromReason(event.reason))) {
      triggerOneShotReload();
    }
  });
}

installChunkRecovery();

export {};
