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
type ErrorKind = 'generic' | 'rate_limited';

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
  const [alreadyRegistered, setAlreadyRegistered] = useState(false);
  const [errorKind, setErrorKind] = useState<ErrorKind>('generic');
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
    setAlreadyRegistered(false);
    setErrorKind('generic');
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
          use_case: scenario.trim(),
          model_sources: selectedCredits,
          locale: i18n.currentLocale,
          source: 'website-cloud-beta',
        }),
        signal: controller.signal,
      });

      if (response.status === 429) {
        const retryAfter = response.headers.get('Retry-After')?.trim() ?? '';
        const retrySeconds = /^\d+$/.test(retryAfter) ? Number(retryAfter) : 0;
        setStatus('error');
        setErrorKind('rate_limited');
        setErrorDetail(
          retrySeconds > 0 ? `HTTP 429 · ${retrySeconds}s` : 'HTTP 429',
        );
        return;
      }

      if (!response.ok) {
        setStatus('error');
        setErrorKind('generic');
        setErrorDetail(`HTTP ${response.status}`);
        return;
      }

      let isAlreadyRegistered = false;
      if (response.status === 200 || response.status === 201) {
        try {
          const payload: unknown = await response.json();
          if (typeof payload === 'object' && payload !== null) {
            const record = payload as {
              already_registered?: unknown;
              data?: unknown;
            };
            const data =
              typeof record.data === 'object' && record.data !== null
                ? (record.data as {already_registered?: unknown})
                : null;
            if (
              record.already_registered === true ||
              data?.already_registered === true
            ) {
              isAlreadyRegistered = true;
            }
          }
        } catch {
          // Empty or non-JSON 200/201 response still counts as success.
        }
      }

      setAlreadyRegistered(isAlreadyRegistered);
      setStatus('success');
    } catch (err) {
      setStatus('error');
      setErrorKind('generic');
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
    setAlreadyRegistered(false);
    setErrorKind('generic');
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
          {alreadyRegistered ? (
            <Translate id="cloud.waitlist.success.alreadyTag">
              Already on the waitlist
            </Translate>
          ) : (
            <Translate id="cloud.waitlist.success.tag">
              Request received
            </Translate>
          )}
        </div>
        <h3 className={styles.successTitle}>
          {alreadyRegistered ? (
            <Translate id="cloud.waitlist.success.alreadyTitle">
              This email is already registered
            </Translate>
          ) : (
            <Translate id="cloud.waitlist.success.title">
              You are on the Private Beta waitlist
            </Translate>
          )}
        </h3>
        <p className={styles.successBody}>
          {alreadyRegistered ? (
            <Translate
              id="cloud.waitlist.success.alreadyBody"
              values={{email: <strong>{email.trim()}</strong>}}>
              {
                'We already have {email} on the Private Beta waitlist — no need to submit again. Private Beta seats roll out in weekly batches, and invited accounts unlock priority access and Founding benefits.'
              }
            </Translate>
          ) : (
            <Translate
              id="cloud.waitlist.success.body"
              values={{email: <strong>{email.trim()}</strong>}}>
              {
                'Private Beta seats roll out in weekly batches to {email}. If you receive a private Founding invite code, your invite link unlocks priority access and Founding benefits.'
              }
            </Translate>
          )}
        </p>
        {!alreadyRegistered && selectedCredits.length > 0 && (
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
          name="use_case"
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
                  name="model_sources"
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
            {errorKind === 'rate_limited' ? (
              <Translate id="cloud.waitlist.error.rateLimitedTitle">
                Too many requests — please wait a moment
              </Translate>
            ) : (
              <Translate id="cloud.waitlist.error.title">
                Could not reach the waitlist endpoint right now
              </Translate>
            )}
            {errorDetail ? ` (${errorDetail})` : ''}
          </p>
          <p className={styles.errorBody}>
            {errorKind === 'rate_limited' ? (
              <Translate id="cloud.waitlist.error.rateLimitedBody">
                Your request hit the rate limit. Entered details are kept above — please wait a minute before retrying, or explore the live demo in the meantime.
              </Translate>
            ) : (
              <Translate
                id="cloud.waitlist.error.body"
                values={{endpoint: <code>{endpoint}</code>}}>
                {
                  'Entered details are kept above. Try again once {endpoint} is reachable, or copy the summary and share it via GitHub while exploring the live demo.'
                }
              </Translate>
            )}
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
