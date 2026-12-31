import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from '@/router/navigation';
import {
  CreditCard,
  LifeBuoy,
  LogOut,
  Plug,
  Settings,
  Settings2,
} from 'lucide-react';
import { toast } from 'sonner';

import { cn } from '@/lib/utils';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar';
import { SidebarMenuButton } from '@/components/ui/sidebar';
import { endAuthSession } from '@/api';
import { getRuntimeExtensionFromProbe, triggerExtensionSignOut } from '@/components/ExtensionPageHost';
import { useOptionalAuthProbe } from '@/hooks/useAuthProbe';
import { useSettings } from '@/settings';
import type { UserInfo } from '@/types';

/**
 * Compact account menu anchored at the bottom-left of the sidebar footer.
 * Opens the unified Settings modal for preferences, connections, billing,
 * schedules, and help without cluttering the menu with inline controls.
 */
export function UserMenu({
  userInfo,
  compact = false,
}: {
  userInfo?: UserInfo | null;
  /** @deprecated Theme lives inside the unified Settings modal. */
  theme?: string | undefined;
  /** @deprecated Theme lives inside the unified Settings modal. */
  setTheme?: (t: string) => void;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const authProbe = useOptionalAuthProbe();
  const { openSettings, settingsExtension, authLinks, hasAuthSession } = useSettings();
  const name = userInfo ? userInfo.display_name || userInfo.user_id : '';
  const [signingOut, setSigningOut] = useState(false);

  const hasBillingSection = Boolean(
    settingsExtension?.sections.some((section) => section.id === 'billing'),
  );
  const billingLink = hasAuthSession ? authLinks?.billing : undefined;
  const supportLink = hasAuthSession ? authLinks?.support : undefined;
  const showBilling = hasBillingSection || Boolean(billingLink);

  const signOut = async () => {
    if (signingOut) return;
    setSigningOut(true);
    try {
      const cloudExt = getRuntimeExtensionFromProbe(authProbe?.probe ?? null);
      if (cloudExt) {
        await triggerExtensionSignOut(cloudExt);
        try {
          await endAuthSession();
        } catch {
          // Best-effort cleanup of any legacy cookies.
        }
        window.sessionStorage.removeItem('astrabox:signin-redirect');
        if (authProbe) {
          await authProbe.refresh();
        }
        navigate('/login', { replace: true });
        return;
      }
      const destination = await endAuthSession();
      window.sessionStorage.removeItem('astrabox:signin-redirect');
      window.location.assign(destination);
    } catch (error) {
      toast.error(t('shell:sign_out_failed', { error: error instanceof Error ? error.message : String(error) }));
    } finally {
      setSigningOut(false);
    }
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        data-testid="user-menu-trigger"
        render={(props) =>
          compact ? (
            <button
              {...props}
              type="button"
              aria-label={t('shell:settings')}
              className={cn(
                "flex size-10 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-sidebar-accent/60 hover:text-foreground data-open:bg-sidebar-accent/60 data-open:text-foreground md:size-8",
                props.className,
              )}
            />
          ) : (
            <SidebarMenuButton
              {...(props as React.ComponentProps<typeof SidebarMenuButton>)}
              type="button"
              size="lg"
              aria-label={name || t('shell:account')}
              className={cn(
                "h-auto gap-2.5 rounded-lg border border-transparent px-1.5 py-1.5 text-left transition-colors hover:border-border hover:bg-card/50 data-open:border-border data-open:bg-card/50 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:gap-0 group-data-[collapsible=icon]:border-0",
                props.className,
              )}
            />
          )
        }
      >
        {compact ? (
          <Settings2 className="size-[15px]" strokeWidth={1.7} />
        ) : (
          <>
            <Avatar className="size-8 rounded-md">
              {userInfo?.avatar_url ? <AvatarImage src={userInfo.avatar_url} alt="" /> : null}
              <AvatarFallback className="rounded-md bg-secondary text-xs">{(name || '·').charAt(0)}</AvatarFallback>
            </Avatar>
            <div className="min-w-0 flex-1 leading-tight group-data-[collapsible=icon]:hidden">
              <div className="truncate text-13 font-medium">{name || t('shell:account')}</div>
              {userInfo?.display_name && (
                <div className="t-mono truncate text-10 text-muted-foreground">{userInfo.user_id}</div>
              )}
            </div>
            <Settings2 className="size-3.5 shrink-0 text-muted-foreground/70 group-data-[collapsible=icon]:hidden" strokeWidth={1.7} />
          </>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align={compact ? 'end' : 'start'}
        sideOffset={8}
        className="min-w-56! max-w-[calc(100vw-2rem)]"
      >
        <div className="px-2.5 py-2" data-testid="user-menu-identity">
          <div className="truncate text-13 font-medium text-foreground">
            {name || t('shell:account')}
          </div>
          {userInfo?.display_name && userInfo.user_id && (
            <div className="t-mono truncate text-10 text-muted-foreground">
              {userInfo.user_id}
            </div>
          )}
        </div>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          data-testid="user-menu-settings"
          className="min-h-10 md:min-h-0"
          onSelect={() => openSettings('general')}
        >
          <Settings className="size-3.5" strokeWidth={1.7} />
          {t('shell:settings')}
        </DropdownMenuItem>
        <DropdownMenuItem
          data-testid="user-menu-connections"
          className="min-h-10 md:min-h-0"
          onSelect={() => openSettings('connections')}
        >
          <Plug className="size-3.5" strokeWidth={1.7} />
          {t('shell:connections_menu')}
        </DropdownMenuItem>
        {showBilling && (
          <DropdownMenuItem
            data-testid="user-menu-billing"
            className="min-h-10 md:min-h-0"
            onSelect={() => {
              if (hasBillingSection) {
                openSettings('billing');
              } else if (billingLink) {
                window.location.assign(billingLink);
              }
            }}
          >
            <CreditCard className="size-3.5" strokeWidth={1.7} />
            {t('shell:billing')}
          </DropdownMenuItem>
        )}
        {supportLink && (
          <DropdownMenuItem
            data-testid="user-menu-help"
            className="min-h-10 md:min-h-0"
            render={(props) => (
              <a
                {...(props as React.ComponentProps<'a'>)}
                href={supportLink}
                target="_blank"
                rel="noopener noreferrer"
              />
            )}
          >
            <LifeBuoy className="size-3.5" strokeWidth={1.7} />
            {t('shell:help_and_terms')}
          </DropdownMenuItem>
        )}
        {hasAuthSession && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              data-testid="user-menu-signout"
              className="min-h-10 md:min-h-0"
              disabled={signingOut}
              onSelect={() => { void signOut(); }}
            >
              <LogOut className="size-3.5" strokeWidth={1.7} />
              {t('shell:sign_out')}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export default UserMenu;
