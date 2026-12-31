import { Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { useTheme } from 'next-themes';
import { consoleExtension } from '@astrabox/console-extension';

import type { AuthProbe, CloudAppExtension } from '@/api';
import { ErrorNote } from '@/components/shell';
import { useAuthProbe } from '@/hooks/useAuthProbe';
import { ensureStylesheetLoaded } from '@/settings/SettingsExtensionPanel';

export type ExtensionPageMountProps = {
  pathname: string;
  search: string;
  lang: 'en' | 'zh';
  setLang: (lang: 'en' | 'zh') => void;
  theme: 'light' | 'dark';
  setTheme: (theme: 'light' | 'dark') => void;
  probe: AuthProbe | null;
  navigate: (to: string, opts?: { replace?: boolean }) => void;
  refreshAuth: () => Promise<AuthProbe>;
};

export type ExtensionBannerMountProps = {
  pathname: string;
  lang: 'en' | 'zh';
  theme: 'light' | 'dark';
  navigate: (to: string, opts?: { replace?: boolean }) => void;
};

export type ExtensionHandle<P> = {
  update: (next: P) => void;
  unmount: () => void;
};

export type RuntimeExtensionModule = {
  mountCloudPage: (
    container: HTMLElement,
    props: ExtensionPageMountProps,
  ) => ExtensionHandle<ExtensionPageMountProps>;
  mountGuestBanner?: (
    container: HTMLElement,
    props: ExtensionBannerMountProps,
  ) => ExtensionHandle<ExtensionBannerMountProps>;
  ensureAnonymousSession?: () => Promise<boolean>;
  signOut?: () => Promise<void>;
};

const moduleCache = new Map<string, Promise<RuntimeExtensionModule>>();
const resolvedModuleCache = new Map<string, RuntimeExtensionModule>();

export function matchesExtensionRoute(pathname: string, prefixes: string[]): boolean {
  const normalized = pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname || '/';
  return prefixes.some((raw) => {
    const prefix = raw.length > 1 ? raw.replace(/\/+$/, '') : raw;
    return normalized === prefix || (prefix !== '/' && normalized.startsWith(`${prefix}/`));
  });
}

function loadRuntimeExtension(
  scriptUrl: string,
  cssUrl?: string,
): Promise<RuntimeExtensionModule> {
  if (cssUrl) {
    void ensureStylesheetLoaded(cssUrl);
  }
  const existing = moduleCache.get(scriptUrl);
  if (existing) return existing;
  const pending = import(/* @vite-ignore */ scriptUrl)
    .then((mod: unknown) => {
      const candidate = mod as Partial<RuntimeExtensionModule> | null | undefined;
      if (!candidate || typeof candidate.mountCloudPage !== 'function') {
        throw new Error('Runtime extension module does not export mountCloudPage.');
      }
      const typed = candidate as RuntimeExtensionModule;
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

export function preloadRuntimeExtension(ext: CloudAppExtension | undefined): void {
  if (!ext || ext.bundled || consoleExtension.isBuiltIn) return;
  if (ext.css_url) void ensureStylesheetLoaded(ext.css_url);
  void loadRuntimeExtension(ext.script_url, ext.css_url).catch(() => {});
}

export async function triggerExtensionAnonymousSession(ext?: CloudAppExtension): Promise<boolean> {
  if (consoleExtension.isBuiltIn && typeof consoleExtension.ensureAnonymousSession === 'function') {
    return consoleExtension.ensureAnonymousSession();
  }
  if (!ext || ext.bundled) return false;
  const mod = await loadRuntimeExtension(ext.script_url, ext.css_url);
  if (typeof mod.ensureAnonymousSession !== 'function') return false;
  return mod.ensureAnonymousSession();
}

export async function triggerExtensionSignOut(ext: CloudAppExtension | undefined): Promise<void> {
  if (consoleExtension.isBuiltIn && typeof consoleExtension.signOut === 'function') {
    await consoleExtension.signOut();
    return;
  }
  if (!ext || ext.bundled) return;
  const mod = await loadRuntimeExtension(ext.script_url, ext.css_url);
  if (typeof mod.signOut === 'function') {
    await mod.signOut();
  }
}

export function getRuntimeExtensionFromProbe(probe: AuthProbe | null): CloudAppExtension | undefined {
  if (!probe) return undefined;
  if (probe.mode === 'signed-in' || probe.mode === 'guest' || probe.mode === 'signed-out') {
    return probe.cloud_extension;
  }
  return undefined;
}

function normalizeLang(raw: string | undefined): 'en' | 'zh' {
  return (raw || '').toLowerCase().startsWith('zh') ? 'zh' : 'en';
}

export function ExtensionPageHost({ extension }: { extension?: CloudAppExtension }) {
  const location = useLocation();
  const navigateRouter = useNavigate();
  const { i18n } = useTranslation();
  const { resolvedTheme, setTheme } = useTheme();
  const { probe, refresh } = useAuthProbe();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<ExtensionHandle<ExtensionPageMountProps> | null>(null);
  const [error, setError] = useState<string | null>(null);

  const lang = normalizeLang(i18n.resolvedLanguage ?? i18n.language);
  const theme: 'light' | 'dark' = resolvedTheme === 'dark' ? 'dark' : 'light';
  const useBuiltIn = consoleExtension.isBuiltIn && typeof consoleExtension.renderPage === 'function';

  const buildProps = (): ExtensionPageMountProps => ({
    pathname: location.pathname,
    search: location.search,
    lang,
    setLang: (next) => { void i18n.changeLanguage(next); },
    theme,
    setTheme: (next) => setTheme(next),
    probe,
    navigate: (to, opts) => {
      if (to.startsWith('http://') || to.startsWith('https://')) {
        window.location.assign(to);
        return;
      }
      navigateRouter(to, { replace: opts?.replace });
    },
    refreshAuth: refresh,
  });

  const latestPropsRef = useRef<ExtensionPageMountProps>(buildProps());
  latestPropsRef.current = buildProps();

  useEffect(() => {
    if (useBuiltIn || !extension || extension.bundled) return;
    let active = true;
    const mount = async () => {
      try {
        await ensureStylesheetLoaded(extension.css_url);
        const mod = await loadRuntimeExtension(extension.script_url, extension.css_url);
        if (!active || !containerRef.current) return;
        setError(null);
        handleRef.current = mod.mountCloudPage(containerRef.current, latestPropsRef.current);
      } catch (err) {
        if (!active) return;
        setError(err instanceof Error ? err.message : 'Failed to load extension page.');
      }
    };
    void mount();
    return () => {
      active = false;
      handleRef.current?.unmount();
      handleRef.current = null;
    };
  }, [useBuiltIn, extension?.script_url, extension?.css_url, extension?.bundled]);

  useLayoutEffect(() => {
    if (!useBuiltIn) handleRef.current?.update(latestPropsRef.current);
  }, [useBuiltIn, location.pathname, location.search, lang, theme, probe]);

  if (useBuiltIn) {
    const rendered = consoleExtension.renderPage!(buildProps());
    return (
      <Suspense fallback={<div className="min-h-dvh bg-background" aria-busy="true" />}>
        {rendered}
      </Suspense>
    );
  }

  if (error) {
    return (
      <main className="flex min-h-dvh flex-col items-center justify-center bg-background p-6 text-center">
        <ErrorNote>{error}</ErrorNote>
        <button
          type="button"
          className="mt-4 rounded-md border px-3 py-1.5 text-sm"
          onClick={() => window.location.reload()}
        >
          Reload
        </button>
      </main>
    );
  }

  return <div ref={containerRef} className="astrabox-extension-page-root min-h-dvh bg-background" />;
}

export function ExtensionBannerHost() {
  const location = useLocation();
  const navigateRouter = useNavigate();
  const { i18n } = useTranslation();
  const { resolvedTheme } = useTheme();
  const { probe } = useAuthProbe();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<ExtensionHandle<ExtensionBannerMountProps> | null>(null);

  const extension = probe?.mode === 'guest' && probe.cloud_extension?.has_guest_banner
    ? probe.cloud_extension
    : undefined;
  const lang = normalizeLang(i18n.resolvedLanguage ?? i18n.language);
  const theme: 'light' | 'dark' = resolvedTheme === 'dark' ? 'dark' : 'light';
  const BuiltInBanner = consoleExtension.isBuiltIn ? consoleExtension.GuestBanner : undefined;

  const latestPropsRef = useRef<ExtensionBannerMountProps>({
    pathname: location.pathname,
    lang,
    theme,
    navigate: (to, opts) => navigateRouter(to, { replace: opts?.replace }),
  });
  latestPropsRef.current = {
    pathname: location.pathname,
    lang,
    theme,
    navigate: (to, opts) => navigateRouter(to, { replace: opts?.replace }),
  };

  useEffect(() => {
    if (BuiltInBanner || !extension || extension.bundled) {
      handleRef.current?.unmount();
      handleRef.current = null;
      return;
    }
    let active = true;
    void (async () => {
      try {
        await ensureStylesheetLoaded(extension.css_url);
        const mod = await loadRuntimeExtension(extension.script_url, extension.css_url);
        if (!active || !containerRef.current || typeof mod.mountGuestBanner !== 'function') return;
        handleRef.current = mod.mountGuestBanner(containerRef.current, latestPropsRef.current);
      } catch {
        // Guest banner is non-critical UI.
      }
    })();
    return () => {
      active = false;
      handleRef.current?.unmount();
      handleRef.current = null;
    };
  }, [BuiltInBanner, extension?.script_url, extension?.css_url, extension?.bundled]);

  useLayoutEffect(() => {
    if (!BuiltInBanner) handleRef.current?.update(latestPropsRef.current);
  }, [BuiltInBanner, location.pathname, lang, theme]);

  if (!extension) return null;
  if (BuiltInBanner) {
    return (
      <div data-testid="extension-banner-host">
        <Suspense fallback={null}>
          <BuiltInBanner
            pathname={location.pathname}
            lang={lang}
            theme={theme}
            navigate={(to, opts) => navigateRouter(to, { replace: opts?.replace })}
          />
        </Suspense>
      </div>
    );
  }
  return <div ref={containerRef} data-testid="extension-banner-host" />;
}
