import {useId, useState, type ReactNode} from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import Translate, {translate} from '@docusaurus/Translate';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import Layout from '@theme/Layout';
import Heading from '@theme/Heading';

import {
  DEFAULT_CLOUD_PORTAL_URL,
  DEMO_VIDEO_SLOT,
  GITHUB_REPO_URL,
  LIVE_ARTIFACT_SLOTS,
  OPEN_DEMO_URL,
  resolveCloudLoginUrl,
  type CloudArtifactPreviewKind,
} from '@site/src/data/cloudConfig';

import styles from './cloud.module.css';

type CustomFields = {
  cloudPortalUrl?: string;
};

const VALUE_ICONS: Record<string, ReactNode> = {
  spark: (
    <>
      <path d="M12 3l2.2 5.8L20 11l-5.8 2.2L12 19l-2.2-5.8L4 11l5.8-2.2L12 3z" />
    </>
  ),
  chat: (
    <>
      <path d="M4 6a2.5 2.5 0 0 1 2.5-2.5h11A2.5 2.5 0 0 1 20 6v8a2.5 2.5 0 0 1-2.5 2.5H10l-4.5 3.5V16.5H6.5A2.5 2.5 0 0 1 4 14V6z" />
      <path d="M8.5 9h7M8.5 12h4.5" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3.2 2" />
    </>
  ),
  window: (
    <>
      <rect x="3.5" y="4.5" width="17" height="15" rx="2.5" />
      <path d="M3.5 9h17M7.5 6.8h.01M10 6.8h.01" />
      <path d="M7.5 13h4.5M7.5 16h9" />
    </>
  ),
};

function Icon({name, tone}: {name: string; tone: string}) {
  return (
    <span className={styles.iconTile} data-tone={tone} aria-hidden="true">
      <svg
        viewBox="0 0 24 24"
        width="19"
        height="19"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round">
        {VALUE_ICONS[name]}
      </svg>
    </span>
  );
}

function SectionHead({
  index,
  eyebrow,
  title,
  lead,
}: {
  index: string;
  eyebrow: ReactNode;
  title: ReactNode;
  lead?: ReactNode;
}) {
  return (
    <div className={styles.sectionHead}>
      <div className={styles.sectionEyebrow}>
        {index} · {eyebrow}
      </div>
      <Heading as="h2" className={styles.sectionTitle}>
        {title}
      </Heading>
      {lead && <p className={styles.sectionLead}>{lead}</p>}
    </div>
  );
}

function Hero({loginUrl}: {loginUrl: string}) {
  return (
    <header className={styles.hero}>
      <div className={styles.starfield} aria-hidden="true" />
      <div className={styles.heroInner}>
        <div className={styles.heroCopy}>
          <div className={styles.eyebrow}>
            <span className={styles.eyeDot} aria-hidden="true" />
            <Translate id="cloud.hero.eyebrow">
              cloud · universal byok · 0% token markup
            </Translate>
          </div>
          <Heading as="h1" className={styles.display}>
            <Translate id="cloud.hero.title">
              Put expiring AI credits to work 24/7.
            </Translate>{' '}
            <span className={styles.soft}>
              <Translate id="cloud.hero.titleSoft">In 60 seconds.</Translate>
            </span>
          </Heading>
          <p className={styles.sub}>
            <Translate id="cloud.hero.sub">
              Turn monthly Claude Max / Ultra free API credits ($100–$200/mo),
              OpenAI Sign in with ChatGPT allowances, and Anthropic, DeepSeek,
              OpenAI, Gemini, or any BYOK model into always-on cloud Agents —
              silent teammates in group chats, scheduled automations, and
              shareable live Artifacts.
            </Translate>
          </p>
          <div className={styles.ctaRow}>
            <Link className={styles.btnPrimary} href={loginUrl}>
              <Translate id="cloud.hero.ctaStartFree">Start free</Translate>
            </Link>
            <Link className={styles.btnSecondary} href={loginUrl}>
              <Translate id="cloud.hero.ctaSignIn">Sign in</Translate>
              <span aria-hidden="true"> →</span>
            </Link>
          </div>
          <p className={styles.heroNote}>
            <Translate id="cloud.hero.note">
              Free plan with 3 concurrent sandboxes · 0% token markup · 100%
              Apache-2.0 open source.
            </Translate>
          </p>
        </div>

        <aside
          className={styles.flowCard}
          aria-label={translate({
            id: 'cloud.hero.panel.aria',
            message: '60-second setup summary from model credits to cloud workflows',
          })}>
          <div className={styles.flowBar}>
            <span className={styles.flowTitle}>
              <Translate id="cloud.hero.panel.title">
                60-second cloud setup
              </Translate>
            </span>
          </div>
          <div className={styles.flowBody}>
            <div className={styles.flowStep}>
              <span className={styles.flowStepNum}>01</span>
              <div className={styles.flowStepContent}>
                <div className={styles.flowStepLabel}>
                  <Translate id="cloud.hero.panel.step1.label">
                    Bring credits already paid for
                  </Translate>
                </div>
                <div className={styles.chipRow}>
                  <span className={styles.chip}>Claude Max / Ultra ($100–$200)</span>
                  <span className={styles.chip}>Sign in with ChatGPT</span>
                  <span className={styles.chip}>Anthropic · DeepSeek · OpenAI · Gemini</span>
                </div>
              </div>
            </div>
            <div className={styles.flowStep}>
              <span className={styles.flowStepNum}>02</span>
              <div className={styles.flowStepContent}>
                <div className={styles.flowStepLabel}>
                  <Translate id="cloud.hero.panel.step2.label">
                    Pick where work shows up
                  </Translate>
                </div>
                <div className={styles.chipRow}>
                  <span className={styles.chip}>Telegram</span>
                  <span className={styles.chip}>Slack</span>
                  <span className={styles.chip}>Discord</span>
                  <span className={styles.chip}>
                    <Translate id="cloud.common.feishu">Feishu</Translate>
                  </span>
                </div>
              </div>
            </div>
            <div className={styles.flowStep}>
              <span className={styles.flowStepNum}>03</span>
              <div className={styles.flowStepContent}>
                <div className={styles.flowStepLabel}>
                  <Translate id="cloud.hero.panel.step3.label">
                    Keep output running and shareable
                  </Translate>
                </div>
                <div className={styles.outcomeRow}>
                  <span className={styles.outcomePill}>
                    <Translate id="cloud.hero.panel.outcome1">
                      Scheduled tasks
                    </Translate>
                  </span>
                  <span className={styles.outcomePill}>
                    <Translate id="cloud.hero.panel.outcome2">
                      Live Artifacts
                    </Translate>
                  </span>
                  <span className={styles.outcomePill}>
                    <Translate id="cloud.hero.panel.outcome3">
                      0% token markup
                    </Translate>
                  </span>
                </div>
              </div>
            </div>
          </div>
          <div className={styles.flowFooter}>
            <span>
              <Translate id="cloud.hero.panel.agentsLabel">
                Included tools:
              </Translate>
            </span>
            <span className={styles.flowFooterTools}>
              Claude Code · Codex · Hermes · DeepSeek Harness · Pi
            </span>
          </div>
        </aside>
      </div>
    </header>
  );
}

