# Plan: deploy agentic-forges/forgejo-mcp behind the MCP gateway (OIDC)

**Status:** Option C chosen (per-user via Forgejo OAuth2, Kanidm sign-in); preferred grant
scopes documented below. Option B implemented locally (uncommitted fallback). Per-user via
Kanidm claims (Option A) tracked in **pando85/kubidm#651**. See Execution log at the bottom.
**Scope:** new backend MCP server `forgejo-mcp` on the public MCP plane
(`mcp.grigri.cloud/forgejo/mcp`), talking to `git.grigri.cloud`, with Kanidm OIDC as the
identity layer end to end.

**References:** architecture `docs/design/mcp-gateway-architecture.md`; backend recipe
`apps/firecrawl-mcp/` (credential-less) and `apps/grafana-mcp/` (caller-token passthrough);
gap-closure acceptance pattern `planning/mcp-gateway-gap-closure-implementation.md` (G2);
Kanidm conventions `docs/user-guide/kanidm.md`.

## 1. Upstream facts (verified 2026-12-17)

Canonical repo: `https://git.b4mad.industries/agentic-forges/forgejo-mcp` (migrated from
`codeberg.org/goern/forgejo-mcp` 2026-07-29; Codeberg is a read-only mirror, its registry no
longer publishes). Go, GPL-3.0-or-later (compatible with this repo), very active — latest
release **v3.7.1** (2026-12-07), 51 releases. The site is behind Anubis; plain curl/fetch is
blocked, Firecrawl rendering works.

- **Image (owner-confirmed ref):** `git.b4mad.industries/agentic-forges/forgejo-mcp:latest`.
  Signed (cosign), CycloneDX SBOM attached, **single-arch linux/amd64**. Verified
  2026-12-17 via the registry API: `latest` == `v3.7.1`, digest
  `sha256:a994aa5100a5dba31b90840c963e67f7c6896d1349a077ddbbeb0e515588bba4`
  (base: `quay.io/hummingbird/core-runtime`, revision `dd556490aa65`).
  **Anonymous pulls work** — `/v2/` is exempt from Anubis and uses the standard Docker
  token flow (`/v2/token?service=container_registry&scope=repository:…:pull`), so cluster
  pulls and Renovate's docker datasource need no credentials or mirror.
  Repo convention: pin the immutable tag **`v3.7.1` + digest** in values.yaml (Renovate
  bumps both); `latest` is a moving tag — use it only as the discovery reference, not in
  the deployment. (Docker Hub `lmendelowski/forgejo-mcp` is a third-party mirror of the
  same digest — do not use.)
- **Transports:** `stdio`, `sse` (legacy), `http` (streamable HTTP at **`/mcp`**). For
  network binding, `--host 0.0.0.0` **and** `--allowed-hosts` are both mandatory (refuses to
  start otherwise); `Host`/`Origin` checked per request.
