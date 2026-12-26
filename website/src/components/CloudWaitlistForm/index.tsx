import {useId, useState, type FormEvent, type ReactNode} from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import Translate, {translate} from '@docusaurus/Translate';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';

import {
  CREDIT_OPTION_IDS,
  DEFAULT_CLOUD_API_BASE_URL,
  DEFAULT_CLOUD_WAITLIST_PATH,
  GITHUB_REPO_URL,
  OPEN_DEMO_URL,
  resolveWaitlistEndpoint,
  type CreditOptionId,
} from '@site/src/data/cloudConfig';

import styles from './styles.module.css';

type FormStatus = 'idle' | 'submitting' | 'success' | 'error';

type ValidationErrors = {
  email?: string;
  scenario?: string;
};

type CustomFields = {
  cloudApiBaseUrl?: string;
  cloudWaitlistPath?: string;
};

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const REQUEST_TIMEOUT_MS = 10000;

function creditLabel(id: CreditOptionId): string {
  switch (id) {
    case 'claude_max_credits':
      return translate({
        id: 'cloud.waitlist.credits.claudeMax',
        message: 'Claude Max / Ultra free API credits',
      });
    case 'chatgpt_subscription':
      return translate({
        id: 'cloud.waitlist.credits.chatgptSub',
        message: 'ChatGPT subscription (Sign in with ChatGPT)',
      });
    case 'openai_api_credits':
      return translate({
        id: 'cloud.waitlist.credits.openaiApi',
        message: 'OpenAI API credits',
      });
    case 'deepseek':
      return translate({
        id: 'cloud.waitlist.credits.deepseek',
        message: 'DeepSeek',
      });
    case 'other':
      return translate({
        id: 'cloud.waitlist.credits.other',
        message: 'Other',
      });
  }
}

