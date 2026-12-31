import { createFileRoute } from '@tanstack/react-router';
import { consoleExtension } from '@astrabox/console-extension';
import { ExtensionPageHost } from '@/components/ExtensionPageHost';
import { useAuthProbe } from '@/hooks/useAuthProbe';
import LoginPage from '@/LoginPage';

function LoginRoute() {
  const { probe } = useAuthProbe();
  const ext = probe && 'cloud_extension' in probe ? probe.cloud_extension : undefined;
  if (consoleExtension.isBuiltIn || ext) {
    return <ExtensionPageHost extension={ext} />;
  }
  return <LoginPage />;
}

export const Route = createFileRoute('/login')({
  component: LoginRoute,
});
