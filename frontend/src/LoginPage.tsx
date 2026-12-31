import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocation, useNavigate } from '@/router/navigation';

import { AstraMark } from '@/components/AstraConsole';
import { Button } from '@/components/ui/button';
import { LanguageSwitcher } from '@/components/LanguageSwitcher';
import { signInHref } from './api';
import { useAuthProbe } from '@/hooks/useAuthProbe';
import { AuthProbeFailure } from '@/components/AuthProbeFailure';

/** Where to return after the identity provider hands the browser back. */
function nextFromSearch(search: string): string {
  const raw = new URLSearchParams(search).get('next') || '';
  // Only same-origin paths: a `next` that could be an absolute URL is an open
  // redirect, and this value reaches a Location header.
  return raw.startsWith('/') && !raw.startsWith('//') ? raw : '/';
}

/**
 * The console's own sign-in page.
 *
 * It exists so a first-time reader lands on AstraBox rather than on whichever
 * identity provider the deployment configured — they arrive knowing what this
 * is and which account to use. The page hands off to `/api/v1/auth/login` on a
 * click; it never redirects on its own, because an automatic bounce is the
 * blank flash this page replaces.
 *
 * Two states send the reader away instead of rendering: an already-valid
 * session (nothing to sign into) and a deployment with no identity configured
 * (no account to sign in with).
 */
export default function LoginPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const next = nextFromSearch(location.search);
  const { probe, retry } = useAuthProbe();

  useEffect(() => {
    if (probe?.mode === 'signed-in' || probe?.mode === 'no-auth') {
      navigate(next, { replace: true });
    }
  }, [probe, next, navigate]);

  if (probe?.mode === 'error') return <AuthProbeFailure onRetry={retry} />;

  // Render nothing while the probe is open, and while a redirect is pending:
  // a sign-in card that appears for one frame and vanishes reads as a fault.
  // Both signed-out and anonymous guest browsers may open the sign-in screen.
  if (!probe || (probe.mode !== 'signed-out' && probe.mode !== 'guest')) {
    return <div className="min-h-dvh bg-background" aria-busy="true" />;
  }

  return (
    <main className="relative flex min-h-dvh flex-col items-center justify-center bg-background pt-[max(2rem,env(safe-area-inset-top))] pb-[max(2rem,env(safe-area-inset-bottom))] pl-[max(1.5rem,env(safe-area-inset-left))] pr-[max(1.5rem,env(safe-area-inset-right))]">
      <div className="bg-starfield pointer-events-none absolute inset-0 opacity-40" aria-hidden />

      <div className="relative w-full max-w-sm">
        <div className="flex flex-col items-center gap-4 text-center">
          <div className="flex size-12 items-center justify-center rounded-xl border bg-card">
            <AstraMark size={24} />
          </div>
          <div className="flex flex-col gap-2">
            <h1 className="t-h1-tight text-2xl">{t('shell:signin.title')}</h1>
            <p className="t-copy max-w-xs text-muted-foreground">{t('shell:signin.lede')}</p>
          </div>
        </div>

        <Button
          className="mt-7 h-11 w-full sm:h-9"
          onClick={() => window.location.assign(signInHref(next))}
        >
          {t('shell:signin.action')}
        </Button>

        <p className="t-copy-sm mt-4 text-center text-muted-foreground">
          {t('shell:signin.note')}
        </p>
      </div>

      <div className="relative mt-8 sm:mt-10">
        <LanguageSwitcher />
      </div>
    </main>
  );
}
