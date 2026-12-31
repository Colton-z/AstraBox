import { Suspense, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { useTheme } from 'next-themes';
import { consoleExtension } from '@astrabox/console-extension';
import {
  BarChart3,
  CalendarClock,
  CreditCard,
  LifeBuoy,
  LoaderCircle,
  Plug,
  Settings,
  Shield,
  SlidersHorizontal,
  Sun,
  Moon,
  Monitor,
  User,
  X,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

import { useQuery } from '@tanstack/react-query';

import {
  listPersonalSchedules,
  type AuthSessionLinks,
  type AuthSettingsExtension,
  type AuthSettingsSectionIcon,
} from '@/api';
import { ASSISTANT_RUNTIME_PROFILES_QUERY_KEY } from '@/lib/queryClient';
import { isAssistantsUnavailable } from '@/assistant/AssistantRail';
import type { PersonalSchedule, RuntimeProfileConfig } from '@/types';
import { resolveLanguage } from '@/i18n';
import { cn } from '@/lib/utils';
import { LanguageSwitcher, Segmented } from '@/components/LanguageSwitcher';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog';
import { SettingsExtensionPanel } from './SettingsExtensionPanel';
import { ConnectionsPanel, type ConnectionsHubTab } from './ConnectionsPanel';
import { PersonalSchedulesPanel } from './PersonalSchedulesPanel';
import { useSettings } from './SettingsContext';

const BUILTIN_IDS = new Set(['general', 'connections', 'schedules']);
const EXCLUDED_EXTENSION_IDS = new Set(['support']);

const EXTENSION_ICON_MAP: Record<AuthSettingsSectionIcon, LucideIcon> = {
  user: User,
  'credit-card': CreditCard,
  'bar-chart': BarChart3,
  'life-buoy': LifeBuoy,
  shield: Shield,
  settings: Settings,
};

type ResolvedSection = {
  id: string;
  label: string;
  icon: LucideIcon;
  order: number;
  kind: 'builtin' | 'extension';
};

function readRootTheme(): 'light' | 'dark' {
  if (typeof document === 'undefined') return 'light';
  return document.documentElement.classList.contains('dark') ? 'dark' : 'light';
}

function subscribeToRootClass(onChange: () => void): () => void {
  if (typeof document === 'undefined' || typeof MutationObserver === 'undefined') {
    return () => {};
  }
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, { attributeFilter: ['class'] });
  return () => observer.disconnect();
}

function useEffectiveTheme(): 'light' | 'dark' {
  return useSyncExternalStore(subscribeToRootClass, readRootTheme, () => 'light');
}

function GeneralPanel() {
  const { t } = useTranslation();
  const { theme, setTheme } = useTheme();

  return (
    <div className="flex min-w-0 flex-col divide-y divide-border" data-testid="settings-panel-general">
      <div className="flex flex-col gap-3 py-4 first:pt-0 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <div className="text-sm font-medium">{t('shell:theme')}</div>
          <p className="t-copy-sm text-muted-foreground">{t('shell:settings_modal.general.theme_desc')}</p>
        </div>
        <div className="w-full shrink-0 sm:w-auto sm:min-w-60">
          <Segmented
            ariaLabel={t('shell:theme')}
            value={theme ?? 'system'}
            onChange={setTheme}
            options={[
              {
                value: 'light',
                label: (
                  <>
                    <Sun className="size-3.5" aria-hidden /> {t('shell:theme_light')}
                  </>
                ),
              },
              {
                value: 'dark',
                label: (
                  <>
                    <Moon className="size-3.5" aria-hidden /> {t('shell:theme_dark')}
                  </>
                ),
              },
              {
                value: 'system',
                label: (
                  <>
                    <Monitor className="size-3.5" aria-hidden /> {t('shell:theme_system')}
                  </>
                ),
              },
            ]}
          />
        </div>
      </div>

      <div className="flex flex-col gap-3 py-4 last:pb-0 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 space-y-0.5">
          <div className="text-sm font-medium">{t('shell:language')}</div>
          <p className="t-copy-sm text-muted-foreground">{t('shell:settings_modal.general.language_desc')}</p>
        </div>
        <div className="w-full shrink-0 sm:w-44">
          <LanguageSwitcher className="w-full" />
        </div>
      </div>
    </div>
  );
}

function SettingsDialogContentBody({
  sections,
  currentSection,
  hasExtensionSections,
  firstExtensionSectionId,
  waitingForExtension,
  activeSubTab,
  lang,
  effectiveTheme,
  search,
  isOpen,
  openSettings,
  closeSettings,
  settingsExtension,
  authLinks,
}: {
  sections: ResolvedSection[];
  currentSection: ResolvedSection;
  hasExtensionSections: boolean;
  firstExtensionSectionId: string;
  waitingForExtension: boolean;
  activeSubTab: string | null;
  lang: 'en' | 'zh';
  effectiveTheme: 'light' | 'dark';
  search: string;
  isOpen: boolean;
  openSettings: (section?: string, subTab?: string) => void;
  closeSettings: () => void;
  settingsExtension: AuthSettingsExtension | undefined;
  authLinks: AuthSessionLinks | undefined;
}) {
  const { t } = useTranslation();
  const isExtensionSection = currentSection.kind === 'extension';
  const [extensionActivated, setExtensionActivated] = useState(isExtensionSection);
  const [lastExtensionLocation, setLastExtensionLocation] = useState(() => ({
    section: isExtensionSection ? currentSection.id : firstExtensionSectionId,
    subTab: isExtensionSection ? activeSubTab : null,
    search: isExtensionSection ? search : '',
  }));

  useEffect(() => {
    if (!isExtensionSection) return;
    setExtensionActivated(true);
    setLastExtensionLocation((prev) => (
      prev.section === currentSection.id && prev.subTab === activeSubTab && prev.search === search
        ? prev
        : { section: currentSection.id, subTab: activeSubTab, search }
    ));
  }, [isExtensionSection, currentSection.id, activeSubTab, search]);

  const showExtension = Boolean(
    hasExtensionSections && settingsExtension && !waitingForExtension && isExtensionSection,
  );
  const keepExtensionMounted = Boolean(
    hasExtensionSections && settingsExtension && (extensionActivated || isExtensionSection),
  );
  const extensionLocation = isExtensionSection
    ? { section: currentSection.id, subTab: activeSubTab, search }
    : lastExtensionLocation;
  const fallbackUrl =
    extensionLocation.section === 'account'
      ? authLinks?.account
      : extensionLocation.section === 'billing'
        ? authLinks?.billing
        : undefined;

  return (
    <>
      <DialogTitle className="sr-only">{t('shell:settings_modal.title')}</DialogTitle>
      <DialogDescription className="sr-only">{t('shell:settings_modal.description')}</DialogDescription>

      {/* Left nav rail (desktop) / Header + horizontal pill nav (mobile) */}
      <div
        className={cn(
          'flex shrink-0 flex-col border-b border-border bg-muted/30 pt-[env(safe-area-inset-top)]',
          'md:w-52 md:border-r md:border-b-0 md:pt-0',
        )}
      >
        <div className="flex items-center justify-between gap-2 px-4 pt-3 pb-2 md:px-4 md:pt-4 md:pb-2">
          <span className="truncate font-heading text-sm font-semibold tracking-[-0.01em] text-foreground">
            {t('shell:settings_modal.title')}
          </span>
          <DialogClose
            aria-label={t('common:close')}
            render={(props) => (
              <Button
                {...(props as React.ComponentProps<typeof Button>)}
                type="button"
                variant="ghost"
                size="icon"
                className={cn('size-11 shrink-0 text-muted-foreground hover:text-foreground md:hidden', props.className)}
              />
            )}
          >
            <X className="size-4" aria-hidden />
          </DialogClose>
        </div>

        <nav
          aria-label={t('shell:settings_modal.nav_label')}
          data-testid="settings-nav"
          className="flex min-w-0 flex-nowrap gap-1.5 overflow-x-auto px-3 pb-2.5 md:flex-1 md:flex-col md:gap-0.5 md:overflow-x-hidden md:overflow-y-auto md:px-2.5 md:pb-3"
        >
          {sections.map((section) => {
            const Icon = section.icon;
            const isSelected = !waitingForExtension && currentSection.id === section.id;
            return (
              <button
                key={section.id}
                type="button"
                data-testid={`settings-nav-${section.id}`}
                aria-current={isSelected ? 'page' : undefined}
                onClick={() => openSettings(section.id, '')}
                className={cn(
                  'flex min-h-11 shrink-0 items-center gap-2 rounded-lg px-3 text-left text-sm whitespace-nowrap transition-colors',
                  'focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-ring focus-visible:-outline-offset-2',
                  'md:min-h-9 md:w-full md:px-2.5 md:text-13',
                  isSelected
                    ? 'bg-background font-medium text-foreground shadow-xs ring-1 ring-border/70 md:bg-card md:shadow-none'
                    : 'text-muted-foreground hover:bg-muted/70 hover:text-foreground',
                )}
              >
                <Icon className="size-4 shrink-0" strokeWidth={1.7} aria-hidden />
                <span className="truncate">{section.label}</span>
              </button>
            );
          })}
        </nav>
      </div>

      {/* Right content pane */}
      <div className="relative flex min-h-0 min-w-0 flex-1 flex-col bg-popover">
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-border/70 px-4 py-3 sm:px-6 md:py-4">
          <h2
            data-testid="settings-section-heading"
            className="min-w-0 truncate font-heading text-base font-medium text-foreground"
          >
            {waitingForExtension ? t('shell:settings_modal.title') : currentSection.label}
          </h2>
          <DialogClose
            aria-label={t('common:close')}
            data-testid="settings-close-button"
            render={(props) => (
              <Button
                {...(props as React.ComponentProps<typeof Button>)}
                type="button"
                variant="ghost"
                size="icon"
                className={cn('hidden size-9 shrink-0 text-muted-foreground hover:text-foreground md:inline-flex', props.className)}
              />
            )}
          >
            <X className="size-4" aria-hidden />
          </DialogClose>
        </div>

        <div
          data-testid="settings-content-pane"
          className="min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain px-4 py-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-6 sm:py-5"
        >
          {waitingForExtension ? (
            <div role="status" className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
              <LoaderCircle className="size-4 animate-spin" aria-hidden />
              {t('common:loading')}
            </div>
          ) : currentSection.id === 'general' ? (
            <GeneralPanel />
          ) : currentSection.id === 'connections' ? (
            <ConnectionsPanel
              compactHeading
              activeTab={activeSubTab}
              onTabChange={(tab: ConnectionsHubTab) => openSettings('connections', tab)}
            />
          ) : currentSection.id === 'schedules' ? (
            <PersonalSchedulesPanel active={isOpen} onClose={closeSettings} />
          ) : null}

          {showExtension && consoleExtension.isBuiltIn && consoleExtension.settingsSections && (() => {
            const matched = consoleExtension.settingsSections.find((s) => s.id === currentSection.id);
            if (!matched) return null;
            const BuiltInPanel = matched.Component;
            return (
              <div data-testid="settings-extension-slot" className="min-w-0">
                <Suspense
                  fallback={(
                    <div role="status" className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
                      <LoaderCircle className="size-4 animate-spin" aria-hidden />
                      {t('common:loading')}
                    </div>
                  )}
                >
                  <BuiltInPanel
                    section={currentSection.id}
                    subTab={activeSubTab}
                    lang={lang}
                    theme={effectiveTheme}
                    search={search}
                    onNavigateSection={openSettings}
                    onClose={closeSettings}
                  />
                </Suspense>
              </div>
            );
          })()}

          {!consoleExtension.isBuiltIn && keepExtensionMounted && settingsExtension && (
            <div
              data-testid="settings-extension-slot"
              className={showExtension ? 'min-w-0' : 'hidden'}
              aria-hidden={!showExtension}
            >
              <SettingsExtensionPanel
                key={settingsExtension.script_url}
                scriptUrl={settingsExtension.script_url}
                cssUrl={settingsExtension.css_url}
                section={extensionLocation.section}
                subTab={extensionLocation.subTab}
                lang={lang}
                theme={effectiveTheme}
                search={extensionLocation.search}
                onNavigateSection={openSettings}
                onClose={closeSettings}
                fallbackUrl={fallbackUrl}
              />
            </div>
          )}
        </div>
      </div>
    </>
  );
}

/**
 * ChatGPT / Claude-style unified Settings modal built on `@ui-sdk/react/dialog`.
 * Merges built-in General, Connections, and Personal Schedules sections with
 * optional same-origin Cloud ESM extension sections sorted by `order`.
 */
export function SettingsDialog() {
  const { t, i18n } = useTranslation();
  const effectiveTheme = useEffectiveTheme();
  const lang: 'en' | 'zh' = resolveLanguage(i18n.resolvedLanguage ?? i18n.language) === 'zh' ? 'zh' : 'en';
  const {
    isOpen,
    activeSection,
    activeSubTab,
    search,
    openSettings,
    closeSettings,
    settingsExtension,
    authLinks,
    authResolved,
  } = useSettings();

  const assistantProfiles = useQuery<RuntimeProfileConfig[]>({
    queryKey: ASSISTANT_RUNTIME_PROFILES_QUERY_KEY,
    queryFn: () => [],
    enabled: false,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
  });
  const assistantsUnavailable =
    (Array.isArray(assistantProfiles.data) && assistantProfiles.data.length === 0)
    || isAssistantsUnavailable(assistantProfiles.error);
  const personalSchedules = useQuery<PersonalSchedule[]>({
    queryKey: ['personal-schedules'],
    queryFn: listPersonalSchedules,
    enabled: isOpen && assistantsUnavailable,
    refetchOnWindowFocus: false,
    retry: false,
  });
  const hideSchedules =
    assistantsUnavailable
    && Array.isArray(personalSchedules.data)
    && personalSchedules.data.length === 0
    && activeSection !== 'schedules';

  const sections = useMemo<ResolvedSection[]>(() => {
    const builtIns: ResolvedSection[] = [
      {
        id: 'general',
        label: t('shell:settings_modal.sections.general'),
        icon: SlidersHorizontal,
        order: 10,
        kind: 'builtin',
      },
      {
        id: 'connections',
        label: t('misc:connections.title'),
        icon: Plug,
        order: 50,
        kind: 'builtin',
      },
      ...(hideSchedules
        ? []
        : [{
            id: 'schedules',
            label: t('misc:personal_schedules.title'),
            icon: CalendarClock,
            order: 60,
            kind: 'builtin' as const,
          }]),
    ];
    const builtInExtSections = consoleExtension.isBuiltIn && consoleExtension.settingsSections
      ? consoleExtension.settingsSections
          .filter((section) => !BUILTIN_IDS.has(section.id) && !EXCLUDED_EXTENSION_IDS.has(section.id))
          .map((section) => ({
            id: section.id,
            label: lang === 'zh' ? section.label.zh : section.label.en,
            icon: EXTENSION_ICON_MAP[
              section.icon === 'credit_card'
                ? 'credit-card'
                : section.icon === 'bar_chart'
                  ? 'bar-chart'
                  : section.icon === 'life_buoy'
                    ? 'life-buoy'
                    : section.icon
            ],
            order: section.order ?? 100,
            kind: 'extension' as const,
          }))
      : null;
    const extSections: ResolvedSection[] = builtInExtSections ?? (settingsExtension?.sections ?? [])
      .filter((section) => !BUILTIN_IDS.has(section.id) && !EXCLUDED_EXTENSION_IDS.has(section.id))
      .map((section) => ({
        id: section.id,
        label: lang === 'zh' && section.label_zh ? section.label_zh : section.label,
        icon: EXTENSION_ICON_MAP[section.icon],
        order: section.order ?? 100,
        kind: 'extension',
      }));
    return [...builtIns, ...extSections].sort((a, b) => a.order - b.order);
  }, [hideSchedules, lang, settingsExtension, t]);

  const extensionSections = sections.filter((section) => section.kind === 'extension');
  const hasUsageSection = extensionSections.some((section) => section.id === 'usage');
  const hasModelsSection = sections.some((section) => section.id === 'models');
  const resolvedActiveSection =
    activeSection === 'models' && hasUsageSection && !hasModelsSection
      ? 'usage'
      : activeSection;
  const waitingForExtension =
    !consoleExtension.isBuiltIn
    && !authResolved
    && !BUILTIN_IDS.has(activeSection)
    && !EXCLUDED_EXTENSION_IDS.has(activeSection);
  const currentSection = sections.find((item) => item.id === resolvedActiveSection) ?? sections[0];

  return (
    <Dialog
      open={isOpen}
      onOpenChange={(next) => {
        if (!next) closeSettings();
      }}
    >
      <DialogContent
        showCloseButton={false}
        data-testid="settings-dialog"
        className={cn(
          'flex h-dvh max-h-dvh w-screen max-w-none flex-col gap-0 overflow-hidden rounded-none p-0',
          'sm:max-w-none',
          'md:h-[min(84dvh,680px)] md:max-h-[84dvh] md:w-[calc(100vw-2rem)] md:max-w-[920px] md:flex-row md:rounded-xl',
        )}
      >
        <SettingsDialogContentBody
          sections={sections}
          currentSection={currentSection}
          hasExtensionSections={extensionSections.length > 0}
          firstExtensionSectionId={extensionSections[0]?.id ?? ''}
          waitingForExtension={waitingForExtension}
          activeSubTab={activeSubTab}
          lang={lang}
          effectiveTheme={effectiveTheme}
          search={search}
          isOpen={isOpen}
          openSettings={openSettings}
          closeSettings={closeSettings}
          settingsExtension={settingsExtension}
          authLinks={authLinks}
        />
      </DialogContent>
    </Dialog>
  );
}
