# AstraBox documentation site

The site uses Docusaurus. English source documents live in `../docs`; Simplified
Chinese translations live under `i18n/zh-Hans`.

Every page is published in both languages: an English change needs the matching
Simplified Chinese change in the same commit.

## Local development

From the repository root, use the Node.js release pinned in `.nvmrc`:

```bash
python3 scripts/node-toolchain.py npm --prefix website ci
python3 scripts/node-toolchain.py npm --prefix website run start
```

To open the Chinese site directly, run:

```bash
python3 scripts/node-toolchain.py npm --prefix website run start -- --locale zh-Hans
```

## Checks

Local static checks:

```bash
python3 scripts/checks/comment_style.py
python3 scripts/node-toolchain.py npm --prefix website run typecheck
git diff --check
```

Run the tests and the production build from a checkout containing the candidate
documents:

```bash
python3 scripts/node-toolchain.py npm --prefix website run build
python3 scripts/node-toolchain.py npm --prefix tests/e2e/browser ci
python3 scripts/node-toolchain.py npm --prefix tests/e2e/browser run install:browser -- --with-deps
python3 scripts/node-toolchain.py npm --prefix tests/e2e/browser run test:website
```

The browser setup uses Playwright's supported `--with-deps` installation;
downloading Chromium alone does not install its Linux shared libraries. This
step needs permission to install system packages. See
[Playwright browser dependencies](https://playwright.dev/docs/browsers#install-system-dependencies).

The production build generates both locales in `website/build/`. The website
browser configuration serves the site locally; it does not deploy AstraBox,
create sandboxes or call a model. It checks both languages,
navigation, local links, accessibility and responsive layout. Do not run the
product E2E lanes for a documentation-only change.

## Deployment (Cloudflare Pages)

Production (`https://www.astrabox.ai`) is hosted on Cloudflare Pages:

- Project: `astrabox-website` (`https://astrabox-website.pages.dev`)
- Custom domain: `www.astrabox.ai` (apex `astrabox.ai` keeps a proxied `AAAA 100::` record and a 301 dynamic redirect to `https://www.astrabox.ai` preserving path and query string)
- Security headers: `website/static/_headers` (copied into `website/build/_headers` during `npm run build` and applied by Cloudflare Pages: HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`)
- Build output: `website/build`

### Manual deploy

```bash
cd website
npm ci
npm run build
CLOUDFLARE_ACCOUNT_ID=<account-id> CLOUDFLARE_API_TOKEN=<scoped-token> \
  npx wrangler pages deploy build --project-name=astrabox-website --branch=main
```

Use a short-lived API token scoped to **Account: Cloudflare Pages Edit** (and **Zone: DNS Edit** on `astrabox.ai` only when binding or updating `www.astrabox.ai`).

### CI deployment

[`.github/workflows/website.yml`](../.github/workflows/website.yml) verifies `typecheck`, `build`, and Playwright website tests on pull requests and pushes to `main`. When repository secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are configured, pushes to `main` (and manual `workflow_dispatch` runs) also deploy `website/build` to `astrabox-website` via Wrangler.

### Rollback to AWS CloudFront

The previous AWS Amplify / CloudFront origin is preserved for rollback:

- Origin target: `dvbgvqqbis0kx.cloudfront.net`
- To roll back: remove `www.astrabox.ai` from the Cloudflare Pages `astrabox-website` custom domains, then recreate/update the DNS record `www.astrabox.ai` as `CNAME dvbgvqqbis0kx.cloudfront.net` (`proxied: false`). Do not modify `cloud.astrabox.ai`, `auth.cloud.astrabox.ai`, `demo.astrabox.ai`, or `*.sbx.*` records.
