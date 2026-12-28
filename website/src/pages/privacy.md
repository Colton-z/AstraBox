---
title: Privacy Policy
description: How Prescian Labs, LLC collects, uses, and protects information for AstraBox Cloud.
---

# Privacy Policy

**Effective Date:** December 27, 2026

This Privacy Policy explains how **Prescian Labs, LLC** ("Prescian Labs", "we", "us", or "our") collects, uses, and protects information when you visit `https://www.astrabox.ai` or use **AstraBox Cloud**, including `https://cloud.astrabox.ai` and `https://auth.cloud.astrabox.ai` (collectively, the "Service").

The open-source AstraBox codebase (licensed under Apache-2.0) is self-hostable; when you self-host AstraBox on your own infrastructure, this Privacy Policy does not govern your deployment.

## 1. Information We Collect

### Account & Authentication Data
When you create an account or sign in through our authentication service (`auth.cloud.astrabox.ai`), we collect the identifiers required to provision and secure your account:
- **Password Sign-Up:** username, display name, email address, and a salted bcrypt password hash.
- **Google OAuth (`openid`, `email`, `profile`):** your Google account identifier, primary email address, email verification status, display name, and profile avatar URL.
- **GitHub OAuth (`read:user`, `user:email`):** your GitHub account identifier, username, display name, verified email address, and profile avatar URL.

### Beta Access & Waitlist Data
If you apply for the Private Beta waitlist or redeem an invite code, we collect the email address and optional onboarding details you submit (such as intended use case or team size).

### Service & Workspace Data
When you use AstraBox Cloud, we store the data necessary to operate your isolated sandboxes, sessions, scheduled automations, uploaded files, and generated artifacts.

### Bring-Your-Own-Key (BYOK) & Model Credentials
If you connect third-party model provider API keys or authorized account connections (for example, an Anthropic API key or OpenAI Sign in with ChatGPT Plan session), those credentials are stored encrypted at rest and used solely to fulfill requests you initiate inside your workspace.

### Operational & Security Logs
We process standard request metadata such as IP address, user-agent, timestamps, error diagnostics, and anti-abuse verification signals (Cloudflare Turnstile and WAF rate-limiting).

## 2. How We Use Information

We use the information we collect solely to:
- Authenticate your identity and manage your account and session security;
- Provision, operate, and isolate your AstraBox Cloud workspaces and automations;
- Enforce Private Beta invite gating, rate limits, and abuse prevention;
- Send transactional account notices (such as verification codes, invite confirmations, or critical security alerts);
- Respond to support requests sent to `support@astrabox.ai`.

## 3. Google API Services User Data Policy (Limited Use)

AstraBox Cloud's use and transfer of information received from Google APIs adheres to the **Google API Services User Data Policy**, including the **Limited Use** requirements:
- We access only basic identity scopes (`openid`, `email`, `profile`) strictly to sign you in and create or link your AstraBox Cloud account.
- We **do not** sell Google user data.
- We **do not** use Google user data for advertising or marketing profiling.
- We **do not** transfer Google user data to third parties except as necessary to provide or secure the Service, comply with law, or with your explicit direction.
- We **do not** use Google user data or your workspace contents to train AI or machine-learning models.

## 4. Infrastructure & Service Providers

We rely on a limited set of infrastructure providers to deliver the Service:
- **Cloudflare** for DNS, edge proxying, WAF rate limiting, Turnstile bot protection, and transactional email routing/delivery.
- **US-based bare-metal compute providers** hosting our application servers, databases, and isolated user sandboxes.
- **User-selected LLM providers** (only when you configure a key or authorized session and submit prompts to them).

We do not sell personal information to data brokers.

## 5. Security & Retention

We protect data using TLS in transit, network and sandbox isolation, strict access controls, and encrypted storage for secrets and credentials. We retain account and workspace data for as long as your account remains active or as required to meet legal, security, or billing obligations.

## 6. Your Rights & Account Deletion

You may request access to, correction of, export of, or deletion of your account and associated personal data at any time by emailing [support@astrabox.ai](mailto:support@astrabox.ai). We will verify ownership of the email address associated with the account and complete deletion requests promptly, except where limited retention is required by law or security records.

You can also revoke AstraBox Cloud's OAuth access at any time from your Google Account permissions or GitHub Authorized OAuth Apps settings.

## 7. Contact

**Prescian Labs, LLC**  
3439 SE Hawthorne Blvd #1074  
Portland, OR 97214, United States  
Email: [support@astrabox.ai](mailto:support@astrabox.ai)

We may update this Privacy Policy from time to time and will post any revised version on this page with an updated effective date.
