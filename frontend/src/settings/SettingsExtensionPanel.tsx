import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ExternalLink, LoaderCircle, RefreshCw } from 'lucide-react';

import { ErrorNote } from '@/components/shell';
import { Button, buttonVariants } from '@/components/ui/button';

export type SettingsExtensionMountProps = {
  section: string;
  subTab?: string | null;
  lang: 'en' | 'zh';
  theme: 'light' | 'dark';
  search: string;
  onNavigateSection: (section: string, subTab?: string) => void;
  onClose: () => void;
};

export type SettingsExtensionHandle = {
  update: (next: SettingsExtensionMountProps) => void;
  unmount: () => void;
};

export type SettingsExtensionModule = {
  mountSettingsPanel: (
    container: HTMLElement,
    props: SettingsExtensionMountProps,
  ) => SettingsExtensionHandle;
};

const STYLESHEET_LOAD_TIMEOUT_MS = 2000;
const moduleCache = new Map<string, Promise<SettingsExtensionModule>>();
const resolvedModuleCache = new Map<string, SettingsExtensionModule>();
const stylesheetCache = new Map<string, Promise<void>>();

function findExtensionStylesheet(cssUrl: string): HTMLLinkElement | null {
  if (typeof document === 'undefined') return null;
  const existing = document.head.querySelectorAll('link[data-astrabox-settings-ext-css]');
  for (const node of existing) {
    if (node instanceof HTMLLinkElement && node.getAttribute('href') === cssUrl) {
      return node;
    }
  }
  return null;
}

function isStylesheetLoaded(cssUrl: string | undefined): boolean {
  if (!cssUrl || typeof document === 'undefined') return true;
  return Boolean(findExtensionStylesheet(cssUrl)?.sheet);
}

/**
 * Ensure the extension stylesheet is appended once and wait until it loads
 * (or fails / hits the safety timeout) so panels never flash unstyled.
 */
export function ensureStylesheetLoaded(cssUrl: string | undefined): Promise<void> {
  if (!cssUrl || typeof document === 'undefined') return Promise.resolve();
  const existing = findExtensionStylesheet(cssUrl);
  if (existing?.sheet) return Promise.resolve();
  if (existing) {
    const cached = stylesheetCache.get(cssUrl);
    if (cached) return cached;
  } else {
    stylesheetCache.delete(cssUrl);
  }

  const link = existing ?? document.createElement('link');
  const pending = new Promise<void>((resolve) => {
    let settled = false;
    const finish = (outcome: 'load' | 'error' | 'timeout') => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      link.removeEventListener('load', onLoad);
      link.removeEventListener('error', onError);
      if (outcome !== 'load') {
        stylesheetCache.delete(cssUrl);
      }
      if (outcome === 'error' && link.parentNode) {
        link.remove();
      }
      resolve();
    };
    const onLoad = () => finish('load');
    const onError = () => finish('error');
    const timer = window.setTimeout(() => finish('timeout'), STYLESHEET_LOAD_TIMEOUT_MS);
    link.addEventListener('load', onLoad);
    link.addEventListener('error', onError);
  });

  stylesheetCache.set(cssUrl, pending);
  if (!existing) {
    link.rel = 'stylesheet';
    link.href = cssUrl;
    link.setAttribute('data-astrabox-settings-ext-css', '');
    document.head.appendChild(link);
  }
  return pending;
}

function defaultLoadModule(scriptUrl: string): Promise<SettingsExtensionModule> {
  const cached = moduleCache.get(scriptUrl);
  if (cached) return cached;
  const pending = import(/* @vite-ignore */ scriptUrl)
    .then((mod: unknown) => {
      const candidate = mod as Partial<SettingsExtensionModule> | null | undefined;
      if (!candidate || typeof candidate.mountSettingsPanel !== 'function') {
        throw new Error('Settings extension module does not export mountSettingsPanel.');
      }
      const typed = candidate as SettingsExtensionModule;
      resolvedModuleCache.set(scriptUrl, typed);
      return typed;
    })
    .catch((err) => {
      moduleCache.delete(scriptUrl);
      resolvedModuleCache.delete(scriptUrl);
      throw err;
    });
  moduleCache.set(scriptUrl, pending);
  return pending;
}

/**
 * Warm both the extension stylesheet and ESM module in the background once
 * session metadata declares them so opening an extension settings tab is instant.
 */
export function preloadSettingsExtension(extension: {
  script_url: string;
  css_url?: string;
}): void {
  if (extension.css_url) {
    void ensureStylesheetLoaded(extension.css_url);
  }
  void defaultLoadModule(extension.script_url).catch(() => {});
}