const VALUE_CARDS = [
  {
    icon: 'spark',
    tone: 'astra',
    tag: <Translate id="cloud.value.credits.tag">Zero waste</Translate>,
    title: (
      <Translate id="cloud.value.credits.title">
        Stop letting monthly API credits reset to zero
      </Translate>
    ),
    body: (
      <Translate id="cloud.value.credits.body">
        Use Claude Max / Ultra free monthly API credits ($100–$200/mo), OpenAI
        Sign in with ChatGPT subscription allowances, or your own Anthropic,
        DeepSeek, OpenAI, and Gemini API keys in one cloud workspace — zero
        markup on every call.
      </Translate>
    ),
  },
  {
    icon: 'chat',
    tone: 'mint',
    tag: <Translate id="cloud.value.chat.tag">Group chat</Translate>,
    title: (
      <Translate id="cloud.value.chat.title">
        A silent teammate inside Telegram, Slack, Discord, and Feishu
      </Translate>
    ),
    body: (
      <Translate id="cloud.value.chat.body">
        Stays quiet while the team talks. Mention it when a thread needs a
        summary, a chart, a draft reply, or a quick lookup, and it delivers the
        result right in the conversation.
      </Translate>
    ),
  },
  {
    icon: 'clock',
    tone: 'citrine',
    tag: <Translate id="cloud.value.schedule.tag">Automation</Translate>,
    title: (
      <Translate id="cloud.value.schedule.title">
        Schedules and webhooks that run while you sleep
      </Translate>
    ),
    body: (
      <Translate id="cloud.value.schedule.body">
        Kick off morning briefings, weekly repository digests, market checks,
        and event-driven follow-ups automatically — without keeping a laptop
        open or a terminal alive.
      </Translate>
    ),
  },
  {
    icon: 'window',
    tone: 'plasma',
    tag: <Translate id="cloud.value.artifacts.tag">Artifacts</Translate>,
    title: (
      <Translate id="cloud.value.artifacts.title">
        Ship interactive web pages, not walls of text
      </Translate>
    ),
    body: (
      <Translate id="cloud.value.artifacts.body">
        Turn research, spreadsheets, and status updates into live, clickable
        dashboards, trackers, and calculators with shareable links anyone on
        your team can open.
      </Translate>
    ),
  },
];

function CreditPlannerPreview() {
  const creditId = useId();
  const runsId = useId();
  const [monthlyCredit, setMonthlyCredit] = useState(150);
  const [dailyRuns, setDailyRuns] = useState(8);

  const monthlyRuns = dailyRuns * 30;
  // ~5 min active sandbox time per run; idle sleep is free
  const activeHours = Math.max(2, Math.round((monthlyRuns * 5) / 60));
  const proUtilization = Math.min(100, Math.round((activeHours / 300) * 100));
  const creditPerRun = (monthlyCredit / monthlyRuns).toFixed(2);

  return (
    <div className={styles.previewCanvas}>
      <div className={styles.previewHeader}>
        <span className={styles.previewHeaderTitle}>
          <Translate id="cloud.preview.planner.title">Credit Planner</Translate>
        </span>
        <span className={styles.previewLiveBadge} data-tone="plasma">
          <Translate id="cloud.preview.planner.badge">Interactive</Translate>
        </span>
      </div>
      <div className={styles.previewSliders}>
        <label htmlFor={creditId} className={styles.previewSlider}>
          <span className={styles.previewSliderMeta}>
            <span>
              <Translate id="cloud.preview.planner.creditLabel">
                Monthly credit
              </Translate>
            </span>
            <strong>${monthlyCredit}/mo</strong>
          </span>
          <input
            id={creditId}
            className={styles.previewRange}
            type="range"
            min={50}
            max={200}
            step={10}
            value={monthlyCredit}
            onChange={(e) => setMonthlyCredit(Number(e.target.value))}
          />
        </label>
        <label htmlFor={runsId} className={styles.previewSlider}>
          <span className={styles.previewSliderMeta}>
            <span>
              <Translate id="cloud.preview.planner.runsLabel">
                Daily runs
              </Translate>
            </span>
            <strong>
              {dailyRuns}
              <Translate id="cloud.preview.planner.perDay">/day</Translate>
            </strong>
          </span>
          <input
            id={runsId}
            className={styles.previewRange}
            type="range"
            min={2}
            max={20}
            step={1}
            value={dailyRuns}
            onChange={(e) => setDailyRuns(Number(e.target.value))}
          />
        </label>
      </div>
      <div className={styles.previewResult}>
        <span className={styles.previewResultText}>
          <strong>~{activeHours}h</strong> / 300h Pro ({proUtilization}%)
        </span>
        <span className={styles.previewResultSub}>
          {monthlyRuns} runs · ${creditPerRun}/run
        </span>
      </div>
    </div>
  );
}

