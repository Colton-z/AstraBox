import type {ReactNode} from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import Translate, {translate} from '@docusaurus/Translate';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import Layout from '@theme/Layout';
import Heading from '@theme/Heading';

import CloudWaitlistForm from '@site/src/components/CloudWaitlistForm';
import {
  DEFAULT_CLOUD_PORTAL_URL,
  DEMO_VIDEO_SLOT,
  LIVE_ARTIFACT_SLOTS,
  OPEN_DEMO_URL,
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

function Hero({portalUrl}: {portalUrl: string}) {
  return (
    <header className={styles.hero}>
      <div className={styles.starfield} aria-hidden="true" />
      <div className={styles.heroInner}>
        <div className={styles.heroCopy}>
          <div className={styles.eyebrow}>
            <span className={styles.eyeDot} aria-hidden="true" />
            <Translate id="cloud.hero.eyebrow">
              private beta · byok · 0% token markup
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
              OpenAI Sign in with ChatGPT allowances, and DeepSeek or any BYOK
              model into always-on cloud Agents — silent teammates in group
              chats, scheduled automations, and shareable live Artifacts.
            </Translate>
          </p>
          <div className={styles.ctaRow}>
            <a className={styles.btnPrimary} href="#waitlist">
              <Translate id="cloud.hero.ctaWaitlist">
                Apply for Private Beta
              </Translate>
            </a>
            <Link className={styles.btnSecondary} href={portalUrl}>
              <Translate id="cloud.hero.ctaInvite">
                Have an invite code? Sign in
              </Translate>
              <span aria-hidden="true"> →</span>
            </Link>
          </div>
          <p className={styles.heroNote}>
            <Translate id="cloud.hero.note">
              Founding invite codes waive 6 months of Pro compute ($234 value).
              No token markup · 100% Apache-2.0 open source.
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
            <span className={styles.flowDots} aria-hidden="true">
              <i />
              <i />
              <i />
            </span>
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
                  <span className={styles.chip}>DeepSeek / BYOK</span>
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
        Sign in with ChatGPT subscription allowances, monthly API credits, or
        DeepSeek keys in one cloud workspace — zero markup on every call.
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

function ArtifactPreview({kind}: {kind: CloudArtifactPreviewKind}) {
  if (kind === 'dashboard') {
    return (
      <div className={styles.previewCanvas} aria-hidden="true">
        <div className={styles.previewHeader}>
          <span className={styles.previewTitleBar} />
          <span className={styles.previewPill} />
        </div>
        <div className={styles.previewStats}>
          <span className={styles.previewStatBox} />
          <span className={styles.previewStatBox} />
          <span className={styles.previewStatBox} />
        </div>
        <div className={styles.previewBars}>
          <i style={{height: '38%'}} />
          <i style={{height: '64%'}} />
          <i style={{height: '52%'}} />
          <i style={{height: '82%'}} />
          <i style={{height: '71%'}} />
          <i style={{height: '94%'}} />
        </div>
      </div>
    );
  }

  if (kind === 'tracker') {
    return (
      <div className={styles.previewCanvas} aria-hidden="true">
        <div className={styles.previewHeader}>
          <span className={styles.previewTitleBar} />
          <span className={styles.previewPillMint} />
        </div>
        <div className={styles.previewRows}>
          <div className={styles.previewRow}>
            <span className={styles.previewDotMint} />
            <span className={styles.previewLineWide} />
            <span className={styles.previewBadge} />
          </div>
          <div className={styles.previewRow}>
            <span className={styles.previewDotAstra} />
            <span className={styles.previewLineMid} />
            <span className={styles.previewBadge} />
          </div>
          <div className={styles.previewRow}>
            <span className={styles.previewDotCitrine} />
            <span className={styles.previewLineWide} />
            <span className={styles.previewBadge} />
          </div>
          <div className={styles.previewRow}>
            <span className={styles.previewDotMint} />
            <span className={styles.previewLineShort} />
            <span className={styles.previewBadge} />
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.previewCanvas} aria-hidden="true">
      <div className={styles.previewHeader}>
        <span className={styles.previewTitleBar} />
        <span className={styles.previewPillPlasma} />
      </div>
      <div className={styles.previewSliders}>
        <div className={styles.previewSlider}>
          <span className={styles.previewLineShort} />
          <span className={styles.previewTrack}>
            <i style={{width: '72%'}} />
          </span>
        </div>
        <div className={styles.previewSlider}>
          <span className={styles.previewLineMid} />
          <span className={styles.previewTrack}>
            <i style={{width: '48%'}} />
          </span>
        </div>
      </div>
      <div className={styles.previewResult}>
        <span className={styles.previewLineShort} />
        <span className={styles.previewBigMetric} />
      </div>
    </div>
  );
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
              Every output can live as a clickable Artifact link. Watch the
              45-second walkthrough and explore the showcase slots below.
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
            <div className={styles.videoPlaceholder}>
              <div className={styles.videoPlaceholderTop}>
                <span className={styles.videoSlotTag}>
                  <Translate id="cloud.video.slotBadge">
                    45-second workflow overview
                  </Translate>
                </span>
                <span className={styles.videoDuration}>
                  {DEMO_VIDEO_SLOT.durationLabel}
                </span>
              </div>
              <div className={styles.videoCenter}>
                <span className={styles.playGlyph} aria-hidden="true">
                  <svg viewBox="0 0 24 24" width="22" height="22" fill="currentColor">
                    <path d="M8 6.5v11l9-5.5-9-5.5z" />
                  </svg>
                </span>
                <Heading as="h3" className={styles.videoTitle}>
                  <Translate id="cloud.video.placeholderTitle">
                    Connect credits, start a silent group chat assistant, ship a live Artifact
                  </Translate>
                </Heading>
                <p className={styles.videoNote}>
                  <Translate id="cloud.video.placeholderNote">
                    Live product walkthrough recording launching with Wave 1 — try
                    the live demo or request a Founding code below.
                  </Translate>
                </p>
              </div>
              <ol className={styles.chapterStrip}>
                <li>
                  <span className={styles.chapterTime}>00:00</span>
                  <span>
                    <Translate id="cloud.video.ch1">
                      Connect Claude Max / ChatGPT / DeepSeek credits
                    </Translate>
                  </span>
                </li>
                <li>
                  <span className={styles.chapterTime}>00:15</span>
                  <span>
                    <Translate id="cloud.video.ch2">
                      Add to group chat &amp; enable daily schedule
                    </Translate>
                  </span>
                </li>
                <li>
                  <span className={styles.chapterTime}>00:32</span>
                  <span>
                    <Translate id="cloud.video.ch3">
                      Share the generated live interactive Artifact
                    </Translate>
                  </span>
                </li>
              </ol>
            </div>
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
                        Ready to run in Private Beta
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

function PricingSection() {
  return (
    <section id="pricing" className={styles.section}>
      <div className={styles.sectionInner}>
        <SectionHead
          index="03"
          eyebrow={<Translate id="cloud.pricing.eyebrow">Private Beta pricing</Translate>}
          title={
            <Translate id="cloud.pricing.title">
              Pay for cloud runtime only. Zero markup on your models.
            </Translate>
          }
          lead={
            <Translate id="cloud.pricing.lead">
              All plans run on your own BYOK keys or existing provider credits.
              Founding Beta invite codes waive 6 full months of Pro compute
              ($234 value).
            </Translate>
          }
        />

        <div className={styles.pricingGrid}>
          <article className={styles.planCard}>
            <div className={styles.planTop}>
              <div className={styles.planTag}>
                <Translate id="cloud.pricing.starter.tag">Trial</Translate>
              </div>
              <Heading as="h3" className={styles.planName}>
                <Translate id="cloud.pricing.starter.name">Starter / Free</Translate>
              </Heading>
              <div className={styles.priceRow}>
                <span className={styles.priceValue}>$0</span>
                <span className={styles.priceUnit}>
                  <Translate id="cloud.pricing.perMonth">/ month</Translate>
                </span>
              </div>
              <p className={styles.planSummary}>
                <Translate id="cloud.pricing.starter.summary">
                  Test real Agent workflows with no credit card required.
                </Translate>
              </p>
            </div>
            <ul className={styles.planFeatures}>
              <li>
                <Translate id="cloud.pricing.starter.f1">
                  30 active sandbox hours / month (idle sleeps free)
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.starter.f2">
                  1 concurrent cloud sandbox run
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.starter.f3">
                  Interactive Artifact previews
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.starter.f4">
                  Bring your own model credits (0% markup)
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <Link className={styles.planBtn} href={OPEN_DEMO_URL}>
                <Translate id="cloud.pricing.starter.cta">
                  Try live demo →
                </Translate>
              </Link>
            </div>
          </article>

          <article className={clsx(styles.planCard, styles.planFeatured)}>
            <div className={styles.planTop}>
              <div className={styles.planFeaturedRow}>
                <div className={styles.planTagFeatured}>
                  <Translate id="cloud.pricing.pro.badge">
                    Recommended · Founding Beta
                  </Translate>
                </div>
              </div>
              <Heading as="h3" className={styles.planName}>
                <Translate id="cloud.pricing.pro.name">Pro</Translate>
              </Heading>
              <div className={styles.priceRow}>
                <span className={styles.priceStrike}>$39</span>
                <span className={styles.priceValue}>$0</span>
                <span className={styles.priceUnit}>
                  <Translate id="cloud.pricing.pro.betaUnit">
                    for 6 months (Founding invite · $234 value)
                  </Translate>
                </span>
              </div>
              <div className={styles.foundingCallout}>
                <Translate id="cloud.pricing.pro.callout">
                  List price $39/mo. Limited Founding invite codes waive 6 full
                  months of cloud compute ($234 value) — no credit card required.
                </Translate>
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
                  300 active sandbox hours / month (idle sleeps free · ~3,600 runs)
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.pro.f2">
                  2–3 concurrent Agent runs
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
                  Persistent cloud workspace &amp; shareable live Artifacts
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <a className={styles.planBtnPrimary} href="#waitlist">
                <Translate id="cloud.pricing.pro.cta">
                  Apply for Founding Beta
                </Translate>
              </a>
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
                  1,200 active sandbox hours / month (idle sleeps free)
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f2">
                  Multi-user collaboration &amp; shared team spaces
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f3">
                  Shared Cron schedules, webhooks &amp; IM bots
                </Translate>
              </li>
              <li>
                <Translate id="cloud.pricing.team.f4">
                  Priority Private Beta onboarding &amp; higher concurrency
                </Translate>
              </li>
            </ul>
            <div className={styles.planFoot}>
              <a className={styles.planBtn} href="#waitlist">
                <Translate id="cloud.pricing.team.cta">
                  Request Team access
                </Translate>
              </a>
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
                0% Token markup (BYOK / own credits)
              </Translate>
            </strong>
            <span>
              <Translate id="cloud.pricing.byok.body">
                Model usage goes straight to your Claude Max / Ultra free API
                credits, OpenAI ChatGPT / API allowance, DeepSeek, or custom
                keys.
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

function AccessSection({portalUrl}: {portalUrl: string}) {
  return (
    <section id="access" className={styles.section}>
      <div className={styles.sectionInner}>
        <SectionHead
          index="04"
          eyebrow={<Translate id="cloud.access.eyebrow">Get access</Translate>}
          title={
            <Translate id="cloud.access.title">
              Sign in with an invite code, or join the waitlist
            </Translate>
          }
        />

        <div className={styles.accessGrid}>
          <div className={styles.inviteCard}>
            <div className={styles.accessCardTag}>
              <Translate id="cloud.invite.tag">Option A · Invited users</Translate>
            </div>
            <Heading as="h3" className={styles.accessCardTitle}>
              <Translate id="cloud.invite.title">
                Already have an invite code?
              </Translate>
            </Heading>
            <p className={styles.accessCardBody}>
              <Translate id="cloud.invite.body">
                Jump straight into AstraBox Cloud, redeem your Founding code for
                6 months of waived Pro compute ($234 value), and connect your
                first model allowance in under a minute.
              </Translate>
            </p>
            <Link className={styles.invitePrimaryBtn} href={portalUrl}>
              <Translate id="cloud.invite.cta">Open AstraBox Cloud</Translate>
              <span aria-hidden="true"> →</span>
            </Link>
            <div className={styles.inviteUrlNote}>
              <span className={styles.inviteUrlLabel}>
                <Translate id="cloud.invite.urlLabel">Portal:</Translate>
              </span>
              <code>{portalUrl}</code>
            </div>
            <div className={styles.inviteAlt}>
              <Link to="/docs/quickstart">
                <Translate id="cloud.invite.selfHost">
                  Prefer self-hosting? Read the quickstart →
                </Translate>
              </Link>
              <Link href={OPEN_DEMO_URL}>
                <Translate id="cloud.invite.demo">
                  Try the no-signup live demo →
                </Translate>
              </Link>
            </div>
          </div>

          <div id="waitlist" className={styles.waitlistCard}>
            <div className={styles.accessCardTag}>
              <Translate id="cloud.waitlist.tag">Option B · Private Beta</Translate>
            </div>
            <Heading as="h3" className={styles.accessCardTitle}>
              <Translate id="cloud.waitlist.title">
                Request Private Beta access
              </Translate>
            </Heading>
            <p className={styles.accessCardBody}>
              <Translate id="cloud.waitlist.intro">
                Share the workflow you want to automate first and which model
                credits you hold. Founding Beta invites roll out weekly.
              </Translate>
            </p>
            <CloudWaitlistForm />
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
        through that allowance directly — alongside standard OpenAI API keys,
        DeepSeek, or any other BYOK provider.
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
        AstraBox Cloud only charges for active cloud sandbox compute after the
        free trial or waived Founding Beta months end.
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
      <Translate id="cloud.faq.founding.q">
        What does a Founding Beta invite code waive?
      </Translate>
    ),
    a: (
      <Translate id="cloud.faq.founding.a">
        Founding invite codes waive 6 full months of Pro cloud compute fees
        ($39/mo list price · $234 total value), giving you 300 active sandbox
        hours per month (idle sleeps free), 2–3 concurrent runs, Cron schedules,
        webhooks, IM group chats, and persistent workspaces.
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

  return (
    <Layout
      title={translate({
        id: 'cloud.meta.title',
        message: 'AstraBox Cloud Private Beta',
      })}
      description={translate({
        id: 'cloud.meta.description',
        message:
          'Turn monthly Claude Max / Ultra free API credits, OpenAI Sign in with ChatGPT allowances, and DeepSeek or BYOK models into 24/7 cloud Agents in 60 seconds.',
      })}>
      <Hero portalUrl={portalUrl} />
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
        <PricingSection />
        <AccessSection portalUrl={portalUrl} />
        <FaqSection />
      </main>
    </Layout>
  );
}
