import type { ComponentType, LazyExoticComponent, ReactElement } from 'react';
import type { AuthProbe } from '@/api';

export type ExtensionPageProps = {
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

export type ExtensionBannerProps = {
  pathname: string;
  lang: 'en' | 'zh';
  theme: 'light' | 'dark';
  navigate: (to: string, opts?: { replace?: boolean }) => void;
};

export type BuiltInSettingsSectionProps = {
  section: string;
  subTab?: string | null;
  lang: 'en' | 'zh';
  theme: 'light' | 'dark';
  search: string;
  onNavigateSection: (section: string, subTab?: string) => void;
  onClose: () => void;
};

export type BuiltInSettingsSectionIcon =
  | 'user'
  | 'credit_card'
  | 'bar_chart'
  | 'life_buoy'
  | 'shield'
  | 'settings';

export type BuiltInSettingsSection = {
  id: string;
  label: { en: string; zh: string };
  icon: BuiltInSettingsSectionIcon;
  order: number;
  adminOnly?: boolean;
  Component: LazyExoticComponent<ComponentType<BuiltInSettingsSectionProps>>;
};

export type ConsoleExtension = {
  isBuiltIn: boolean;
  publicRoutes: string[];
  authedRoutes: string[];
  renderPage?: (props: ExtensionPageProps) => ReactElement | null;
  settingsSections?: BuiltInSettingsSection[];
  GuestBanner?: LazyExoticComponent<ComponentType<ExtensionBannerProps>>;
  ensureAnonymousSession?: () => Promise<boolean>;
  signOut?: () => Promise<void>;
};