export default function CloudWaitlistForm(): ReactNode {
  const {siteConfig, i18n} = useDocusaurusContext();
  const fields = (siteConfig.customFields ?? {}) as CustomFields;
  const endpoint = resolveWaitlistEndpoint(
    fields.cloudApiBaseUrl ?? DEFAULT_CLOUD_API_BASE_URL,
    fields.cloudWaitlistPath ?? DEFAULT_CLOUD_WAITLIST_PATH,
  );

  const emailId = useId();
  const scenarioId = useId();
  const emailErrorId = useId();
  const scenarioErrorId = useId();
  const creditsHintId = useId();

  const [email, setEmail] = useState('');
  const [scenario, setScenario] = useState('');
  const [selectedCredits, setSelectedCredits] = useState<CreditOptionId[]>([]);
  const [errors, setErrors] = useState<ValidationErrors>({});
  const [status, setStatus] = useState<FormStatus>('idle');
  const [errorDetail, setErrorDetail] = useState<string>('');
  const [copied, setCopied] = useState(false);

  function toggleCredit(id: CreditOptionId) {
    setSelectedCredits((current) =>
      current.includes(id)
        ? current.filter((item) => item !== id)
        : [...current, id],
    );
  }

  function validate(): ValidationErrors {
    const next: ValidationErrors = {};
    const trimmedEmail = email.trim();
    const trimmedScenario = scenario.trim();
    if (!trimmedEmail || !EMAIL_PATTERN.test(trimmedEmail)) {
      next.email = translate({
        id: 'cloud.waitlist.error.invalidEmail',
        message: 'Enter a valid email address.',
      });
    }
    if (trimmedScenario.length < 4) {
      next.scenario = translate({
        id: 'cloud.waitlist.error.scenarioRequired',
        message: 'Share a brief note on the workflow you want to run first.',
      });
    }
    return next;
  }

  async function submitRequest() {
    setStatus('submitting');
    setErrorDetail('');
    setCopied(false);

    const controller = new AbortController();
    const timer = window.setTimeout(
      () => controller.abort(),
      REQUEST_TIMEOUT_MS,
    );

    try {
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          email: email.trim(),
          scenario: scenario.trim(),
          modelCredits: selectedCredits,
          locale: i18n.currentLocale,
          source: 'website-cloud-beta',
          submittedAt: new Date().toISOString(),
        }),
        signal: controller.signal,
      });

      if (!response.ok) {
        setStatus('error');
        setErrorDetail(`HTTP ${response.status}`);
        return;
      }

      setStatus('success');
    } catch (err) {
      setStatus('error');
      if (err instanceof DOMException && err.name === 'AbortError') {
        setErrorDetail(
          translate({
            id: 'cloud.waitlist.error.timeout',
            message: 'Request timed out',
          }),
        );
      } else {
        setErrorDetail(
          translate({
            id: 'cloud.waitlist.error.network',
            message: 'Waitlist endpoint unavailable',
          }),
        );
      }
    } finally {
      window.clearTimeout(timer);
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const nextErrors = validate();
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) {
      return;
    }
    void submitRequest();
  }

  async function handleCopySummary() {
    const labels =
      selectedCredits.length > 0
        ? selectedCredits.map(creditLabel).join(', ')
        : translate({
            id: 'cloud.waitlist.summary.noneSelected',
            message: 'Not specified',
          });
    const summary = [
      `AstraBox Cloud Private Beta`,
      `Email: ${email.trim()}`,
      `Scenario: ${scenario.trim()}`,
      `Credits: ${labels}`,
      `Locale: ${i18n.currentLocale}`,
    ].join('\n');

    try {
      await navigator.clipboard.writeText(summary);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  function resetForm() {
    setStatus('idle');
    setErrorDetail('');
    setCopied(false);
    setEmail('');
    setScenario('');
    setSelectedCredits([]);
    setErrors({});
  }

  if (status === 'success') {
    return (
      <div className={styles.successBox} role="status" aria-live="polite">
        <div className={styles.successTag}>
          <Translate id="cloud.waitlist.success.tag">
            Request received
          </Translate>
        </div>
        <h3 className={styles.successTitle}>
          <Translate id="cloud.waitlist.success.title">
            You are on the Private Beta waitlist
          </Translate>
        </h3>
        <p className={styles.successBody}>
          <Translate
            id="cloud.waitlist.success.body"
            values={{email: <strong>{email.trim()}</strong>}}>
            {
              'Invites roll out in batches to {email}. Founding codes waive 3 months of Pro compute fees once activated.'
            }
          </Translate>
        </p>
        {selectedCredits.length > 0 && (
          <div className={styles.summaryChips}>
            {selectedCredits.map((id) => (
              <span key={id} className={styles.summaryChip}>
                {creditLabel(id)}
              </span>
            ))}
          </div>
        )}
        <div className={styles.successActions}>
          <button
            type="button"
            className={styles.secondaryBtn}
            onClick={resetForm}>
            <Translate id="cloud.waitlist.success.another">
              Submit another request
            </Translate>
          </button>
          <Link className={styles.inlineLink} href={OPEN_DEMO_URL}>
            <Translate id="cloud.waitlist.fallback.demo">
              Try live demo →
            </Translate>
          </Link>
        </div>
      </div>
    );
  }

  return (
    <form className={styles.form} onSubmit={handleSubmit} noValidate>
      <div className={styles.field}>
        <label htmlFor={emailId} className={styles.label}>
          <Translate id="cloud.waitlist.email.label">Work or personal email</Translate>
          <span className={styles.required} aria-hidden="true">
            *
          </span>
        </label>
        <input
          id={emailId}
          name="email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(event) => {
            setEmail(event.target.value);
            if (errors.email) {
              setErrors((prev) => ({...prev, email: undefined}));
            }
          }}
          placeholder={translate({
            id: 'cloud.waitlist.email.placeholder',
            message: 'you@example.com',
          })}
          aria-invalid={Boolean(errors.email)}
          aria-describedby={errors.email ? emailErrorId : undefined}
          className={clsx(styles.input, errors.email && styles.inputInvalid)}
        />
        {errors.email && (
          <p id={emailErrorId} className={styles.fieldError} role="alert">
            {errors.email}
          </p>
        )}
      </div>

      <div className={styles.field}>
        <label htmlFor={scenarioId} className={styles.label}>
          <Translate id="cloud.waitlist.scenario.label">
            What workflow do you want to run first?
          </Translate>
          <span className={styles.required} aria-hidden="true">
            *
          </span>
        </label>
        <textarea
          id={scenarioId}
          name="scenario"
          rows={3}
          required
          value={scenario}
          onChange={(event) => {
            setScenario(event.target.value);
            if (errors.scenario) {
              setErrors((prev) => ({...prev, scenario: undefined}));
            }
          }}
          placeholder={translate({
            id: 'cloud.waitlist.scenario.placeholder',
            message:
              'Daily Slack or Feishu digest, scheduled research report, repo PR helper, or shareable interactive Artifact...',
          })}
          aria-invalid={Boolean(errors.scenario)}
          aria-describedby={errors.scenario ? scenarioErrorId : undefined}
          className={clsx(styles.textarea, errors.scenario && styles.inputInvalid)}
        />
        {errors.scenario && (
          <p id={scenarioErrorId} className={styles.fieldError} role="alert">
            {errors.scenario}
          </p>
        )}
      </div>

      <fieldset className={styles.fieldset} aria-describedby={creditsHintId}>
        <legend className={styles.label}>
          <Translate id="cloud.waitlist.credits.label">
            Model credits or subscriptions you already hold
          </Translate>
        </legend>
        <p id={creditsHintId} className={styles.hint}>
          <Translate id="cloud.waitlist.credits.hint">
            Select all that apply. Helps prioritize Founding Beta onboarding.
          </Translate>
        </p>
        <div className={styles.creditGrid}>
          {CREDIT_OPTION_IDS.map((id) => {
            const checked = selectedCredits.includes(id);
            return (
              <label
                key={id}
                className={clsx(
                  styles.creditOption,
                  checked && styles.creditOptionChecked,
                )}>
                <input
                  type="checkbox"
                  name="modelCredits"
                  value={id}
                  checked={checked}
                  onChange={() => toggleCredit(id)}
                  className={styles.checkbox}
                />
                <span>{creditLabel(id)}</span>
              </label>
            );
          })}
        </div>
      </fieldset>

      {status === 'error' && (
        <div className={styles.errorBox} role="alert" aria-live="polite">
          <p className={styles.errorTitle}>
            <Translate id="cloud.waitlist.error.title">
              Could not reach the waitlist endpoint right now
            </Translate>
            {errorDetail ? ` (${errorDetail})` : ''}
          </p>
          <p className={styles.errorBody}>
            <Translate
              id="cloud.waitlist.error.body"
              values={{endpoint: <code>{endpoint}</code>}}>
              {
                'Entered details are kept above. Try again once {endpoint} is reachable, or copy the summary and share it via GitHub while exploring the live demo.'
              }
            </Translate>
          </p>
          <div className={styles.errorActions}>
            <button
              type="button"
              className={styles.secondaryBtn}
              onClick={() => void submitRequest()}>
              <Translate id="cloud.waitlist.error.retry">Retry</Translate>
            </button>
            <button
              type="button"
              className={styles.secondaryBtn}
              onClick={() => void handleCopySummary()}>
              {copied ? (
                <Translate id="cloud.waitlist.error.copied">
                  Summary copied
                </Translate>
              ) : (
                <Translate id="cloud.waitlist.error.copy">
                  Copy summary
                </Translate>
              )}
            </button>
            <Link className={styles.inlineLink} href={GITHUB_REPO_URL}>
              GitHub →
            </Link>
            <Link className={styles.inlineLink} href={OPEN_DEMO_URL}>
              <Translate id="cloud.waitlist.fallback.demo">
                Try live demo →
              </Translate>
            </Link>
          </div>
        </div>
      )}

      <div className={styles.submitRow}>
        <button
          type="submit"
          disabled={status === 'submitting'}
          className={styles.submitBtn}>
          {status === 'submitting' ? (
            <Translate id="cloud.waitlist.submit.loading">
              Submitting...
            </Translate>
          ) : (
            <Translate id="cloud.waitlist.submit.label">
              Request Private Beta invite
            </Translate>
          )}
        </button>
        <p className={styles.privacyNote}>
          <Translate id="cloud.waitlist.privacy">
            Used only for Private Beta onboarding. No spam, no credit card.
          </Translate>
        </p>
      </div>
    </form>
  );
}