export function SettingsExtensionPanel({
  scriptUrl,
  cssUrl,
  section,
  subTab,
  lang,
  theme,
  search,
  onNavigateSection,
  onClose,
  fallbackUrl,
  loadModule = defaultLoadModule,
}: SettingsExtensionMountProps & {
  scriptUrl: string;
  cssUrl?: string;
  fallbackUrl?: string;
  loadModule?: (url: string) => Promise<SettingsExtensionModule>;
}) {
  const { t } = useTranslation();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<SettingsExtensionHandle | null>(null);
  const lastPushedRef = useRef<SettingsExtensionMountProps | null>(null);
  const syncReadyModule =
    loadModule === defaultLoadModule && isStylesheetLoaded(cssUrl)
      ? resolvedModuleCache.get(scriptUrl)
      : undefined;
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>(
    syncReadyModule ? 'ready' : 'loading',
  );
  const [attempt, setAttempt] = useState(0);

  const latestPropsRef = useRef<SettingsExtensionMountProps>({
    section,
    subTab,
    lang,
    theme,
    search,
    onNavigateSection,
    onClose,
  });
  latestPropsRef.current = {
    section,
    subTab,
    lang,
    theme,
    search,
    onNavigateSection,
    onClose,
  };

  useLayoutEffect(() => {
    let cancelled = false;
    const mountResolved = (mod: SettingsExtensionModule) => {
      if (cancelled) return;
      const container = containerRef.current;
      if (!container) return;
      const initialProps = latestPropsRef.current;
      const handle = mod.mountSettingsPanel(container, initialProps);
      handleRef.current = handle;
      lastPushedRef.current = initialProps;
      setStatus('ready');
    };

    const cachedMod =
      loadModule === defaultLoadModule && isStylesheetLoaded(cssUrl)
        ? resolvedModuleCache.get(scriptUrl)
        : undefined;
    if (cachedMod && containerRef.current) {
      mountResolved(cachedMod);
    } else {
      setStatus('loading');
      void Promise.all([loadModule(scriptUrl), ensureStylesheetLoaded(cssUrl)])
        .then(([mod]) => {
          mountResolved(mod);
        })
        .catch(() => {
          if (!cancelled) setStatus('error');
        });
    }

    return () => {
      cancelled = true;
      const handle = handleRef.current;
      handleRef.current = null;
      lastPushedRef.current = null;
      if (handle && typeof handle.unmount === 'function') {
        handle.unmount();
      }
      if (containerRef.current) {
        containerRef.current.replaceChildren();
      }
    };
  }, [scriptUrl, cssUrl, loadModule, attempt]);

  useEffect(() => {
    const handle = handleRef.current;
    if (status !== 'ready' || !handle || typeof handle.update !== 'function') return;
    const prev = lastPushedRef.current;
    if (
      prev
      && prev.section === section
      && prev.subTab === subTab
      && prev.lang === lang
      && prev.theme === theme
      && prev.search === search
      && prev.onNavigateSection === onNavigateSection
      && prev.onClose === onClose
    ) {
      return;
    }
    const next: SettingsExtensionMountProps = {
      section,
      subTab,
      lang,
      theme,
      search,
      onNavigateSection,
      onClose,
    };
    lastPushedRef.current = next;
    handle.update(next);
  }, [status, section, subTab, lang, theme, search, onNavigateSection, onClose]);

  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="settings-extension-panel">
      {status === 'loading' && (
        <div
          role="status"
          data-testid="settings-extension-loading"
          className="flex items-center gap-2 py-8 text-sm text-muted-foreground"
        >
          <LoaderCircle className="size-4 animate-spin" aria-hidden />
          {t('shell:settings_modal.extension.loading')}
        </div>
      )}

      {status === 'error' && (
        <div data-testid="settings-extension-error">
          <ErrorNote
            title={t('shell:settings_modal.extension.error_title')}
            className="p-4"
          >
            <div className="flex flex-col gap-3">
              <p className="t-copy-sm text-muted-foreground">{t('shell:settings_modal.extension.error_desc')}</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-10 md:h-8"
                  onClick={() => setAttempt((prev) => prev + 1)}
                >
                  <RefreshCw className="size-3.5" aria-hidden />
                  {t('shell:settings_modal.extension.retry')}
                </Button>
                {fallbackUrl && (
                  <a
                    href={fallbackUrl}
                    data-testid="settings-extension-fallback-link"
                    className={buttonVariants({
                      variant: 'default',
                      size: 'sm',
                      className: 'h-10 md:h-8',
                    })}
                  >
                    <ExternalLink className="size-3.5" aria-hidden />
                    {t('shell:settings_modal.extension.open_fallback')}
                  </a>
                )}
              </div>
            </div>
          </ErrorNote>
        </div>
      )}

      <div
        ref={containerRef}
        data-testid="settings-extension-mount"
        className={status === 'ready' ? 'min-w-0' : 'hidden'}
      />
    </div>
  );
}