const PULSE_BARS = [
  {day: 'M', h: 38, val: 4},
  {day: 'T', h: 64, val: 7},
  {day: 'W', h: 52, val: 6},
  {day: 'T', h: 82, val: 9},
  {day: 'F', h: 71, val: 8},
  {day: 'S', h: 96, val: 12, active: true},
];

function ArtifactPreview({kind}: {kind: CloudArtifactPreviewKind}) {
  if (kind === 'dashboard') {
    return (
      <div className={styles.previewCanvas}>
        <div className={styles.previewHeader}>
          <span className={styles.previewHeaderTitle}>
            <Translate id="cloud.preview.pulse.title">
              Market Pulse · v14
            </Translate>
          </span>
          <span className={styles.previewLiveBadge} data-tone="astra">
            <Translate id="cloud.preview.pulse.badge">Live</Translate>
          </span>
        </div>
        <div className={styles.previewStats}>
          <div className={styles.previewStatBox}>
            <strong>12</strong>
            <span>
              <Translate id="cloud.preview.pulse.s1">Sources</Translate>
            </span>
          </div>
          <div className={styles.previewStatBox}>
            <strong>3</strong>
            <span>
              <Translate id="cloud.preview.pulse.s2">Launches</Translate>
            </span>
          </div>
          <div className={styles.previewStatBox}>
            <strong>4.2m</strong>
            <span>
              <Translate id="cloud.preview.pulse.s3">Run</Translate>
            </span>
          </div>
        </div>
        <div className={styles.previewBars} aria-hidden="true">
          {PULSE_BARS.map((b, idx) => (
            <div key={idx} className={styles.previewBarCol}>
              <div className={styles.previewBarTrack}>
                <i
                  style={{height: `${b.h}%`}}
                  className={b.active ? styles.previewBarActive : undefined}
                />
              </div>
              <span className={styles.previewBarDay}>{b.day}</span>
            </div>
          ))}
        </div>
      </div>
    );
  }

  if (kind === 'tracker') {
    return (
      <div className={styles.previewCanvas}>
        <div className={styles.previewHeader}>
          <span className={styles.previewHeaderTitle}>
            <Translate id="cloud.preview.tracker.title">
              Release v0.1.22
            </Translate>
          </span>
          <span className={styles.previewLiveBadge} data-tone="mint">
            <Translate id="cloud.preview.tracker.badge">4/4 passed</Translate>
          </span>
        </div>
        <div className={styles.previewRows}>
          <div className={styles.previewRow}>
            <span className={styles.previewDotMint} aria-hidden="true" />
            <span className={styles.previewRowText}>
              <Translate id="cloud.preview.tracker.r1">
                #169 Pricing &amp; live UI
              </Translate>
            </span>
            <span className={styles.previewBadge} data-tone="mint">
              <Translate id="cloud.preview.tracker.live">Live</Translate>
            </span>
          </div>
          <div className={styles.previewRow}>
            <span className={styles.previewDotAstra} aria-hidden="true" />
            <span className={styles.previewRowText}>
              <Translate id="cloud.preview.tracker.r2">
                #168 Bilingual /cloud
              </Translate>
            </span>
            <span className={styles.previewBadge} data-tone="astra">
              <Translate id="cloud.preview.tracker.merged">Merged</Translate>
            </span>
          </div>
          <div className={styles.previewRow}>
            <span className={styles.previewDotAstra} aria-hidden="true" />
            <span className={styles.previewRowText}>
              <Translate id="cloud.preview.tracker.r3">
                #167 60s cloud templates
              </Translate>
            </span>
            <span className={styles.previewBadge} data-tone="astra">
              <Translate id="cloud.preview.tracker.merged">Merged</Translate>
            </span>
          </div>
          <div className={styles.previewRow}>
            <span className={styles.previewDotMint} aria-hidden="true" />
            <span className={styles.previewRowText}>
              <Translate id="cloud.preview.tracker.r4">
                OpenSandbox nftables
              </Translate>
            </span>
            <span className={styles.previewBadge} data-tone="mint">
              <Translate id="cloud.preview.tracker.pass">Pass</Translate>
            </span>
          </div>
        </div>
      </div>
    );
  }

  return <CreditPlannerPreview />;
}

function artifactCopy(id: 'pulse' | 'tracker' | 'planner') {
  if (id === 'pulse') {
    return {
      category: (
        <Translate id="cloud.artifacts.pulse.category">
          Live dashboard
        </Translate>
      ),
      title: (
        <Translate id="cloud.artifacts.pulse.title">
          Weekly Product &amp; Market Pulse
        </Translate>
      ),
      body: (
        <Translate id="cloud.artifacts.pulse.body">
          Scheduled research briefing published as a filterable web report for
          product and founder teams.
        </Translate>
      ),
    };
  }
  if (id === 'tracker') {
    return {
      category: (
        <Translate id="cloud.artifacts.tracker.category">
          Team board
        </Translate>
      ),
      title: (
        <Translate id="cloud.artifacts.tracker.title">
          PR &amp; Release Readiness Tracker
        </Translate>
      ),
      body: (
        <Translate id="cloud.artifacts.tracker.body">
          Live status view refreshed from chat threads and webhooks so release
          checks stay in one shareable URL.
        </Translate>
      ),
    };
  }
  return {
    category: (
      <Translate id="cloud.artifacts.planner.category">
        Interactive tool
      </Translate>
    ),
    title: (
      <Translate id="cloud.artifacts.planner.title">
        Monthly Credit Utilization Planner
      </Translate>
    ),
    body: (
      <Translate id="cloud.artifacts.planner.body">
        Calculator estimating how much expiring Claude Max or ChatGPT allowance
        converts into recurring cloud tasks.
      </Translate>
    ),
  };
}

