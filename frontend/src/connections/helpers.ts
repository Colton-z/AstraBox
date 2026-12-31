import type { components } from '@/api/schema';
import { ApiError, apiClient, isAccessRefusal, sendApi } from '@/api';
import type { SkillDescriptor } from '@/types';

export type SessionMcpCredential = components['schemas']['SessionMCPCredential'];
export type SessionMcpCredentialUpsert = components['schemas']['SessionMCPCredentialUpsert'];

const INTERNAL_BRAND_PATTERN = /\b(?:litellm|casdoor|autumn)\b/i;

const pad = (n: number) => String(n).padStart(2, '0');

/** Format an ISO timestamp as `YYYY-MM-DD HH:mm` in local time, or `—` when blank. */
export function formatHubDateTime(value: string | number | null | undefined): string {
  if (value == null || value === '') return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/**
 * True when an error means the capability is disabled or inaccessible for the
 * signed-in user on this deployment, so the tab degrades to a guided empty state.
 */
export function isFeatureUnavailableError(error: unknown): boolean {
  if (isAccessRefusal(error)) return true;
  return error instanceof ApiError && (error.status === 405 || error.status === 501);
}

/** Never expose internal backend brand names in user-facing labels. */
export function isInternalBrandName(value: string | null | undefined): boolean {
  return typeof value === 'string' && INTERNAL_BRAND_PATTERN.test(value);
}

/** Copy text safely, returning false when clipboard access is blocked. */
export async function copyTextSafely(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** Remove query/fragment components so URL previews never show embedded tokens. */
export function safeUrlLabel(raw: string | null | undefined): string | null {
  if (!raw || typeof raw !== 'string') return null;
  try {
    const parsed = new URL(raw);
    return `${parsed.origin}${parsed.pathname}`;
  } catch {
    return null;
  }
}

/** Extract a display name for a Skill without exposing raw config or credentials. */
export function parseSkillDisplay(skill: SkillDescriptor): {
  id: string;
  name: string;
  version: string | null;
} {
  if (typeof skill === 'string') {
    const trimmed = skill.trim();
    const segments = trimmed.split('/').filter(Boolean);
    const tail = segments[segments.length - 1] ?? trimmed;
    const clean = tail.replace(/\.git$/i, '').split(/[#@]/)[0] || trimmed;
    return { id: trimmed, name: clean, version: null };
  }
  const rawName = typeof skill.name === 'string' && skill.name.trim()
    ? skill.name.trim()
    : typeof skill.source === 'string' && skill.source.trim()
      ? skill.source.trim()
      : 'skill';
  const rawVersion = typeof skill.version === 'string' && skill.version.trim()
    ? skill.version.trim()
    : null;
  const rawProvider = typeof skill.provider === 'string' && !isInternalBrandName(skill.provider)
    ? skill.provider.trim()
    : '';
  const id = `${rawProvider || 'custom'}:${rawName}:${rawVersion ?? ''}`;
  return { id, name: rawName, version: rawVersion };
}

/** List non-secret metadata for remote MCP credentials bound to one Session. */
export async function listSessionMcpCredentials(sessionId: string): Promise<SessionMcpCredential[]> {
  const payload = await sendApi((wire) =>
    apiClient.GET('/api/v1/sessions/{session_id}/mcp-credentials', {
      ...wire,
      params: { path: { session_id: sessionId } },
    }),
  );
  if (Array.isArray(payload?.credentials)) return payload.credentials;
  return [];
}

/** Bind or rotate a write-only remote MCP credential for one Session and server. */
export async function bindSessionMcpCredential(
  sessionId: string,
  serverName: string,
  body: SessionMcpCredentialUpsert,
): Promise<SessionMcpCredential> {
  return sendApi((wire) =>
    apiClient.PUT('/api/v1/sessions/{session_id}/mcp-credentials/{server_name}', {
      ...wire,
      params: { path: { session_id: sessionId, server_name: serverName } },
      body,
    }),
  );
}

/** Revoke a remote MCP credential bound to one Session and server. */
export async function revokeSessionMcpCredential(
  sessionId: string,
  serverName: string,
): Promise<void> {
  await sendApi((wire) =>
    apiClient.DELETE('/api/v1/sessions/{session_id}/mcp-credentials/{server_name}', {
      ...wire,
      params: { path: { session_id: sessionId, server_name: serverName } },
    }),
  );
}
