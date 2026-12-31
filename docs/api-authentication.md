# Authentication

> Authenticate AstraBox API requests with a browser login cookie, a personal scoped API key, or an OAuth Access Token.

An AstraBox deployment accepts three types of credentials: a
<strong>browser login cookie</strong>, a <strong>personal scoped API key</strong>,
and (under OIDC) an <strong>OAuth Access Token</strong>. Protected API requests
must include one valid credential.

| Credential | Use case | How to obtain it |
|---|---|---|
| Browser login cookie | User identity; suited to browser applications and the AstraBox console | Sign in through the configured identity provider |
| Personal scoped API key (`astrabox_ak_...`) | Long-lived credential scoped to one user's identity and selected `astrabox:*` permissions; suited to scripts, CI, REST, WebSocket, and A2A 1.0 clients | Issue one from **Console → API keys**, `POST /api/v1/api-keys`, or `astrabox api-key create` while signed in interactively |
| OAuth Access Token | Machine identity; suited to server-side integrations and automation | Exchange a confidential OAuth client's credential for a short-lived token |

<Note>Use the long-lived OAuth client secret to obtain a short-lived Access
Token. Do not use the client secret directly to call AstraBox API routes.</Note>

## Set the service URL

API requests use the public origin of the self-hosted AstraBox deployment. Set
the service endpoint:

```bash
export SERVICE_URL="https://astrabox.example.com"
```

For a local installation, use `http://127.0.0.1:8088`.

## Option 1: Use a browser login cookie

### Sign in through the identity provider

1. Open the AstraBox console.
2. Select **Sign in**.
3. Complete authentication with the configured identity provider.
4. Use the API from the same browser origin; the browser sends the signed
   HTTP-only cookie automatically.

<Note>The browser cookie is not exposed to JavaScript. Browser applications use
same-origin requests instead of copying the cookie into an authorization
header.</Note>

## Option 2: Use an OAuth client and Access Token

### Obtain and configure the client credential

1. Create a confidential OAuth client in the identity provider.
2. Allow the `client_credentials` grant.
3. Grant the scopes required for the integration:
   - Read non-administration APIs: `astrabox:read`
   - Write non-administration APIs: `astrabox:write`
   - Administration APIs: `astrabox:admin`
4. Copy the client ID and secret and set them as environment variables:

```bash
export CLIENT_ID="astrabox-api"
export CLIENT_SECRET="client-secret"
```

<Note>The full client secret is a long-lived credential. Store it in a secrets
manager; never put it in source code or logs.</Note>

With the bundled Casdoor, use its API client, `astrabox-api`, whose secret is
generated into `oidc_api_client_secret` in the deployment's secrets directory.
AstraBox accepts client tokens from that client only
(`ASTRABOX_OIDC_API_CLIENT_ID`).

### Exchange the client credential for an Access Token

Call the identity provider's token endpoint to exchange the client credential
for an Access Token. With the bundled loopback identity provider:

```bash
ACCESS_TOKEN="$(
  curl --fail --silent --show-error \
    --user "$CLIENT_ID:$CLIENT_SECRET" \
    --data-urlencode grant_type=client_credentials \
    --data-urlencode 'scope=astrabox:read' \
    http://127.0.0.1:8087/api/login/oauth/access_token \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'
)"
export ACCESS_TOKEN
```

| Field | Description |
|---|---|
| `grant_type` | Must be `client_credentials` |
| `scope` | A space-separated subset of `astrabox:read`, `astrabox:write`, and `astrabox:admin`; it must not exceed the permissions granted to the OAuth client |

The `access_token` in the response is the Access Token. When it expires, use the
client credential to request another one.

### Use one Access Token for the required API scopes

If a server-side integration needs to read Sessions and manage instance
configuration with the same Access Token, request both `astrabox:read` and
`astrabox:admin`:

```bash
ACCESS_TOKEN="$(
  curl --fail --silent --show-error \
    --user "$CLIENT_ID:$CLIENT_SECRET" \
    --data-urlencode grant_type=client_credentials \
    --data-urlencode 'scope=astrabox:read astrabox:admin' \
    http://127.0.0.1:8087/api/login/oauth/access_token \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])'
)"
export ACCESS_TOKEN
```