function WorkflowShowcase() {
  const [activeTab, setActiveTab] = useState<'byok' | 'chat' | 'cron'>('byok');
  const [pulseVersion, setPulseVersion] = useState<'v12' | 'v13' | 'v14'>('v14');

  const tabs: {id: 'byok' | 'chat' | 'cron'; step: string; label: ReactNode}[] = [
    {
      id: 'byok',
      step: '01',
      label: <Translate id="cloud.showcase.tab.byok">Connect BYOK</Translate>,
    },
    {
      id: 'chat',
      step: '02',
      label: <Translate id="cloud.showcase.tab.chat">Silent Group Chat</Translate>,
    },
    {
      id: 'cron',
      step: '03',
      label: (
        <Translate id="cloud.showcase.tab.cron">Cron &amp; Live Artifacts</Translate>
      ),
    },
  ];

  const versionMeta: Record<'v12' | 'v13' | 'v14', {time: string; diff: string; items: string}> = {
    v12: {time: 'Dec 24 · 08:04', diff: '+4 updates', items: '9 sources · 2 releases'},
    v13: {time: 'Dec 25 · 08:04', diff: '+6 updates', items: '11 sources · 3 releases'},
    v14: {time: 'Dec 26 · 08:04', diff: '+8 updates', items: '12 sources · 3 launches'},
  };

  return (
    <div className={styles.showcaseShell}>
      <div className={styles.showcaseTopBar}>
        <div className={styles.showcaseTabs} role="tablist" aria-label={translate({
          id: 'cloud.showcase.tablistAria',
          message: 'Cloud workflow walkthrough steps',
        })}>
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={clsx(
                styles.showcaseTab,
                activeTab === tab.id && styles.showcaseTabActive,
              )}
              onClick={() => setActiveTab(tab.id)}>
              <span className={styles.showcaseTabNum}>{tab.step}</span>
              <span>{tab.label}</span>
            </button>
          ))}
        </div>
        <span className={styles.showcaseTag}>
          <Translate id="cloud.showcase.interactiveTag">
            Live UI preview
          </Translate>
        </span>
      </div>

      <div className={styles.showcaseBody} role="tabpanel">
        {activeTab === 'byok' && (
          <div className={styles.mockPanel}>
            <div className={styles.mockPanelHead}>
              <div>
                <div className={styles.mockEyebrow}>
                  <Translate id="cloud.showcase.byok.path">
                    Configure → Model accounts
                  </Translate>
                </div>
                <div className={styles.mockHeading}>
                  <Translate id="cloud.showcase.byok.title">
                    Zero token markup — credentials injected at the egress vault
                  </Translate>
                </div>
              </div>
              <span className={styles.statusPillMint}>
                <Translate id="cloud.showcase.byok.vault">Vault Active</Translate>
              </span>
            </div>
            <div className={styles.accountGrid}>
              <div className={styles.accountCard}>
                <div className={styles.accountTop}>
                  <strong>Anthropic API Key</strong>
                  <span className={styles.statusPillMint}>
                    <Translate id="cloud.showcase.connected">Connected</Translate>
                  </span>
                </div>
                <div className={styles.accountMeta}>
                  <code>claude-code-byok</code>
                  <span>Claude Max / Ultra · Egress Vault</span>
                </div>
                <div className={styles.accountFoot}>
                  <Translate id="cloud.showcase.byok.anthropicFoot">
                    Sandbox holds placeholder only · billed directly to your key
                  </Translate>
                </div>
              </div>
              <div className={styles.accountCard}>
                <div className={styles.accountTop}>
                  <strong>Sign in with ChatGPT</strong>
                  <span className={styles.statusPillAstra}>
                    <Translate id="cloud.showcase.connected">Connected</Translate>
                  </span>
                </div>
                <div className={styles.accountMeta}>
                  <code>codex-chatgpt-plan</code>
                  <span>OpenAI Plan Quota · 0% markup</span>
                </div>
                <div className={styles.accountFoot}>
                  <Translate id="cloud.showcase.byok.chatgptFoot">
                    Auto-refreshed OAuth tokens · isolated per conversation
                  </Translate>
                </div>
              </div>
            </div>
            <div className={styles.mockBrowserStrip}>
              <code className={styles.mockBrowserUrl}>
                cloud.astrabox.ai
              </code>
              <span className={styles.mockBrowserNote}>
                <Translate id="cloud.showcase.byok.browserNote">
                  Zero CLI · connect in browser or add API key in Console
                </Translate>
              </span>
            </div>
          </div>
        )}

        {activeTab === 'chat' && (
          <div className={styles.mockPanel}>
            <div className={styles.mockPanelHead}>
              <div>
                <div className={styles.mockEyebrow}>
                  <Translate id="cloud.showcase.chat.channel">
                    #release-ops · Telegram / Slack / Feishu
                  </Translate>
                </div>
                <div className={styles.mockHeading}>
                  <Translate id="cloud.showcase.chat.title">
                    Silent by default (agent_decided) — speaks only when useful
                  </Translate>
                </div>
              </div>
              <span className={styles.statusPillAstra}>agent_decided</span>
            </div>
            <div className={styles.chatThread}>
              <div className={styles.chatRow}>
                <span className={styles.chatAvatar}>M</span>
                <div className={styles.chatBubble}>
                  <span className={styles.chatAuthor}>Maya</span>
                  <span className={styles.chatText}>
                    <Translate id="cloud.showcase.chat.msg1">
                      Grabbing coffee before standup, anyone want an oat latte?
                    </Translate>
                  </span>
                </div>
                <span className={styles.chatSkip}>
                  <Translate id="cloud.showcase.chat.quiet">
                    stayed quiet
                  </Translate>
                </span>
              </div>
              <div className={styles.chatRow}>
                <span className={styles.chatAvatar}>D</span>
                <div className={styles.chatBubble}>
                  <span className={styles.chatAuthor}>Devon</span>
                  <span className={styles.chatText}>
                    <Translate id="cloud.showcase.chat.msg2">
                      +1! Also pushed the release notes draft.
                    </Translate>
                  </span>
                </div>
                <span className={styles.chatSkip}>
                  <Translate id="cloud.showcase.chat.quiet">
                    stayed quiet
                  </Translate>
                </span>
              </div>
              <div className={styles.chatRow}>
                <span className={styles.chatAvatar}>K</span>
                <div className={styles.chatBubble}>
                  <span className={styles.chatAuthor}>Ken</span>
                  <span className={styles.chatText}>
                    <Translate id="cloud.showcase.chat.msg3">
                      @AstraBox summarize open blockers for v0.1.22 and update
                      the board.
                    </Translate>
                  </span>
                </div>
              </div>
              <div className={clsx(styles.chatRow, styles.chatRowBot)}>
                <span className={clsx(styles.chatAvatar, styles.chatAvatarBot)}>
                  A
                </span>
                <div className={styles.chatBubbleBot}>
                  <span className={styles.chatAuthor}>
                    AstraBox · reply_to_channel
                  </span>
                  <span className={styles.chatText}>
                    <Translate id="cloud.showcase.chat.reply">
                      Zero P0 blockers left: PR #167, #168, and #169 passed CI
                      and nftables egress checks. Updated the shared release
                      board below.
                    </Translate>
                  </span>
                  <span className={styles.chatArtifactChip}>
                    <Translate id="cloud.showcase.chat.artifact">
                      Release Tracker v4 · Updated ↗
                    </Translate>
                  </span>
                </div>
              </div>
            </div>
          </div>
        )}

        {activeTab === 'cron' && (
          <div className={styles.mockPanel}>
            <div className={styles.mockPanelHead}>
              <div>
                <div className={styles.mockEyebrow}>
                  <code>0 8 * * 1-5</code> ·{' '}
                  <Translate id="cloud.showcase.cron.name">
                    Morning Research Pulse
                  </Translate>
                </div>
                <div className={styles.mockHeading}>
                  <Translate id="cloud.showcase.cron.title">
                    Scheduled sandbox run updating one versioned live Artifact
                  </Translate>
                </div>
              </div>
              <span className={styles.statusPillMint}>
                <Translate id="cloud.showcase.cron.idleFree">
                  Idle sleep · 0s billed
                </Translate>
              </span>
            </div>
            <div className={styles.cronMetrics}>
              <div className={styles.cronMetricBox}>
                <span>
                  <Translate id="cloud.showcase.cron.boot">Cold boot</Translate>
                </span>
                <strong>14s</strong>
              </div>
              <div className={styles.cronMetricBox}>
                <span>
                  <Translate id="cloud.showcase.cron.active">
                    Active compute
                  </Translate>
                </span>
                <strong>4m 12s</strong>
              </div>
              <div className={styles.cronMetricBox}>
                <span>
                  <Translate id="cloud.showcase.cron.monthly">
                    Monthly total
                  </Translate>
                </span>
                <strong>~5h / 300h</strong>
              </div>
            </div>
            <div className={styles.versionCard}>
              <div className={styles.versionSwitch} role="group" aria-label={translate({
                id: 'cloud.showcase.cron.versionsAria',
                message: 'Artifact version history',
              })}>
                {(['v12', 'v13', 'v14'] as const).map((ver) => (
                  <button
                    key={ver}
                    type="button"
                    className={clsx(
                      styles.versionBtn,
                      pulseVersion === ver && styles.versionBtnActive,
                    )}
                    onClick={() => setPulseVersion(ver)}>
                    {ver}
                  </button>
                ))}
              </div>
              <div className={styles.versionMeta}>
                <span>{versionMeta[pulseVersion].time}</span>
                <strong>{versionMeta[pulseVersion].diff}</strong>
                <span>{versionMeta[pulseVersion].items}</span>
              </div>
              <code className={styles.sharePath}>
                /artifact-share/pulse-q4?v={pulseVersion}
              </code>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function DemoSection() {
  return (
    <section id="demos" className={styles.section}>
      <div className={styles.sectionInner}>
        <SectionHead
          index="02"
          eyebrow={<Translate id="cloud.demos.eyebrow">Productivity demo</Translate>}
          title={
            <Translate id="cloud.demos.title">
              From idle credits to shareable results in 45 seconds
            </Translate>
          }
          lead={
            <Translate id="cloud.demos.lead">
              Every output can live as a clickable Artifact link. Click through
              the interactive workflow preview and live artifact cards below.
            </Translate>
          }
        />

        <div className={styles.videoCard}>
          {DEMO_VIDEO_SLOT.embedUrl ? (
            DEMO_VIDEO_SLOT.kind === 'video' ? (
              <video
                className={styles.videoMedia}
                controls
                preload="metadata"
                poster={DEMO_VIDEO_SLOT.posterUrl ?? undefined}
                src={DEMO_VIDEO_SLOT.embedUrl}>
                <Translate id="cloud.video.fallback">
                  Video playback is not supported in this browser.
                </Translate>
              </video>
            ) : (
              <iframe
                className={styles.videoMedia}
                src={DEMO_VIDEO_SLOT.embedUrl}
                title={translate({
                  id: 'cloud.video.iframeTitle',
                  message: 'AstraBox Cloud 45-second productivity walkthrough',
                })}
                allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
                allowFullScreen
              />
            )
          ) : (
            <WorkflowShowcase />
          )}
        </div>

        <div className={styles.artifactGrid}>
          {LIVE_ARTIFACT_SLOTS.map((slot) => {
            const copy = artifactCopy(slot.id);
            return (
              <article key={slot.id} className={styles.artifactCard}>
                <ArtifactPreview kind={slot.previewKind} />
                <div className={styles.artifactBody}>
                  <div className={styles.artifactMeta}>
                    <span className={styles.artifactCat} data-tone={slot.tone}>
                      {copy.category}
                    </span>
                    <span className={styles.artifactStatus}>
                      {slot.liveUrl ? (
                        <Translate id="cloud.artifacts.status.live">
                          Live
                        </Translate>
                      ) : (
                        <Translate id="cloud.artifacts.status.slot">
                          Included template
                        </Translate>
                      )}
                    </span>
                  </div>
                  <Heading as="h3" className={styles.artifactTitle}>
                    {copy.title}
                  </Heading>
                  <p className={styles.artifactDesc}>{copy.body}</p>
                  {slot.liveUrl ? (
                    <Link className={styles.artifactLink} href={slot.liveUrl}>
                      <Translate id="cloud.artifacts.open">
                        Open interactive Artifact
                      </Translate>
                      <span aria-hidden="true"> →</span>
                    </Link>
                  ) : (
                    <span className={styles.artifactPlaceholderLabel}>
                      <Translate id="cloud.artifacts.pending">
                        Ready to run in AstraBox Cloud
                      </Translate>
                    </span>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      </div>
    </section>
  );
}

function PricingSection({loginUrl}: {loginUrl: string}) {
  return (
    <section id="pricing" className={styles.section}>
      <div className={styles.sectionInner}>
        <SectionHead
          index="03"
          eyebrow={<Translate id="cloud.pricing.eyebrow">Pricing</Translate>}
          title={
            <Translate id="cloud.pricing.title">
              Pay for cloud runtime only. Zero markup on your models.
            </Translate>
          }
          lead={
            <Translate id="cloud.pricing.lead">
              Scale by concurrent sandboxes from Free to Enterprise. Every plan
              supports universal BYOK across Anthropic, DeepSeek, OpenAI,
              Gemini, and ChatGPT with zero token markup.
            </Translate>
          }
        />

        <div className={styles.pricingGrid}>
          <article className={styles.planCard}>
            <div className={styles.planTop}>
              <div className={styles.planTag}>
                <Translate id="cloud.pricing.free.tag">Start free</Translate>
              </div>
              <Heading as="h3" className={styles.planName}>
                <Translate id="cloud.pricing.free.name">Free</Translate>
              </Heading>
              <div className={styles.priceRow}>
                <span className={styles.priceValue}>$0</span>
                <span className={styles.priceUnit}>
                  <Translate id="cloud.pricing.perMonth">/ month</Translate>
                </span>
              </div>
              <p className={styles.planSummary}>
                <Translate id="cloud.pricing.free.summary">
                  Get started with cloud Agents, automations, and shareable
                  Artifacts at no cost.
                </Translate>
              </p>
            </div>
            <ul className={styles.planFeatures}>
              <li>
                <Translate id="cloud.pricing.free.f1">
                  3 concurrent cloud sandboxes
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.free.f2">
                  Idle sandboxes sleep automatically
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.free.f3">
                  Cron schedules &amp; webhook triggers
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.free.f4">
                  Interactive Artifacts &amp; shareable links
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.free.f5">
                  Universal BYOK: Anthropic, DeepSeek, OpenAI, Gemini &amp;
                  ChatGPT (0% markup)
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <Link className={styles.planBtn} href={loginUrl}>
                <Translate id="cloud.pricing.free.cta">Start free</Translate>
              </Link>
            </div>
          </article>

          <article className={clsx(styles.planCard, styles.planFeatured)}>
            <div className={styles.planTop}>
              <div className={styles.planFeaturedRow}>
                <div className={styles.planTagFeatured}>
                  <Translate id="cloud.pricing.pro.badge">
                    Most Popular
                  </Translate>
                </div>
              </div>
              <Heading as="h3" className={styles.planName}>
                <Translate id="cloud.pricing.pro.name">Pro</Translate>
              </Heading>
              <div className={styles.priceRow}>
                <span className={styles.priceValue}>$39</span>
                <span className={styles.priceUnit}>
                  <Translate id="cloud.pricing.perMonth">/ month</Translate>
                </span>
              </div>
              <p className={styles.planSummary}>
                <Translate id="cloud.pricing.pro.summary">
                  Built for individuals turning monthly AI credits into daily
                  cloud automations.
                </Translate>
              </p>
            </div>
            <ul className={styles.planFeatures}>
              <li>
                <Translate id="cloud.pricing.pro.f1">
                  10 concurrent cloud sandboxes
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.pro.f2">
                  300 active sandbox hours / month (idle sleeps free)
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.pro.f3">
                  Always-on Cron schedules &amp; webhook triggers
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.pro.f4">
                  IM group chat (Telegram, Slack, Discord, Feishu)
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.pro.f5">
                  Persistent cloud workspace &amp; versioned live Artifacts
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <Link className={styles.planBtnPrimary} href={loginUrl}>
                <Translate id="cloud.pricing.pro.cta">Start free</Translate>
              </Link>
            </div>
          </article>

          <article className={styles.planCard}>
            <div className={styles.planTop}>
              <div className={styles.planTag}>
                <Translate id="cloud.pricing.team.tag">Collaboration</Translate>
              </div>
              <Heading as="h3" className={styles.planName}>
                <Translate id="cloud.pricing.team.name">Team</Translate>
              </Heading>
              <div className={styles.priceRow}>
                <span className={styles.priceValue}>$99</span>
                <span className={styles.priceUnit}>
                  <Translate id="cloud.pricing.perMonth">/ month</Translate>
                </span>
              </div>
              <p className={styles.planSummary}>
                <Translate id="cloud.pricing.team.summary">
                  Shared cloud workspace for teams running collaborative Agents
                  and team channels.
                </Translate>
              </p>
            </div>
            <ul className={styles.planFeatures}>
              <li>
                <Translate id="cloud.pricing.team.f1">
                  30 concurrent cloud sandboxes
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f2">
                  1,200 active sandbox hours / month (idle sleeps free)
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f3">
                  Multi-user collaboration &amp; shared team spaces
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f4">
                  Shared Cron schedules, webhooks &amp; IM bots
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f5">
                  Universal BYOK with centralized credential vault
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <Link className={styles.planBtn} href={loginUrl}>
                <Translate id="cloud.pricing.team.cta">Sign in</Translate>
              </Link>
            </div>
          </article>

          <article className={styles.planCard}>
            <div className={styles.planTop}>
              <div className={styles.planTag}>
                <Translate id="cloud.pricing.enterprise.tag">Scale</Translate>
              </div>
              <Heading as="h3" className={styles.planName}>
                <Translate id="cloud.pricing.enterprise.name">
                  Enterprise
                </Translate>
              </Heading>
              <div className={styles.priceRow}>
                <span className={styles.priceValue}>
                  <Translate id="cloud.pricing.enterprise.price">
                    Custom
                  </Translate>
                </span>
              </div>
              <p className={styles.planSummary}>
                <Translate id="cloud.pricing.enterprise.summary">
                  High-concurrency capacity, governance, and dedicated support
                  for large organizations.
                </Translate>
              </p>
            </div>
            <ul className={styles.planFeatures}>
              <li>
                <Translate id="cloud.pricing.enterprise.f1">
                  100 concurrent cloud sandboxes
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.enterprise.f2">
                  Dedicated sandbox capacity &amp; SLA
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.enterprise.f3">
                  SSO / OIDC, RBAC &amp; audit governance
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.enterprise.f4">
                  Private networking &amp; custom egress policies
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.enterprise.f5">
                  Self-hosted Apache-2.0 deployment option
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <Link className={styles.planBtn} href={GITHUB_REPO_URL}>
                <Translate id="cloud.pricing.enterprise.cta">
                  Contact us
                </Translate>
              </Link>
            </div>
          </article>
        </div>

        <div className={styles.transparencyStrip}>
          <div className={styles.transparencyItem}>
            <strong>
              <Translate id="cloud.pricing.idle.title">
                Idle sleeps free — 300h ≠ 12 days
              </Translate>
            </strong>
            <span>
              <Translate id="cloud.pricing.idle.body">
                Sandboxes wake on demand for Cron, webhooks, and @mentions, then
                sleep when idle. A daily briefing running twice a day for 5
                minutes uses only ~5 hours/month.
              </Translate>
            </span>
          </div>
          <div className={styles.transparencyItem}>
            <strong>
              <Translate id="cloud.pricing.byok.title">
                0% Token markup (Universal BYOK)
              </Translate>
            </strong>
            <span>
              <Translate id="cloud.pricing.byok.body">
                Connect Anthropic, DeepSeek, OpenAI, Gemini, Claude Max / Ultra
                credits, or ChatGPT allowances directly — AstraBox adds zero
                markup on token usage.
              </Translate>
            </span>
          </div>
          <div className={styles.transparencyItem}>
            <strong>
              <Translate id="cloud.pricing.oss.title">
                100% Apache-2.0 open source
              </Translate>
            </strong>
            <span>
              <Translate
                id="cloud.pricing.oss.body"
                values={{
                  quickstart: (
                    <Link to="/docs/quickstart">
                      <Translate id="cloud.pricing.oss.link">
                        self-host anytime →
                      </Translate>
                    </Link>
                  ),
                }}>
                {
                  'No lock-in. Run the exact same platform on your own Docker or Kubernetes servers — {quickstart}'
                }
              </Translate>
            </span>
          </div>
        </div>
      </div>
    </section>
  );
}

function AccessSection({loginUrl}: {loginUrl: string}) {
  return (
    <section id="access" className={styles.section}>
      <div className={styles.sectionInner}>
        <SectionHead
          index="04"
          eyebrow={<Translate id="cloud.access.eyebrow">Get started</Translate>}
          title={
            <Translate id="cloud.access.title">
              Launch your cloud Agent in under a minute
            </Translate>
          }
        />

        <div className={styles.accessStack}>
          <div className={styles.inviteBar}>
            <div className={styles.inviteBarCopy}>
              <div className={styles.accessCardTag}>
                <Translate id="cloud.access.cardTag">AstraBox Cloud</Translate>
              </div>
              <Heading as="h3" className={styles.inviteBarTitle}>
                <Translate id="cloud.access.cardTitle">
                  Ready to run with 0% token markup
                </Translate>
              </Heading>
              <p className={styles.inviteBarBody}>
                <Translate id="cloud.access.cardBody">
                  Start free with 3 concurrent sandboxes, connect your own
                  Anthropic, DeepSeek, OpenAI, Gemini, or ChatGPT credentials,
                  and scale to Pro, Team, or Enterprise anytime.
                </Translate>
              </p>
            </div>
            <div className={styles.inviteBarAction}>
              <div className={styles.accessBtnRow}>
                <Link className={styles.invitePrimaryBtn} href={loginUrl}>
                  <Translate id="cloud.access.ctaStartFree">
                    Start free
                  </Translate>
                </Link>
                <Link className={styles.inviteSecondaryBtn} href={loginUrl}>
                  <Translate id="cloud.access.ctaSignIn">Sign in</Translate>
                  <span aria-hidden="true"> →</span>
                </Link>
              </div>
              <div className={styles.inviteAltInline}>
                <Link to="/docs/quickstart">
                  <Translate id="cloud.access.selfHost">
                    Prefer self-hosting? Read the quickstart →
                  </Translate>
                </Link>
                <Link href={OPEN_DEMO_URL}>
                  <Translate id="cloud.access.demo">
                    Try the no-signup live demo →
                  </Translate>
                </Link>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}

const FAQ_ITEMS: {q: ReactNode; a: ReactNode}[] = [
  {
    q: (
      <Translate id="cloud.faq.claudeMax.q">
        How does AstraBox Cloud use Claude Max / Ultra free monthly API credits?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.claudeMax.a">
        Claude Max and Ultra plans often include $100–$200 in monthly API
        credits that reset if unused. Connect those credits once and let
        scheduled cloud tasks, group chat teammates, and Artifact builders keep
        generating value throughout the month instead of expiring idle.
      </Translate>
    ),
  },
  {
    q: (
      <Translate id="cloud.faq.chatgpt.q">
        How does OpenAI Sign in with ChatGPT subscription allowance work?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.chatgpt.a">
        When your OpenAI plan supports Sign in with ChatGPT allowance or monthly
        free API credits, AstraBox Cloud lets you route cloud Agent tasks
        through that allowance directly — alongside Anthropic, DeepSeek,
        OpenAI, Gemini, or any other BYOK provider.
      </Translate>
    ),
  },
  {
    q: (
      <Translate id="cloud.faq.markup.q">
        Is there any Token markup on top of my provider bills?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.markup.a">
        Zero. Token billing stays strictly between you and your model provider.
        AstraBox Cloud only charges for active cloud sandbox compute beyond the
        Free plan.
      </Translate>
    ),
  },
  {
    q: (
      <Translate id="cloud.faq.oss.q">
        How does AstraBox Cloud relate to the Apache-2.0 open-source edition?
      </Translate>
    ),
    a: (
      <Translate
        id="cloud.faq.oss.a"
        values={{
          quickstart: (
            <Link to="/docs/quickstart">
              <Translate id="cloud.faq.oss.link">quickstart guide</Translate>
            </Link>
          ),
        }}>
        {
          'It is the same 100% Apache-2.0 open-source platform. AstraBox Cloud simply saves you the setup and maintenance so you start in 60 seconds. Whenever you want to run it on your own servers, follow the {quickstart} with no lock-in.'
        }
      </Translate>
    ),
  },
  {
    q: (
      <Translate id="cloud.faq.plans.q">
        How do the Free, Pro, Team, and Enterprise plans scale?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.plans.a">
        Every plan supports universal BYOK across Anthropic, DeepSeek, OpenAI,
        Gemini, and ChatGPT with 0% token markup. Start free with 3 concurrent
        sandboxes, then upgrade as workloads grow to Pro (10 concurrent
        sandboxes, $39/mo), Team (30 concurrent sandboxes, $99/mo), or
        Enterprise (100 concurrent sandboxes, custom).
      </Translate>
    ),
  },
  {
    q: (
      <Translate id="cloud.faq.activeHours.q">
        Is 300 active sandbox hours enough for a full month?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.activeHours.a">
        Yes — only active task execution counts toward your quota. Sandboxes
        wake on demand for Cron schedules, webhooks, and @mentions and
        automatically sleep when idle with zero deduction, while workspace state
        and published Artifacts persist. At 5 minutes per run, 300 active hours
        covers ~3,600 cloud Agent runs every month.
      </Translate>
    ),
  },
  {
    q: (
      <Translate id="cloud.faq.silent.q">
        What does “silent group chat assistant” mean?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.silent.a">
        Add the assistant to Telegram, Slack, Discord, or Feishu without noisy
        interruptions on every message. It stays quiet until someone mentions
        it or triggers a workflow, then responds with concise answers, task
        updates, or a shareable Artifact link.
      </Translate>
    ),
  },
];

function FaqSection() {
  return (
    <section id="faq" className={styles.section}>
      <div className={styles.sectionInner}>
        <SectionHead
          index="05"
          eyebrow={<Translate id="cloud.faq.eyebrow">FAQ</Translate>}
          title={
            <Translate id="cloud.faq.title">
              Credits, pricing, and open-source self-hosting
            </Translate>
          }
        />
        <div className={styles.faqList}>
          {FAQ_ITEMS.map((item, idx) => (
            <details key={idx} className={styles.faqItem} open={idx === 0}>
              <summary className={styles.faqSummary}>
                <span>{item.q}</span>
                <span className={styles.faqToggle} aria-hidden="true" />
              </summary>
              <div className={styles.faqAnswer}>{item.a}</div>
            </details>
          ))}
        </div>
      </div>
    </section>
  );
}

export default function CloudPage(): ReactNode {
  const {siteConfig} = useDocusaurusContext();
  const fields = (siteConfig.customFields ?? {}) as CustomFields;
  const portalUrl = fields.cloudPortalUrl ?? DEFAULT_CLOUD_PORTAL_URL;
  const loginUrl = resolveCloudLoginUrl(portalUrl);

  return (
    <Layout
      title={translate({
        id: 'cloud.meta.title',
        message: 'AstraBox Cloud',
      })}
      description={translate({
        id: 'cloud.meta.description',
        message:
          'Turn monthly Claude Max / Ultra free API credits, OpenAI Sign in with ChatGPT allowances, and Anthropic, DeepSeek, OpenAI, Gemini, or any BYOK model into 24/7 cloud Agents in 60 seconds.',
      })}>
      <Hero loginUrl={loginUrl} />
      <main>
        <section className={styles.section}>
          <div className={styles.sectionInner}>
            <SectionHead
              index="01"
              eyebrow={<Translate id="cloud.value.eyebrow">Why Cloud</Translate>}
              title={
                <Translate id="cloud.value.title">
                  Turn idle credits into daily output without managing servers
                </Translate>
              }
            />
            <div className={styles.valueGrid}>
              {VALUE_CARDS.map((card, idx) => (
                <article key={idx} className={styles.valueCard}>
                  <div className={styles.cellHead}>
                    <Icon name={card.icon} tone={card.tone} />
                    <div className={styles.cellTag}>{card.tag}</div>
                  </div>
                  <Heading as="h3" className={styles.cellTitle}>
                    {card.title}
                  </Heading>
                  <p className={styles.cellBody}>{card.body}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <DemoSection />
        <PricingSection loginUrl={loginUrl} />
        <AccessSection loginUrl={loginUrl} />
        <FaqSection />
      </main>
    </Layout>
  );
}
