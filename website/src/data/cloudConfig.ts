/**
 * Configurable links and showcase slots for the AstraBox Cloud page.
 * Populate `liveUrl` on artifact entries or `embedUrl` on the walkthrough slot
 * to switch placeholders into live interactive links and media embeds.
 */

export type CloudArtifactPreviewKind = 'dashboard' | 'tracker' | 'calculator';

export type CloudArtifactSlot = {
  id: 'pulse' | 'tracker' | 'planner';
  tone: 'astra' | 'mint' | 'plasma';
  previewKind: CloudArtifactPreviewKind;
  /** Live shareable Artifact URL, or null while the slot awaits publication. */
  liveUrl: string | null;
};

export const LIVE_ARTIFACT_SLOTS: readonly CloudArtifactSlot[] = [
  {
    id: 'pulse',
    tone: 'astra',
    previewKind: 'dashboard',
    liveUrl: null,
  },
  {
    id: 'tracker',
    tone: 'mint',
    previewKind: 'tracker',
    liveUrl: null,
  },
  {
    id: 'planner',
    tone: 'plasma',
    previewKind: 'calculator',
    liveUrl: null,
  },
];

export type CloudDemoVideoSlot = {
  /** Direct MP4/WebM URL or iframe embed URL (YouTube, Loom, Cloudflare Stream). */
  embedUrl: string | null;
  /** Optional poster image URL for direct video files. */
  posterUrl: string | null;
  /** Player kind when `embedUrl` is populated. */
  kind: 'video' | 'iframe';
  /** Display duration badge shown on the walkthrough card. */
  durationLabel: string;
};

export const DEMO_VIDEO_SLOT: CloudDemoVideoSlot = {
  embedUrl: null,
  posterUrl: null,
  kind: 'iframe',
  durationLabel: '00:45',
};

/**
 * Fallback values used when `docusaurus.config.ts` `customFields` are absent.
 */
export const DEFAULT_CLOUD_PORTAL_URL = 'https://cloud.astrabox.ai';
export const GITHUB_REPO_URL = 'https://github.com/Colton-z/AstraBox';
export const OPEN_DEMO_URL = 'https://demo.astrabox.ai/';

export function resolveCloudLoginUrl(portalUrl: string): string {
  const cleanBase = portalUrl.trim().replace(/\/+$/, '');
  return `${cleanBase || DEFAULT_CLOUD_PORTAL_URL}/login`;
}