- **Auth modes** (`--auth-mode` / `FORGEJO_MCP_AUTH_MODE`):
  - `passthrough` (default): every HTTP request must carry `Authorization: token|Bearer
    <Forgejo PAT>`; the server forwards it to Forgejo. No OIDC. A global operator token is
    only a stdio fallback; `--allow-operator-token-fallback` re-enables it on HTTP —
    **never use** (any caller acts as the operator).
  - **`resource-server`**: the server is an MCP-spec OAuth 2.0 resource server. Clients send
    the **IdP's JWT access token**; the server validates signature/issuer/aud/exp (rejects
    ID tokens), reads the user's Forgejo audience from a claim (default `forgejo_aud`),
    signs a **5-minute JWT per call** (`iss` = its issuer URL, `sub` = IdP subject, `aud` =
    the user's integration audience) and presents it to Forgejo via a **Forgejo 16
    Authorized Integration**. No Forgejo token configured anywhere; its only secret is one
    signing key.
- **resource-server requirements** (operator guide
  `docs/oauth-resource-server/operator.md` in the upstream repo):
  - Forgejo **≥ 16.0** — we run **16.0.7** ✓ (`platform/git/values.yaml:4-5`). Version read
    anonymously at startup; swagger fallback exists; `--forgejo-version 16.0.7` can pin it.
  - IdP issues **JWT access tokens**, `aud` identifies the MCP client
    (`--resource-audience`), and a **per-user custom claim** carries the user's integration
    audience (admin-writable only).
  - **`--resource` path must be exactly `/mcp`** — serving under another path behind a
    proxy is explicitly unsupported (see §4.1, the one real integration conflict).
  - Public HTTPS origin; **Forgejo fetches the server's issuer discovery + JWKS** from
    `<issuer>/.well-known/openid-configuration` and `<issuer>/jwks.json`, over HTTPS,
    **no redirects allowed**, Host header preserved.
  - Signing key PEM file: EC P-256/P-384, Ed25519, or RSA ≥ 2048. Guard like an admin
    token: whoever holds it can act as every user whose integration trusts the issuer.
  - Refuses to start if an operator token is set, URLs aren't HTTPS, issuer/resource hosts
    aren't in `--allowed-hosts`, or Forgejo/IdP metadata is unreachable. Fail-loud startup
    suits our init-container/version-drift conventions.
- **Forgejo side** (user guide `docs/oauth-resource-server/user.md`): each user creates an
  Authorized Integration (user settings → `/user/settings/authorized-integrations`, type
  *Generic JWT*) with the operator's issuer URL, a **mandatory `sub eq <subject>` claim
  rule**, and narrow capabilities (e.g. `read:repository`, `read:issue`, `read:user`;
  repo-restrictable). Forgejo generates the audience `u:<number>:<uuid>`; that value goes
  into the user's IdP account. Forgejo validates the issuer **at save time** — deployment
  order matters (§6).
- **Forgejo network restriction:** `[authorized_integration]` in `app.ini` defaults to
  public-address-only fetches (RFC 1918 refused). `mcp.grigri.cloud` resolves to a private
  VIP → we must set `ALLOWED_DOMAINS = mcp.grigri.cloud` (preferred over
  `ALLOW_LOCALNETWORKS = true`, which opens internal fetches for *every* integration).
- Tool surface is large and includes destructive writes (`delete_file`, `delete_branch`,
  `merge_pull_request`, webhook management…). In resource-server mode the server enforces
  no scopes — **the per-user Authorized Integration capabilities are the only permission
  boundary**. That is the security model to lean on.

## 2. Architecture decision

Two viable shapes; both terminate Kanidm OIDC at the gateway exactly like existing routes.

### Option A — resource-server mode (recommended target)

```
MCP client ──Kanidm JWT──▶ agentgateway /forgejo/mcp
                            (strict mcpAuthentication, CEL mcp_forgejo,
                             strip Authorization/Cookie, backendAuth passthrough)
           ──same JWT──▶ forgejo-mcp (validates again, reads forgejo_aud,
                            signs 5-min JWT)
           ──signed JWT──▶ git.grigri.cloud API (per-user Authorized Integration)
Forgejo ──fetches──▶ mcp.grigri.cloud/forgejo/issuer/{.well-known/openid-configuration,jwks.json}
```

- True per-user identity in Forgejo; per-user, per-repo permission boundary; no static
  Forgejo token anywhere; only secret is the signing key (Vault).
- Same caller-preserving delegation pattern as grafana-mcp (`backendAuth: passthrough`
  after header stripping), plus a second validation hop — defense in depth.
- Costs: Kanidm claim-map wiring per user, one Forgejo `app.ini` change, gateway path
  rewrite, extra unauthenticated issuer-doc routes.

### Option B — gateway OIDC + static scoped PAT (fallback / interim)

Context7 pattern: Forgejo **bot account** with a narrowly scoped PAT (read-only to start)
in Vault → ExternalSecret → file → gateway `backendAuth.key` injection
(`Authorization: token …`). forgejo-mcp runs in default mode with the operator token —
note: on HTTP the server requires per-request Authorization, so the gateway must inject it
on every request (it does, via backendAuth).

- Works today with zero upstream/IdP unknowns; simplest rollout.
- Loses per-user identity: every caller acts as the bot in Forgejo; audit trail is the
  bot's. Acceptable only as an interim or if Option A's gates fail.

### Option C — Forgejo as the OAuth2 authorization server (CHOSEN, per-user)

Owner decision 2026-12-17: per-user identity now, via Forgejo's built-in OAuth2 provider.
Kanidm remains the identity provider — Forgejo's sign-in page already federates to Kanidm
OIDC, so users still authenticate with Kanidm; Forgejo issues the per-user API credential.

```
MCP client ──▶ git.grigri.cloud/login/oauth/authorize?scope=<preferred scopes>
                  └─ sign-in via Kanidm OIDC (unchanged) ─ user consents once
MCP client ◀── Forgejo-issued JWT access token bound to that user's grant
MCP client ──Bearer──▶ mcp.grigri.cloud/forgejo/mcp ──▶ forgejo-mcp (passthrough)
                                                        └──▶ Forgejo API as the user
```

Verified against Forgejo v16.0.7 source and the live `git.grigri.cloud/swagger.v1.json`:

- OAuth2 access tokens are **JWTs** (`services/auth/source/oauth2/token.go`, claims
  `gnt`/`tt` + registered claims; no scope claim) — the gateway can validate
  signature/issuer/expiry; scope enforcement happens at Forgejo per API call.
- API accepts them via `Authorization: Bearer` (`services/auth/method/oauth2.go`,
  `tokenFromAuthorizationBearer`); grant scopes are enforced (`grantAdditionalScopes`,
  validated against the PAT-scope catalog). **No API scopes in the grant → full access**
  (`AccessTokenScopeAll` fallback) — clients MUST request the preferred scopes below.
- Grant = (user, app, scopes), created at consent (`app.CreateGrant`), one scope set per
  grant, revocable per user (settings → applications). App registration itself carries no
  permission settings.
- Provider enabled by default (`modules/setting/oauth2.go`: `Enabled: true`, access token
  3600 s, refresh 730 h); `platform/git/values.yaml` does not touch the provider section →
  **no app.ini change, no Forgejo restart**. Only a new OAuth2 application registration.
- forgejo-mcp default (passthrough) mode forwards the caller's Bearer per request; the
  backend pod holds no credential.

#### Preferred OAuth2 grant scopes (owner decision — use these)

```
read:repository write:repository read:issue write:issue read:user
```

Optional additions only when needed: `read:organization` (org labels/membership context),
`read:notification`. These scopes are requested by MCP clients in the authorize request,
advertised in the gateway's RFC 9728 `scopes_supported`, and consented per user.

| Capability | Scope | Notes |
|---|---|---|
| Create branches, modify/delete files, push commits | `write:repository` | contents/branches API + git-over-HTTPS |
| Create, update, close issues | `write:issue` | issues are their own scope category |
| Create, review, approve, merge PRs | `write:repository` | pulls/reviews are in the repository category |
| Enable automatic merging | `write:repository` | `POST /pulls/{index}/merge` `merge_when_checks_succeed`; `DELETE` cancels |
| Investigate CI (runs/jobs/logs), download artifacts | `read:repository` | artifacts `zip` endpoint |
| Cancel runs, dispatch workflows, delete artifacts | `write:repository` | |
| Rerun failed jobs | — | **no API in Forgejo 16.0.7** (UI-only; verified live swagger) |
| Resolve/reopen review threads | — | **no API in Forgejo 16.0.7** (UI-only; verified live swagger) |

For the two UI-only gaps: leave to humans, use `playwright-mcp` as the logged-in user, or
revisit when Forgejo ships the APIs (Gitea added rerun in 1.24; Forgejo 17/18 unverified).

Deliberately NOT granted: `write:user` (SSH keys, OAuth apps, **repo deletion** — source
protects deletion with User/Organization scope), `write:admin`, `write:organization`.
Branch-protection edits require repo-admin (`reqAdmin`) and stay out of reach. Everything
is bounded by the consenting user's own Forgejo permissions.

**Recommendation (updated):** ship Option C with the preferred scopes above. Option B
(read-only bot) remains implemented in the working tree as a fallback. Option A
(resource-server, per-user via Kanidm claim) becomes viable if kubidm#651 lands; the
backend chart carries over.

## 3. Feasibility gates (spike before writing any chart)

| # | Gate | How to verify (read-only / owner-run) | Risk if it fails |
|---|------|----------------------------------------|------------------|
| G-A | **Kanidm puts claim-map values in the JWT access token**, not only the ID token. Repo docs only evidenced ID-token emission (`docs/troubleshooting/envoy-oidc-id-token-cookie-size.md:60`). Kanidm claim maps support arbitrary values (`kanidm system oauth2 update-claim-map <client> <claim> <group> [values…]`, join strategy `csv`/`ssv`/`array`). | Owner: create a test claim map on `mcp-gateway` (e.g. claim `forgejo_aud`, group = an existing test group, value `test`), fetch an access token via the existing Hermes/agent flow, decode the JWT (no secret printing — claims only). | **Hard blocker for A** → Option B. |
| G-B | **Kaniop CRD can declare claim maps** (so the wiring stays GitOps). `KanidmOAuth2Client` already renders scopeMap/humanScopeMap (`apps/mcp-gateway/templates/kanidm-oauth2-client.yaml`); check kaniop CRD spec for a claim-map field. | Read kaniop CRD schema (`kubectl --context grigri get crd kanidmoauth2clients.kaniop.rs` — read-only) or kaniop docs. | Soft: manual CLI claim-map management (documented runbook), like person membership. |
| G-C | **agentgateway can rewrite `/forgejo/mcp` → `/mcp`** on the backend hop (resource path must be `/mcp`, §4.1). | Check agentgateway v1.7 config schema for URL rewrite on routes/backends; render locally with `helm template` and probe in a scratch namespace if needed. | Soft: dedicated hostname variant (§4.1 option 2). |
| G-D | **Session mode**: forgejo-mcp holds notification streams + 30 s heartbeats; determine whether gateway `statefulMode: stateless` suffices (firecrawl precedent) or `stateful` is required (playwright precedent). | Local run against a scratch Forgejo or read upstream session handling; then live probe. | Soft: use `stateful` like playwright. |
| G-E | **Forgejo 16.0.7 Authorized Integrations UI/API present** (feature exists in 16.0; confirm it's enabled on our instance and not disabled by config). | Owner browses `/user/settings/authorized-integrations` on git.grigri.cloud. | Hard for A → Option B. |

## 4. Design details (Option A)

### 4.1 Path scheme — the one upstream conflict

Upstream refuses `--resource` with a path other than `/mcp`; our gateway convention is
`/forgejo/mcp`. Resolution options, in preference order:

1. **Gateway rewrite:** route stays `/forgejo/mcp`; backend request path rewritten to
   `/mcp`; `--resource https://mcp.grigri.cloud/mcp` (canonical metadata URL — the gateway
   serves its own RFC 9728 doc at `/.well-known/oauth-protected-resource/forgejo/mcp`
   anyway, advertising the real client-facing resource). Requires G-C; also verify
   forgejo-mcp doesn't cross-check the incoming request URL against `--resource`.
2. **Dedicated hostname:** `forgejo-mcp.grigri.cloud/mcp` on the external Envoy Gateway,
   still fronted by the same agentgateway public plane (host-based route), no rewrite
   needed. Costs a DNS name + cert SAN; deviates from the single-host convention.

`--forgejo-jwt-issuer https://mcp.grigri.cloud/forgejo/issuer` — the issuer **path prefix
is free**, so it fits the gateway path convention without any rewrite. Two extra
**unauthenticated proxy routes** (no `mcpAuthentication`, Forgejo fetches them
anonymously): `/forgejo/issuer/.well-known/openid-configuration` and
`/forgejo/issuer/jwks.json` → backend. No redirects on any of these paths (Envoy: no
trailing-slash normalization); pass `Host` unchanged; `--allowed-hosts mcp.grigri.cloud`.

### 4.2 New app `apps/forgejo-mcp/` (firecrawl-mcp recipe)

- `Chart.yaml`: app-template 5.4.0 dependency; auto-discovered by the bootstrap
  ApplicationSet (`apps/*`), namespace `forgejo-mcp`. No manual ArgoCD registration.
- `values.yaml`: single deployment, 1 replica, pinned `prusik` + `kubernetes.io/arch:
  amd64` (single-arch image), runAsNonRoot, image `v3.7.1` pinned by tag **and** digest
  (`sha256:a994aa51…`, verified pullable anonymously) with Renovate hint
  (`datasource=docker`, custom registry `git.b4mad.industries`).
- Args/env: `--transport http --host 0.0.0.0 --http-port 3000 --allowed-hosts
  mcp.grigri.cloud --url https://git.grigri.cloud --auth-mode resource-server
  --authorization-server https://idm.grigri.cloud/oauth2/openid/mcp-gateway
  --resource-audience mcp-gateway --forgejo-version 16.0.7 --forgejo-jwt-issuer
  https://mcp.grigri.cloud/forgejo/issuer --forgejo-jwt-signing-key-file
  /secrets/signing-key.pem` (+ `--resource` per §4.1). **No operator token anywhere.**
- Signing key: generate EC P-256 offline, `vault kv put secret/forgejo-mcp/signing-key`
  (0600 temp file, shred after — never in git/logs), ExternalSecret → mounted file 0400.
  Rotation per upstream operator guide (publish-new → wait `CACHE_TTL`+margin → swap →
  drop old); document in the runbook.
- Probes: exec preferred (firecrawl precedent). If httpGet is needed, use the
  CiliumNetworkPolicy split-port `world`-on-health-port shape
  (`apps/grafana-mcp/templates/ciliumnetworkpolicy.yaml`, `docs/conventions/cilium.md`).
- NetworkPolicy: ingress only from gateway pods (ns `mcp-gateway`, gateway labels) on
  3000; egress DNS + Envoy external VIP only (Kanidm `idm.grigri.cloud` and Forgejo
  `git.grigri.cloud` are both reached via it; Forgejo's issuer-doc fetch arrives
  *through* the gateway, so no extra ingress rule).
- No ingress of its own; no ServiceMonitor until metrics are verified.

### 4.3 Gateway route (`apps/mcp-gateway/values.yaml`)

Follow the firecrawl/G2 recipe exactly:

- `backends.forgejo`: `enabled: true`, `path: /forgejo/mcp`, `scope: mcp_forgejo`,
  `resource: https://mcp.grigri.cloud/forgejo/mcp`, credential: passthrough.
- MCP route `forgejo`: `mcpAuthentication` strict (issuer
  `https://idm.grigri.cloud/oauth2/openid/mcp-gateway`, audience `mcp-gateway`, JWKS URL),
  CEL: refuse `jwt.email` / `jwt.preferred_username`, require exact `mcp_forgejo` in
  space-split `jwt.scope`; `requestHeaderModifier.remove: [Authorization, Cookie]`;
  **`backendAuth: passthrough`** (grafana-mcp pattern — re-injects the validated bearer);
  `statefulMode` per G-D; backend target
  `forgejo-mcp.forgejo-mcp.svc.cluster.local:3000` path `/mcp` (rewrite per §4.1).
- RFC 9728 `directResponse` metadata route
  `/.well-known/oauth-protected-resource/forgejo/mcp` advertising `mcp_forgejo` and the
  Kanidm authorization server (same shape as firecrawl's).
- Two unauthenticated issuer-doc proxy routes (§4.1).
- `route-checks.py` contract: enabled flag ↔ rendered route must match exactly.

### 4.4 Kanidm (all in `apps/mcp-gateway/values.yaml` `kanidm:` section)

- Add scope `mcp_forgejo` to the `mcp-gateway-agents` workload scopeMap **only when an
  agent actually gets access** (agents need their own Forgejo bot account + Authorized
  Integration + audience claim; defer — start humans-only).
- `humanScopeMap`: group `mcp-forgejo-users` → `[mcp_forgejo]`; new `KanidmGroup`
  `mcp-forgejo-users` **without `members`** (person membership manual, per
  `docs/user-guide/kanidm.md`).
- **Per-user audience claim:** for each user, a Kanidm group (e.g.
  `forgejo-mcp-aud-<account>`, no CRD members) whose claim map on client `mcp-gateway`
  emits `forgejo_aud = u:<number>:<uuid>` (the user's integration audience). Join strategy
  `csv`/`ssv` so a single value renders as a plain string, not a JSON array (verify what
  forgejo-mcp accepts). Admin-only writable ✓ (claim maps are admin-managed). Via Kaniop
  CRD if G-B passes, else documented manual CLI steps.
- Note: the `sub` Kanidm emits must equal the `sub` rule users put in their integrations;
  the user guide's "operator tells you your subject" step applies.

### 4.5 Forgejo (`platform/git`)

- One committed config change: `app.ini` `[authorized_integration] ALLOWED_DOMAINS =
  mcp.grigri.cloud` via the chart's config values. Rollout restarts Forgejo — schedule it;
  this is the only change to the git platform itself.
- No registration/auth changes; users already exist via Kanidm auto-registration.
- Optionally set `REQUEST_TIMEOUT`/`CACHE_TTL` explicitly (defaults 10 s / 10 m are fine).

## 5. Option B deltas (fallback)

Same app chart minus resource-server flags; Forgejo **bot account** (member of nothing
privileged) + PAT scoped `read:repository,read:issue,read:user` (repo-restricted if
possible) in Vault `secret/forgejo-mcp/token`; gateway `backendAuth.key` file injection
(context7 pattern, `apps/mcp-gateway/values.yaml:115-142` volume wiring); no Kanidm claim
maps, no Forgejo config change, no issuer routes. Everything else identical.

## 6. Rollout order (commit-first, ArgoCD-synced, owner-approved pushes)

1. **Gates §3** (read-only + owner-run probes). Record results in this file.
2. **PR 1 — backend app:** `apps/forgejo-mcp/` (chart, values, NetworkPolicy,
   ExternalSecret) + Vault signing key pre-staged by owner. ArgoCD syncs the app; pod must
   start *before* any integration exists (startup only needs Forgejo + Kanidm metadata).
   Note: it will refuse startup until the issuer-host/allowed-hosts config is coherent —
   that's fine, fail-loud is intended.
3. **PR 2 — gateway + Kanidm:** routes, metadata, scope, groups, claim maps. Verify from
   outside: metadata doc, issuer discovery + JWKS (no redirects, correct Host), `POST
   /forgejo/mcp` → 401 challenge.
4. **PR 3 — Forgejo config:** `[authorized_integration] ALLOWED_DOMAINS`. Owner-approved,
   scheduled (Forgejo restart).
5. **Owner + first user:** create the Authorized Integration (issuer URL character-exact,
   mandatory `sub eq` rule, read-only capabilities), store the audience in Kanidm (claim
   map), re-login, connect an MCP client via the existing `mcp-gateway` public client
   (RFC 9728 discovery already points clients at Kanidm).
6. **Acceptance:** extend `test/mcp-gateway/` suites — `route-checks.py`,
   `discovery-checks.py`, `access-gate-checks.py` pass; live acceptance prints
   `ACCEPTANCE_PASS` with `servers: N+1`; positive: `get_my_user_info` returns the *human's*
   Forgejo identity (proves per-user delegation); negative: wrong-scope → 403, no token →
   401, ID token → 401, user without integration → upstream `-32603`, wrong-`sub` rule →
   Forgejo refusal. CNP `Valid=True`, ArgoCD Synced/Healthy.
7. **Docs:** runbook under `docs/` (user onboarding steps from upstream user guide, key
   rotation, audience claim management); troubleshooting entries per
   `docs/conventions/documenting-learnings.md`; update architecture doc's backend table.

## 7. Risks & open questions

- **G-A is the crux** (claim-map values in Kanidm *access* tokens). Everything else has a
  known workaround. Verify first.
- Signing key = single high-value secret: Vault + 0400 mount + rotation runbook; leak
  procedure is upstream's (rotate in one restart, accept ≤ `CACHE_TTL` outage).
- Upstream is a fast-moving single-maintainer project (82 tags); digest-pin, Renovate
  hints, and the fail-loud startup give us drift detection. Verify cosign signature at
  first pull (owner one-off).
- ~~Anubis on the upstream registry may block Renovate and image pulls~~ **Resolved
  2026-12-17:** the `/v2/` registry API is exempt from Anubis; anonymous token-flow pulls
  verified (`latest` → `v3.7.1`, digest `sha256:a994aa51…`). Renovate docker datasource
  with a custom-registry hint should work; confirm on its first run.
- Destructive tools are always exposed; the integration capabilities are the boundary.
  Start every user read-only; widening is a deliberate per-user act in Forgejo UI.
- Agents (Hermes) access deferred: needs bot-account integrations + audience claims per
  service account; revisit after humans work.
- `--resource` canonical-URL fudge under §4.1 option 1 must be validated against upstream
  behavior (it may cross-check request URLs); option 2 is the safe escape hatch.

## Execution log (2026-12-17)

**Gates (all resolved):**

- **G-A FAIL — definitive, source-level.** Kanidm v1.11.2 (deployed, `kanidm/server:1.11.2`)
  and upstream master: the JWT access token is `OAuth2RFC9068Token<OAuth2RFC9068TokenExtensions>`
  (`proto/src/oauth2.rs:245`), a closed struct; `extra_claims_for_account` (claim maps) feeds
  only `OidcToken` (ID token / userinfo). Live baseline exchange confirmed claim set:
  `aud, client_id, exp, iat, iss, jti, nbf, scope, session_id, sub`. The `sub`-as-audience
  escape hatch is closed from the other side: Forgejo v16.0.7 forbids custom integration
  audiences (`models/auth/authorized_integration.go:178` — "audience cannot be provided",
  always generated `u:<userID>:<uuid>`). **Both ends locked → per-user impossible today.**
  Fix tracked: **pando85/kubidm#651** (claim-map claims in RFC 9068 access tokens,
  per-client opt-in; the fork already has the `rfc9068_access_tokens` toggle and centralized
  issuance at `server/lib/src/idm/oauth2.rs:~2162`, so the change is localized).
- **G-B PASS:** kaniop `KanidmOAuth2Client` CRD has `claimMap` (joinStrategy csv/ssv/array,
  group→values) — ready for Option A once kubidm#651 lands.
- **G-C PASS (moot for B):** agentgateway supports `routes[].policies.urlRewrite.path.full/prefix`;
  the MCP hop re-originates to the target `path: /mcp` anyway.
- **G-D resolved by measurement:** forgejo-mcp v3.7.1 issues `Mcp-Session-Id` on initialize
  and returns `400 Missing session ID` without it → **`statefulMode: stateful`** (playwright
  precedent). Also measured: no Authorization → 401; wrong Host → 403; invalid token on a
  Forgejo-bound call → 401 + `-32004`, token never echoed; startup version check against
  git.grigri.cloud works anonymously; image has bash (exec probes via /dev/tcp), USER 65532.
- **G-E PASS:** Forgejo 16.0.7, `/user/settings/authorized-integrations` route exists.
- Registry: `/v2/` exempt from Anubis, anonymous pull verified; `latest` == `v3.7.1`
  digest `sha256:a994aa51…`.

**Option B implemented (uncommitted, validated):** `apps/forgejo-mcp/` (Chart, values,
NetworkPolicy), `apps/mcp-gateway/templates/upstream-forgejo-key-externalsecret.yaml`,
gateway values (route stateful + backendAuth key file + Host rewrite to mcp.grigri.cloud,
metadata route, backends.forgejo, kanidm scope/groups), test suites extended
(route-checks 171 pass, chart-checks 206 pass, helm lint/template, pre-commit green).
Deviations: Host header rewrite at the target (grafana precedent, required by
`--allowed-hosts`); egress ipBlock single VIP 192.168.193.14/32.

**Owner decisions so far:** Vault OIDC login done (admin token cached); human Kanidm
membership deferred (agents-only first); bot-account creation method and the
B-now-vs-wait-for-kubidm choice still open. Nothing committed, nothing pushed, nothing
deployed. Local probe container removed.

**Path to per-user (Option A) once kubidm#651 ships:** deploy kubidm image with the
feature → enable the toggle on `mcp-gateway` → flip forgejo-mcp to resource-server mode
(signing key in Vault, issuer-doc routes with urlRewrite, Forgejo
`[authorized_integration] ALLOWED_DOMAINS`) → per-user Authorized Integrations +
claimMap audiences via kaniop. The Option-B chart/route skeleton carries over.

**2026-12-17 (later) — pivot to Option C.** Owner chose per-user OIDC now, accepting
Forgejo-issued tokens; scope concerns resolved by the preferred grant scopes (Option C
section). Verified: Bearer acceptance, JWT token format, grant-scope enforcement,
no-scope→full-access fallback, provider defaults, no rerun/resolve-thread API on 16.0.7.

**Option C implementation facts (2026-12-17):**

- Forgejo access-token JWTs carry only `gnt`/`tt`/`exp` (no `iss`/`aud`/`sub` —
  `newAccessTokenResponse`, routers/web/auth/oauth.go) → **no edge JWT validation
  possible** (agentgateway always requires `iss`). The route passes `Authorization`
  through untouched; Forgejo validates every call; backend 401s without a token.
- PKCE S256 + public clients supported (`ConfidentialClient: false`); grants:
  authorization_code + refresh_token only (no password/client_credentials).
- RFC 8414 metadata 404; OIDC discovery 200 with all endpoints + S256 — MCP clients
  must use the OIDC-discovery fallback.
- **OAuth2 app registered** (live, via API): name `forgejo-mcp`, public client,
  client_id `ab4f6f5d-2194-4916-8b9b-3e011b8ece31`, redirect URIs
  `http://localhost:41998/callback`, `http://127.0.0.1:41998/callback`
  (Claude Code callback port from the upstream user guide) and
  `https://chatgpt.com/connector/oauth/z_bkM_wpXXJl` (owner's ChatGPT connector,
  added 2026-12-17). One grant per user+app: all clients should request the SAME
  scope string, else re-consent is required; an OIDC-only grant falls back to full
  access.
- Canonical scope string for clients/metadata:
  `openid read:repository write:repository read:issue write:issue read:user`.
- Kanidm `mcp_forgejo` scope/group from the B draft reverted — this route does not use
  Kanidm scopes. Hermes live acceptance stays at 3 servers; forgejo gets its own
  unauthenticated route checks (`test/mcp-gateway/forgejo-route-checks.py`) plus a
  manual owner-client test.

**Rollout complete (2026-12-17, commits 8bd75056f → eff04a7de + test fix):**
`forgejo-route-checks.py` **11/11 PASS** live — no-auth 401, metadata (Forgejo AS + six
scopes), OIDC discovery + S256, stateful session through the gateway, garbage bearer
rejected by Forgejo (`-32004`) on the first Forgejo-bound call. Pitfalls measured and
fixed along the way (all commented in the charts):

1. **Egress ipBlock on a service VIP fails** — Cilium DNATs to the Envoy pod
   (svc 443 → pod 10443) before policy evaluation; select the Envoy pods + pod port.
2. **The image resolves no external binaries as uid 65532** (grep/head: command not
   found) — exec probes must use bash builtins only (`printf`/`read`/`[[ ]]`).
3. **The gateway MCP hop sends Host as the BARE service DNS name** (no port; measured
   in the backend refusal log) — allowlist exactly that; target-level Host set must
   match it.
4. **Lazy token validation**: initialize/tools/list answer 200 with any bearer shape;
   only Forgejo-bound calls validate the token (401/-32004). Acceptance tests must
   probe with `tools/call`, not `initialize`.

**Owner test setup:** Claude Code `.mcp.json` (upstream user-guide shape):
server `forgejo`, type `http`, url `https://mcp.grigri.cloud/forgejo/mcp`, oauth
clientId `ab4f6f5d-2194-4916-8b9b-3e011b8ece31`, callbackPort 41998, scopes
`openid read:repository write:repository read:issue write:issue read:user`.
First connect → browser → Kanidm login → Forgejo consent (app `forgejo-mcp`) →
`get_my_user_info` must return the owner's own Forgejo login. A grant is bound to one
scope set: changing client scopes later requires revoking the grant (user settings →
applications) and re-consenting.