<Warning>
  An Access Token containing `astrabox:admin` can manage instance-level
  configuration. Use it only in trusted server-side environments. Do not
  provide it to end users or untrusted clients. Use separate OAuth clients for
  each environment and grant only the scopes each integration needs.
</Warning>

The same token can call every route allowed by its scopes:

```bash
# Read API
curl --fail --silent --show-error \
  "$SERVICE_URL/api/v1/sessions" \
  -H "Authorization: Bearer $ACCESS_TOKEN"

# Administration API
curl --fail --silent --show-error \
  "$SERVICE_URL/api/v1/admin/runtime-profiles" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

### What a user's token can do {#user-tokens-and-machine-tokens}

AstraBox tells the two kinds of Access Token apart by the OAuth client the
identity provider issued them to, which its token introspection names:

| Issued to | Acts as | Role and permissions |
|---|---|---|
| The API client, `ASTRABOX_OIDC_API_CLIENT_ID` | A machine identity | Its `astrabox:*` scopes decide which routes it may call; `astrabox:admin` also makes it an administrator |
| The console client, `ASTRABOX_OIDC_CLIENT_ID` | The user who signed in | The user's own, from their groups, as when they sign in through the browser; the scopes it asked for grant nothing |
| Any other client | Refused, with `IDENTITY_ORGANIZATION_REJECTED` | None |

A user can ask the console client for any scope, and Casdoor grants what is
asked for, so scopes on a user's token cannot be what makes an administrator.
AstraBox ignores them and logs that it did. A user outside the
`astrabox-admin` group who calls an administration route is refused with
`ADMIN_ROLE_REQUIRED`, and the model gateway gives the same token the same role.

## Option 3: Use a personal scoped API key

Any signed-in user can issue personal API keys (`astrabox_ak_...`) scoped to their
own account and chosen permissions:

- `astrabox:read`: read non-administration REST and A2A routes
- `astrabox:write`: create, update, run, and delete non-administration routes and open WebSockets
- `astrabox:admin`: call administration routes (only users with the `admin` role may issue a key with this scope)

Keys are stored only as SHA-256 digests; the full secret is returned once on
issuance. To prevent privilege persistence or self-propagation, requests
authenticated with an API key (or any scoped machine token) cannot list, issue,
or revoke `/api/v1/api-keys` (`API_KEY_MANAGEMENT_FORBIDDEN`).

Issue and manage keys from **Console → API keys** (`/manage/api-keys`), the HTTP
API, or the CLI:

```bash
# CLI
astrabox api-key create --name "ci-runner" --scope astrabox:read --scope astrabox:write --expires-in-days 90
astrabox api-key list
astrabox api-key delete apk_<id> --yes

# HTTP API (signed in interactively)
curl --fail --silent --show-error -X POST \
  "$SERVICE_URL/api/v1/api-keys" \
  -H "Content-Type: application/json" \
  -d '{"name":"ci-runner","scopes":["astrabox:read","astrabox:write"],"expires_in_days":90}'
```

Pass the issued secret in the `Authorization` header just like any bearer token:

```bash
curl --fail --silent --show-error \
  "$SERVICE_URL/api/v1/sessions" \
  -H "Authorization: Bearer $ASTRABOX_API_KEY"
```

### Compatibility with other authentication profiles

- The JWT profile accepts a bearer JWT verified with the configured issuer,
  audience, algorithms, and signing keys.
- The trusted-header profile receives identity from an authentication gateway;
  API clients authenticate with that gateway.
- The local profile requires no credential and is intended for a one-person,
  loopback-only installation.

See [Authentication](team-login.md) for deployment-side configuration.

## Bearer header format

Pass an OAuth Access Token or verified JWT to the AstraBox API as a bearer token:

```text
Authorization: Bearer <access-token>
```

Set the selected token as a common environment variable:

```bash
export ACCESS_TOKEN="access-token"
```

Full request example:

```bash
curl --fail --silent --show-error \
  "$SERVICE_URL/api/v1/agents" \
  -H "Authorization: Bearer $ACCESS_TOKEN"
```

## Security recommendations

- Use separate OAuth clients or JWT issuers for development, staging, and production.
- Store client secrets and signing keys in a secrets manager instead of hard-coding them.
- Grant each client only the scopes required by the integration.
- Obtain a replacement Access Token before the current one expires, then rotate it safely in the running service.
- Revoke or rotate any leaked client secret, token, or signing key immediately in the identity provider.
