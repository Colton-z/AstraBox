import { Link, useLocation } from '@/router/navigation';
import { useTranslation } from 'react-i18next';
import { Home, FileText, LayoutTemplate } from 'lucide-react';

import {
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
} from '@/components/ui/sidebar';
import { RAIL_ROW_ACTIVE } from './rail';

/**
 * Primary workspace navigation at the top of the application sidebar.
 *
 * Keeps Home, Artifacts, and the Manage Console in the top rail while
 * Connections, preferences, and billing live inside the bottom-left account
 * menu and unified Settings modal.
 */
export function SurfaceNav() {
  const { t } = useTranslation();
  const { pathname } = useLocation();
  const inConsole = pathname.startsWith('/manage');

  return (
    <SidebarMenu className="gap-0.5">
      <SidebarMenuItem>
        <SidebarMenuButton
          render={(props) => <Link {...(props as React.ComponentProps<"a">)} to="/" />}
          isActive={!inConsole && !pathname.startsWith('/artifacts')}
          tooltip={t('shell:nav_home')}
          className={`${RAIL_ROW_ACTIVE} min-h-10 md:min-h-8`}
        >
          <Home />
          <span>{t('shell:nav_home')}</span>
        </SidebarMenuButton>
      </SidebarMenuItem>
      <SidebarMenuItem>
        <SidebarMenuButton
          render={(props) => <Link {...(props as React.ComponentProps<"a">)} to="/artifacts" />}
          isActive={pathname.startsWith('/artifacts')}
          tooltip={t('misc:artifacts.title')}
          className={`${RAIL_ROW_ACTIVE} min-h-10 md:min-h-8`}
        >
          <FileText />
          <span>{t('misc:artifacts.title')}</span>
        </SidebarMenuButton>
      </SidebarMenuItem>
      <SidebarMenuItem>
        <SidebarMenuButton
          render={(props) => <Link {...(props as React.ComponentProps<"a">)} to="/manage/agents" />}
          isActive={inConsole}
          tooltip={t('shell:nav_console')}
          className={`${RAIL_ROW_ACTIVE} min-h-10 md:min-h-8`}
        >
          <LayoutTemplate />
          <span>{t('shell:nav_console')}</span>
        </SidebarMenuButton>
      </SidebarMenuItem>
    </SidebarMenu>
  );
}
