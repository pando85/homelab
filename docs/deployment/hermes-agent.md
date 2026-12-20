# Deploy a New Hermes Agent Instance

## When to Create a New Instance

Each Hermes agent runs in its own namespace with isolated storage, auth, and lifecycle. Create a
new instance when you need:

- A separate agent for a different purpose (e.g., different messaging channels, different skills)
- Isolated data and configuration (each instance has its own `/opt/data` PVC)
- Independent scaling and resource allocation

## Naming Convention

Parameterize by instance name `N` (e.g., `hermes`, `hermes-2`, `hermes-3`):

| Resource | Pattern |
|---|---|
| Directory | `apps/hermes-N/` |
| Namespace | `hermes-N` |
| Controller/Pod | `hermes-N` / `hermes-N-0` |
| PVC | `hermes-N-data` |
| Route | `hermes-N.internal.grigri.cloud` (`HTTPRoute` `hermes-N-internal`) |
| Kanidm OAuth2 Client | `hermes-N` (dashboard login, the only login on the route) |
| Kanidm Group | `hermes-users` (shared across `hermes` to `hermes-4`; `hermes-5` has its own owner-only `hermes-5-users`) |
| ServiceAccount | `hermes-agent` (in namespace `hermes-N`) |
| Snapshot Schedule | `hermes-N-zfs-backups` |
| Backup label | `backup: hermes-N-zfs` |

`hermes-5` is the exception to "copy from an existing instance": see
[Forkline external Foreman](#forkline-external-foreman-hermes-5).

## Step-by-Step Deployment

### 1. Create the Chart Directory

```bash
mkdir -p apps/hermes-N/templates
```

### 2. Create `Chart.yaml`

```yaml
apiVersion: v2
name: hermes-N
version: 0.0.0
dependencies:
  - name: app-template
    version: 5.0.1
    repository: https://bjw-s-labs.github.io/helm-charts/
```

### 3. Create `values.yaml`

Copy from an existing instance and replace:

- Controller name: `hermes` → `hermes-N`
- Container name: `hermes` → `hermes-N`
- `HERMES_DASHBOARD_PUBLIC_URL`: `https://hermes-N.internal.grigri.cloud`
- `HERMES_DASHBOARD_OIDC_ISSUER`: `https://idm.grigri.cloud/oauth2/openid/hermes-N`
- Secret name: `hermes-kanidm-oauth2-credentials` → `hermes-N-kanidm-oauth2-credentials`
- Route host and `forceRename`: `hermes.internal.grigri.cloud` → `hermes-N.internal.grigri.cloud`, `hermes-internal` → `hermes-N-internal`
- PVC claim: `hermes-data` → `hermes-N-data`
- `advancedMounts` keys: `hermes` → `hermes-N`

**Important**: the dashboard's own OIDC login is the only one. Do not add an Envoy Gateway OIDC
`SecurityPolicy` to the route: Envoy rewrites the `Cookie` header and the dashboard login then fails
with `Unknown provider in cookie`
([details](../troubleshooting/envoy-oidc-breaks-quoted-app-cookies.md)). Access is limited by the
scope map group of the `hermes-N` client (step 6): Kanidm issues no token to anyone else.

The dashboard serves a few paths without a login, to anyone who can reach the internal gateway: the
login page and static assets, `/api/health`, `/api/status` (version, gateway and messaging platform
state, session count), `/api/model/info`, `/api/config/defaults`, `/api/config/schema` and the theme
and plugin lists. `/api/cron/fire` checks its own JWT. The list is in the image,
`hermes_cli/dashboard_auth/public_paths.py` and `middleware.py`: look at it again on version bumps.

### 4. Create `templates/pvc.yaml`

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  labels:
    app.kubernetes.io/instance: hermes-N
    app.kubernetes.io/name: hermes-N
    backup: hermes-N-zfs
    backup/retain: quaterly
  annotations:
    argocd.argoproj.io/sync-options: Prune=false
  name: hermes-N-data
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 100Gi
```

### 5. Create `templates/snapshots.yaml`

```yaml
apiVersion: snapscheduler.backube/v1
kind: SnapshotSchedule
metadata:
  name: hermes-N-zfs-backups
spec:
  retention:
    maxCount: 5
  schedule: "0 1 * * *" # UTC
  claimSelector:
    matchLabels:
      backup: hermes-N-zfs
```

### 6. Create `templates/kanidm-oauth2-client.yaml`

```yaml
---
apiVersion: kaniop.rs/v1beta1
kind: KanidmOAuth2Client
metadata:
  name: hermes-N
spec:
  kanidmRef:
    name: kanidm
    namespace: kanidm

  displayname: hermes-N

  origin: https://hermes-N.internal.grigri.cloud/

  redirectUrl:
    - https://hermes-N.internal.grigri.cloud/auth/callback

  scopeMap:
    - group: hermes-users
      scopes:
        - openid
        - profile
        - email

  preferShortUsername: true
  strictRedirectUrl: true
```

**Note**: No `kanidm-group.yaml` — instances `hermes` to `hermes-4` share the existing `hermes-users` group. Its members are managed by hand in Kanidm and are not recorded in this repo; if an instance exposes secrets to anyone who can log in to its dashboard (as `hermes-5` does), give it its own group instead (`apps/hermes-5/templates/kanidm-group.yaml`).

### 7. Create `templates/rbac.yaml` (Optional)

**Only needed if the agent requires internal cluster access** (e.g., exec into other pods).

If the agent only needs external access (Telegram, web dashboard), skip this file entirely.

If needed, copy from an existing instance and update:

- Role names: `hermes-agent-*` → `hermes-N-agent-*` (must be unique per instance to avoid ArgoCD shared resource conflicts)
- RoleBinding names: `hermes-agent-*` → `hermes-N-agent-*`
- RoleBinding subjects namespace: `namespace: hermes` → `namespace: hermes-N`
- RoleBinding roleRef names: update to reference the new Role names

### 8. Validate and Deploy

```bash
# Build dependencies
helm dependency build apps/hermes-N/

# Lint
helm lint apps/hermes-N/

# Template (verify resource names)
helm template --include-crds --namespace hermes-N hermes-N apps/hermes-N/

# Commit and push — ArgoCD auto-syncs
git add apps/hermes-N/
git commit -m "hermes-N: Add Hermes agent instance N"
git push
```

## Post-Deployment Configuration

After ArgoCD syncs and the pod is running, configure the agent by copying files to the PVC.

### Configuration Files (on PVC)

All runtime configuration is stored on the PVC at `/opt/data/`:

| File | Purpose |
|------|---------|
| `config.yaml` | Main config: model, skills, plugins, dashboard settings |
| `auth.json` | API credentials for inference providers |
| `.env` | Environment variables: Telegram bot token, allowed users |

**Important**: These files are NOT managed by GitOps. Copy them from an existing instance or create new ones.

Standalone CLI tools and their runtime credentials must also be placed under `/opt/data`; files
installed into the container root filesystem disappear when the pod is recreated. See
[Persistent CLI Tools in Hermes](../troubleshooting/hermes-persistent-cli-tools.md) for the `fj`
installation and authentication pattern.

### Copy Configuration from Existing Instance

A new instance seeds its own `config.yaml` on first start. **Do not copy `config.yaml` from another
instance**: it overwrites the new instance's own config, memories and MCP setup (see
[config overwrite recovery](../troubleshooting/hermes-config-overwrite-recovery.md)) and carries the
other instance's dashboard URL and issuer. Set what the instance needs in its own file
(`dashboard.public_url: https://hermes-N.internal.grigri.cloud`,
`dashboard.oauth.self-hosted.issuer: https://idm.grigri.cloud/oauth2/openid/hermes-N`) and take only
the inference credential from an existing instance, as described next.

### Model provider: Isidoro

**What it is.** Isidoro (the Kiais model gateway) is the LLM gateway all Hermes instances use:
`https://isidoro.grigri.cloud/v1`, OpenAI-compatible. It routes a named tier to whatever upstream
model currently serves it. Documented tiers: `fast` (also the voice assistant's) and `balanced`
(`hermes` to `hermes-4`). `hermes-5` uses `advanced`, which is **not documented in this repo: confirm
it on first use** (check below; if the gateway answers 404 or "model not found", the tier name is
wrong, not the key).

**Config shape** (in the instance's `config.yaml`; for `hermes-5` it is in Git, in
`apps/hermes-5/files/hermes-managed-config.yaml`):

```yaml
model:
  default: balanced                 # the tier: fast | balanced | advanced
  provider: custom:isidoro
  base_url: https://isidoro.grigri.cloud/v1
custom_providers:
  - name: isidoro
    base_url: https://isidoro.grigri.cloud/v1
```

**The key.** It is one API key for all instances. It lives **only** in `/opt/data/auth.json` of each
volume, under `credential_pool` -> `custom:isidoro`; it is not in Vault, not in `config.yaml`, not in
Git. Copy `auth.json` (never `config.yaml`) from an existing instance (here `hermes-4` to `hermes-N`)
as a direct pod-to-pod pipe, so the content never lands in a file on your machine or on screen. Do not
overwrite an `auth.json` the new instance already has:

```bash
K="kubectl --context=grigri"
$K exec -n hermes-N hermes-N-0 -c hermes-N -- test -e /opt/data/auth.json && echo "exists: stop"
$K exec -n hermes-4 hermes-4-0 -c hermes-4 -- stat -c '%u:%g %a' /opt/data/auth.json    # owner and mode of the source
$K exec -n hermes-4 hermes-4-0 -c hermes-4 -- cat /opt/data/auth.json | \
  $K exec -i -n hermes-N hermes-N-0 -c hermes-N -- sh -c 'umask 077; cat > /opt/data/auth.json.tmp && mv /opt/data/auth.json.tmp /opt/data/auth.json'
$K exec -n hermes-N hermes-N-0 -c hermes-N -- chown <uid>:<gid> /opt/data/auth.json   # the source's owner, usually hermes:hermes, mode 600
for ns in hermes-4 hermes-N; do $K exec -n $ns $ns-0 -c $ns -- sha256sum /opt/data/auth.json; done   # hashes must match
```

The whole file also carries the credentials of other providers the source instance uses; if the new
instance should only hold the Isidoro one, filter the stream through
`python3 -I -c 'import json,sys; d=json.load(sys.stdin); json.dump({"version": d.get("version", 1), "credential_pool": {"custom:isidoro": d["credential_pool"]["custom:isidoro"]}}, sys.stdout)'`
in the middle of the pipe (the hashes then differ by design). The entry must carry `base_url`, see
[auth troubleshooting](../troubleshooting/hermes-authentication-credential-issues.md). Hermes reads
the credential when a model call is made, so a fresh instance needs no restart; if a stale credential
state was cached (an earlier 401), delete the pod (`kubectl --context=grigri delete pod hermes-N-0 -n
hermes-N`), since a gateway restart does not clear it.

**Verify** inference works (a one-shot prompt through the configured provider and model). Use
`/opt/hermes/bin/hermes`, the shim that drops root to the `hermes` user: the venv binary
(`/opt/hermes/.venv/bin/hermes`) run through `kubectl exec` as root writes root-owned files into
`/opt/data` that the gateway cannot read:

```bash
kubectl --context=grigri exec -n hermes-N hermes-N-0 -c hermes-N -- /opt/hermes/bin/hermes -z "Reply with the single word ok"
```

**What a missing or wrong key looks like.** The pod starts and stays healthy either way (the
credential is read when a model call is made, not at startup); only inference fails:

| Situation | Symptom |
|---|---|
| No `auth.json` (fresh instance) | Hermes sends the request without a key (`no-key-required`): HTTP 401 from `isidoro.grigri.cloud`; runs and Telegram answers fail, the dashboard and the receiver work |
| Entry without `base_url`, wrong key, or unreadable file (root-owned) | 401 or "Permission denied" in the agent log; fix as in the troubleshooting doc above, then delete the pod |
| Tier does not exist (`advanced` unconfirmed) | 404 / "model not found" with a valid key; change `model.default` |

### Preferred output and display settings

**The owner's standard for every new Hermes instance.** A new instance's `config.yaml` is seeded from
Hermes' example file, whose defaults are chattier than what `hermes`, `hermes-2`, `hermes-3` and `hermes-4`
use (those four agree on every key below; checked 2026-12-13 against their volume configs). The visible
difference is `display.tool_progress`: the seed says `all`, so Telegram announces every tool call. Apply
the list on every new instance:

| Key | Value | Meaning |
|---|---|---|
| `display.tool_progress` | `off` | no "running tool ..." messages in the chat, only the answer (the seed has `all`) |
| `display.tool_preview_length` | `0` | no tool argument previews |
| `streaming.enabled` | `true` | stream the answer as it is written (the seed has `false`) |
| `display.streaming` | `true` | same, in the CLI/TUI |
| `display.interim_assistant_messages` | `true` | show the model's short in-between messages |
| `display.long_running_notifications` | `true` | a note when a run takes long |
| `display.background_process_notifications` | `concise` | short notices from background processes |
| `display.show_reasoning` | `false` | never print the model's reasoning |
| `display.show_cost` | `false` | no cost line |
| `display.runtime_footer.enabled` | `false` | no model/context footer under answers |
| `agent.max_turns` | `200` | tool-calling turns per run (the seed has `500`) |
| `agent.clarify_timeout` | `600` | seconds to wait for an answer to a clarifying question (the seed has `3600`) |
| `agent.restart_drain_timeout` | `180` | seconds a restart waits for running work (the seed has `0`) |
| `session_reset.mode` / `idle_minutes` / `at_hour` | `idle` / `1440` / `4` | a chat starts afresh after a day without messages (the seed has `none`) |
| `compression.idle_compact_after_seconds` | `1800` | compact the context after half an hour idle (the seed has `0`) |
| `compression.hygiene_hard_message_limit` | `400` | hard cap of messages before compaction (the seed has `5000`) |
| `telegram.reactions` | `false` | no emoji reactions on messages |
| `telegram.require_mention` | `true` | in groups answer only when mentioned |

Instances whose config lives on the volume: set each key with `hermes config set <key> <value>` through
the privilege-dropping shim (`kubectl --context=grigri exec -n hermes-N hermes-N-0 -c hermes-N -- /opt/hermes/bin/hermes config set display.tool_progress off`),
or edit `/opt/data/config.yaml` as the `hermes` user, then restart the gateway. For `hermes-5` the list is
in Git (`apps/hermes-5/files/hermes-managed-config.yaml`), pinned like the model: a change in the
dashboard for these keys is silently ignored.

**Check it took effect** (reads the effective config, prints one value):

```bash
for k in display.tool_progress streaming.enabled agent.max_turns session_reset.mode; do
  kubectl --context=grigri exec -n hermes-N hermes-N-0 -c hermes-N -- /opt/hermes/bin/hermes config get $k
done
```

and send the bot a message that needs a tool: only the answer arrives, no tool progress lines.

**Deliberately not part of the standard** (keys the others carry that an instance must decide on itself):
`approvals.*` set to auto-approve and the confirmation prompts switched off (weaker safety prompts) —
`hermes-5` adopted this by owner decision on 2026-12-19, pinned in its managed config, with
`cron_mode: approve` on top (the others keep `deny`); containment of worker text there is the toolset
pin, not the approval prompt — `security.*`, `skills.disabled` and `skills.guard_agent_created: false`, `curator.enabled: true`, the
memory and background-review settings (an instance that reads untrusted text, such as `hermes-5`, switches
them off, see below), `model`/provider (previous section), the browser, terminal and MCP sections, and
cron scheduling (`cron.allow_agent_scheduling: true` on `hermes-5`, see below).

### Configure Telegram

Edit `/opt/data/.env` on the PVC:

```bash
# Telegram Bot Token (from @BotFather)
TELEGRAM_BOT_TOKEN=<bot-token-from-botfather>

# Comma-separated list of allowed user IDs
TELEGRAM_ALLOWED_USERS=<user-id-1>,<user-id-2>

# Default chat for cron delivery
TELEGRAM_HOME_CHANNEL=<user-id-1>
```

**Getting Telegram User IDs**: Users must send a message to the bot first, then check updates:

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | jq '.result[].message.from'
```

### Restart Gateway

After configuration changes, restart the gateway:

```bash
kubectl --context=grigri exec -n hermes-N hermes-N-0 -- pkill -f "hermes gateway"
# s6-overlay will auto-restart the gateway
```

### Verify Configuration

```bash
# Check gateway status
kubectl --context=grigri exec -n hermes-N hermes-N-0 -- /opt/hermes/.venv/bin/hermes gateway status

# Check config
kubectl --context=grigri exec -n hermes-N hermes-N-0 -- /opt/hermes/.venv/bin/hermes config show

# Check logs
kubectl --context=grigri logs -n hermes-N hermes-N-0 --tail=50
```

## Forkline external Foreman (`hermes-5`)

Runbook for a **new Hermes instance that coordinates Forkline staging runners from outside**
(an "external Foreman"), with `apps/hermes-5` as the worked example. It starts worker tasks through
the Forkline MCP server, is woken by a signed webhook when a worker ends, reads the result and tells
the owner on Telegram only when a human is needed. Unlike `hermes` to `hermes-4`, its *managed* config is
in Git (Hermes managed scope, secrets from Vault) instead of copied onto the volume — but what is on the
volume has grown: the skills, the Telegram topic list, the SSH key and working clone, and persistent
memory all live on the PVC and are not in this public repository. The general procedure above (chart,
Kanidm, route) still applies; this section adds what is specific.

```text
Forkline staging worker --HTTPS 443--> Envoy internal (192.168.193.13)
   POST https://hermes-5.internal.grigri.cloud/hooks/forkline   (Exact path, POST only, no login)
        |
        v   pod hermes-5 (Kata, prusik)
   receiver :8080   verify Standard Webhooks signature + timestamp, echo the subscription
        |           challenge, dedupe on webhook-id, size/time/rate caps, re-sign (Svix headers)
        v   127.0.0.1:8644   (Hermes webhook platform, bound to loopback only)
   hermes-5 agent   route `forkline`: only correlation_id h5-*, toolset forkline only,
        |           skill forkline-foreman, answer -> Telegram (or [SILENT]); model Isidoro `advanced`
        +--> https://mcp.staging.forkline.dev/mcp          Bearer = Forkline PAT (direct)
        +--> https://mcp.grigri.cloud/grafana/mcp          OAuth via the homelab MCP gateway
```

What is where:

| Piece | Source |
|---|---|
| `/etc/hermes/config.yaml` (model, tool surface, MCP servers, webhook route) | `apps/hermes-5/files/hermes-managed-config.yaml`, Hermes managed scope: wins over the volume's `config.yaml` leaf by leaf, the agent cannot change it |
| Skills (forkline-foreman, forkline-blog) | `/opt/data/skills/<name>/SKILL.md` on the PVC; not in git (see "Pod-resident skills" below) |
| Working clone for the blog workflow | `/opt/data/repos/forkline-ops` on the PVC, over SSH with the `hermes-agent` deploy key (see "Repo access from the pod" below) |
| Receiver | `apps/hermes-5/files/receiver.py` (stdlib Python, sidecar), tests `apps/hermes-5/tests/test_receiver.py` |
| Per-workflow reply routing | plugin `apps/hermes-5/files/foreman_routing.py` + route script `files/forkline_route.py`, installed on the PVC by the `install-foreman-routing` init container; tests `tests/test_foreman_routing.py`. On a human Telegram turn that starts a workflow (`start_task` with `correlation_id: h5-*`) the plugin records the chat/topic in `/opt/data/foreman-routing.db`; background continuations of a recorded workflow are allowed, unrecorded ones are blocked. The webhook route script looks the destination up by correlation_id and fills `deliver_extra` (`chat_id`/`thread_id`), so a completion lands in the topic the work started in; unknown origins fall back to the Telegram home channel, never a guessed topic. The database and the plugin code stay on the PVC; nothing is committed |
| Subscription keeper | `apps/hermes-5/files/keeper.py`, enabled in `values.yaml` since the second PR (step 9) |
| Grafana MCP | same pattern as `apps/hermes`: Kanidm service account `hermes-5-mcp` (token Secret `hermes-5-mcp-token`), `files/mcp_gateway_token.py` (byte-identical copy, guarded by `tests/test_render.py`) as init container + refresher sidecar, member of `mcp-gateway-agents` in `apps/mcp-gateway/values.yaml` |
| Forgejo MCP | `homelab-forgejo` in the managed config, passthrough route `https://mcp.grigri.cloud/forgejo/mcp`: a dedicated scoped Forgejo PAT (`secret/hermes-5/forgejo-token`, scopes `read:repository write:repository read:issue write:issue read:user`) injected as `FORGEJO_TOKEN` and sent as the Bearer on every request. No OAuth flow, no Kanidm scope. Granted to `cli`/`telegram` only, never to webhook/cron (`planning/forgejo-mcp-deployment.md`, Option C) |
| Secrets | ExternalSecrets (`templates/external-secrets.yaml`); the Isidoro key is not one of them (`auth.json`, step 8) |
| Dashboard group | `hermes-5-users` (`templates/kanidm-group.yaml`), owner only |

Tests: `python3 apps/hermes-5/tests/test_receiver.py`, `test_render.py`, `test_foreman_routing.py` and
`test_hermes_toolsets.py`.
The Hermes ones run the pinned Hermes release's real code: the first run clones it (shallow) and builds
a small virtualenv under `~/.cache/homelab-hermes/<tag>`; offline, set `HERMES_SRC` (a checkout) and
`HERMES_PYTHON` (an interpreter with `aiohttp`, `PyYAML`, `requests`, `httpx`), otherwise they skip
with the reason.

### Runbook for a new instance, in order

**0. Prerequisites.** `kubectl --context=grigri` access; the Forkline staging web app login (to create
the token); `vault` CLI access for the owner (agents have none); Telegram; the Forkline operator
changes of step 3 merged (they are in `multivara/gitops`, outside this repo).

**1. Vault entries (the owner creates them first).** KV v2 mount `secret`. Merging before they exist is
safe but leaves the Argo app degraded: the ExternalSecrets cannot sync, the Secrets are missing and the
pod stays in `CreateContainerConfigError`; it starts by itself once the entries exist (Reloader). No
entry is written by an agent and no secret is ever put on a command line or in Git.

| Vault path | Key | Value | Read by (Secret) |
|---|---|---|---|
| `secret/hermes-5/forkline-token` | `token` | a Forkline staging personal access token with the scopes listed in Forkline's Hermes guide, expiry at most 90 days (staging web app: Settings -> API Tokens; the CLI v0.86.0 cannot grant the events scope, use the web UI) | agent (`hermes-5-hermes-env`), keeper |
| `secret/hermes-5/forgejo-token` | `token` | a Forgejo PAT named `hermes-5-mcp` (git.grigri.cloud: Settings -> Applications -> New access token), resource access "All", scopes `read:repository write:repository read:issue write:issue read:user`. The Forgejo API refuses PAT creation with token auth ("auth method not allowed"), use the web UI | agent (`hermes-5-hermes-env`, `FORGEJO_TOKEN`) |
| `secret/hermes-5/forkline-webhook` | `secret` | `whsec_` + base64 of 32 random bytes (Forkline -> receiver) | receiver (`hermes-5-forkline-receiver`), keeper |
| `secret/hermes-5/forkline-hermes-route` | `secret` | `whsec_` + base64 of 32 random bytes (receiver -> Hermes) | agent and receiver |
| `secret/hermes-5/telegram` | `bot-token` | the new bot's token (one bot per instance) | agent (`TELEGRAM_BOT_TOKEN`) |
| `secret/hermes/telegram` (the original instance's entry, already there) | `user_id` | your numeric Telegram user id, shared by all instances: it is both the allowed user and the home channel (in a private chat the chat id equals the user id) | agent (`TELEGRAM_ALLOWED_USERS`, `TELEGRAM_HOME_CHANNEL`) | agent (`TELEGRAM_*` env; Hermes reads them from the process environment, nothing goes to `/opt/data/.env`) |

```bash
export VAULT_ADDR=https://vault.internal.grigri.cloud
wl-paste | tr -d '\n' | vault kv put secret/hermes-5/forkline-token token=-          # clipboard, nothing shown
printf 'whsec_%s' "$(openssl rand -base64 32)" | vault kv put secret/hermes-5/forkline-webhook secret=-
printf 'whsec_%s' "$(openssl rand -base64 32)" | vault kv put secret/hermes-5/forkline-hermes-route secret=-
read -rs BOT; printf %s "$BOT" | vault kv put secret/hermes-5/telegram bot-token=-; unset BOT
```

**2. Telegram bot.** Create a NEW bot with @BotFather for this instance (one bot per instance: two
gateways polling one bot fight over updates). Put its token in the entry above. Your user id is not
stored per instance: all instances read it from `user_id` in the original instance's entry
(`secret/hermes/telegram`). If that entry does not exist yet, create it, getting the id as in
"Getting Telegram User IDs" above (without leaving a token in shell history). After the first start
send the bot one message from the allowed account: Hermes answers only allowed users.

**3. Forkline side (operator, once per receiver address).** When the receiver is on a private address
(here `hermes-5.internal.grigri.cloud`, resolving to the internal gateway `192.168.193.13`), Forkline
staging must be allowed to call it: the event-callback allowlist, the delivery worker's egress to the
internal gateway on ports 443 and 10443, and the carve-out of `192.168.193.13` from the denied
ranges. Done for staging only in `multivara/gitops` PRs #370 and #371. Production never calls a
private address. The callback URL must be `https` on 443 with an exact host and path.

**4. Kanidm.** Declarative, except group membership, which is added in step 8:
- Dashboard login: `hermes-5-users` (KanidmGroup, no members in Git, created by the chart sync of
  step 6).
- Grafana: the Kanidm service account `hermes-5-mcp` is only useful when its name is on the
  authoritative `serviceMembers` line of `apps/mcp-gateway/values.yaml`
  (`[grafana-mcp, hermes-5-mcp]`), which puts it in the `mcp-gateway-agents` group. That group
  grants the Grafana scope and also the Firecrawl and Context7 scopes (owner-approved; the Foreman's
  tool surface contains no such server, so they are unused). Forgetting the line makes the gateway
  token exchange be refused.

**5. Chart, receiver, route and DNS.** `apps/hermes-5` (copy it for a new instance and rename). Points
that bite: the route `forkline-hook` is an Exact `/hooks/forkline` match for `POST`, goes to the
receiver instead of the dashboard, and removes `X-Auth-Request-*` request headers; **both routes
carry the annotation `external-dns.kubernetes.io/enabled: "true"`** because there is no wildcard DNS for
`*.internal.grigri.cloud` (without it the host does not resolve, from the cluster or the LAN).

**6. Merge order.** (a) Vault entries (step 1), (b) the Forkline operator changes (step 3),
(c) the PR for the chart; Argo CD syncs on merge. If (c) goes first the app is degraded until (a).
Add `hermes-5-mcp` to `serviceMembers` in the same PR (it touches `apps/mcp-gateway`, which resyncs the
Kanidm group). Enable the keeper in a second PR (step 9), after the first one is healthy.

**7. After the sync: checks.**
`kubectl --context=grigri get pod,externalsecret,httproute,kanidmgroup -n hermes-5` (ExternalSecrets
`SecretSynced`, routes `Accepted`, all pod containers Ready);
`kubectl --context=grigri logs -n hermes-5 hermes-5-0 -c receiver` (listening on :8080);
the route from the LAN, which must answer 401 (reaches the receiver, request unsigned):

```bash
curl -sk --resolve hermes-5.internal.grigri.cloud:443:192.168.193.13 -o /dev/null -w '%{http_code}\n' \
  -X POST https://hermes-5.internal.grigri.cloud/hooks/forkline
```

Grafana MCP connected in the agent log (`/reload-mcp` in Telegram after the first start if needed).
The first Grafana call makes Grafana create a Viewer user for the new service account (`auth.jwt` auto
sign-up); this is expected.

**8. Manual steps (owner).** Two, after the sync of step 6 created the group and the pod:
- The Isidoro key: copy `auth.json` from an existing instance with the
  exact command in "Model provider: Isidoro" above, delete the pod only if a stale state is cached, and run its verification one-shot.
  The model is already in Git (`advanced` on Isidoro: the tier name is unconfirmed, see that section).
  Nothing else is copied: not `config.yaml`, not `.env`. **The model changes only in Git**: the managed
  config pins `model.default`, `model.provider` and `model.base_url`, so picking another model in the
  dashboard is silently ignored.
- Dashboard access: `kanidm group add-members hermes-5-users <you>`; until then Kanidm
  refuses the login. Then send the bot one message from an allowed Telegram account (step 2).

**9. Subscription (enable the keeper), once steps 7 and 8 are healthy.** Set
`app-template.controllers.hermes-5.containers.forkline-keeper.enabled: true` (it also renders the
keeper's ExternalSecret `hermes-5-forkline-keeper`). The keeper sends the subscribe request on start
and renews it every few hours (a token subscription lives at most 7 days, `refresh_before` at 80%), with
no LLM involved. Equivalent one-off call, with the secrets read from Vault and never on a command line:

```bash
export VAULT_ADDR=https://vault.internal.grigri.cloud
FORKLINE_TOKEN=$(vault kv get -field=token secret/hermes-5/forkline-token) \
WEBHOOK_SECRET=$(vault kv get -field=secret secret/hermes-5/forkline-webhook) python3 -I - <<'PY'
import json, os, urllib.request
types = ["task.completed", "task.failed", "task.cancelled", "task.suspended"]
body = {"name": types[0], "arguments": {"types": types},
        "delivery": {"url": "https://hermes-5.internal.grigri.cloud/hooks/forkline",
                     "secret": os.environ["WEBHOOK_SECRET"]},
        "ttl_ms": 604800000}
req = urllib.request.Request("https://api.staging.forkline.dev/v1/event-subscriptions",
    data=json.dumps(body).encode(), method="POST",
    headers={"Authorization": "Bearer " + os.environ["FORKLINE_TOKEN"], "Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=30) as r:
    answer = json.load(r)
print({k: answer.get(k) for k in ("id", "status", "expires_at", "refresh_before")})
PY
```

`GET /v1/event-subscriptions` (same token) lists it. Rotating `forkline-webhook` needs a new subscribe
with the new secret; rotating `forkline-hermes-route` only a pod restart (Reloader does it).

### Pod-resident skills

Skills live at `/opt/data/skills/<name>/SKILL.md` on the PVC, not in this public repository. The
init container that used to copy them from a ConfigMap has been removed. Canonical copies are kept
pod-side; the repository holds no skill files.

Current skills on hermes-5:

| Skill | PVC path | Purpose |
|---|---|---|
| `forkline-foreman` | `/opt/data/skills/forkline-foreman/SKILL.md` | Coordinate Forkline staging workers |
| `forkline-blog` | `/opt/data/skills/forkline-blog/SKILL.md` | Blog post drafting workflow |

Because the skills are not in Git, the rules they carry are reviewed only on the pod: `forkline-blog`
holds the workflow's containment rules (verify before acting), and the pipeline record it works from is
private (`multivara/automations`, `playbooks/blog-pipeline/`). Nothing in this repository or in these
files carries a credential or the owner's chat id.

**Update workflow.** Copy the new skill into the pod and restart the gateway so Hermes reloads it:

```bash
# Create the skill directory if it does not exist yet
kubectl --context=grigri exec -n hermes-5 hermes-5-0 -c hermes-5 -- \
  mkdir -p /opt/data/skills/<name>

# Copy the skill file into the hermes-5 container
kubectl --context=grigri cp /path/to/SKILL.md hermes-5/hermes-5-0:/opt/data/skills/<name>/SKILL.md \
  -c hermes-5

# Restart the gateway (s6-overlay auto-restarts it)
kubectl --context=grigri exec -n hermes-5 hermes-5-0 -- pkill -f "hermes gateway"
```

**Caveat.** Skills live on the PVC (`/opt/data/skills/`). If the PVC is recreated from scratch,
skills are lost and must be re-copied. Daily ZFS snapshots of the PVC exist, so restoring from a
recent snapshot preserves them.

### Repo access from the pod

The blog workflow needs `multivara/forkline-ops`, and the credential is an **SSH deploy key only** —
there is no Forgejo token for hermes instances and nothing to put in Vault. The `hermes-agent` key
`hermes-0` already uses is copied pod-to-pod, so no private key material touches a workstation:

```bash
kubectl --context=grigri -n hermes exec hermes-0 -c hermes -- tar -C /opt/data/home -cf - .ssh |
  kubectl --context=grigri -n hermes-5 exec -i hermes-5-0 -c hermes-5 -- tar -C /opt/data/home -xf -
```

Then `chmod 700 /opt/data/home/.ssh`, `chmod 600` on the key, and the `/opt/data/.ssh` symlink that
`hermes-0` has. `known_hosts` arrives inside that tar and already covers `[git.grigri.cloud]:29518`, so
confirm the offered host key against it (`ssh-keygen -lf`) instead of scanning the host fresh. The clone
is `/opt/data/repos/forkline-ops`; `pull --ff-only` is the intended use and pushing from it is not.

**The part that bites:** the agent runs as `hermes` (uid 10000) whose passwd home is `/opt/data`, and
`ssh` and `git` resolve the home directory from the **passwd entry, not `$HOME`** — setting `HOME=...` on
a `kubectl exec` (which lands in the container as root, home `/root`) does not redirect `~/.ssh`. The
symptom is `Host key verification failed` even with a correct, well-permissioned `/opt/data/home/.ssh`.
Run repository commands as the agent user instead:

```bash
kubectl --context=grigri exec -n hermes-5 hermes-5-0 -c hermes-5 -- \
  runuser -u hermes -- git -C /opt/data/repos/forkline-ops pull --ff-only
```

The git identity is `user.name`/`user.email` in `/opt/data/.gitconfig` (what the agent user reads), with
a copy at `/opt/data/home/.gitconfig` matching `hermes-0`. The file and terminal tools granted on
`telegram` and `cli` reach this key, so the clone is inside the owner-path blast radius described under
"Tool surface and what the dashboard shows".

### BLOG topic in the volume config

The Telegram DM topic list lives in the **volume** config (`/opt/data/config.yaml`, under
`platforms.telegram.extra.dm_topics`), not in the managed config. Shape (`chat_id` is the owner's user
id, which in a private chat equals it; `thread_id` is the topic Bot API created):

```yaml
platforms:
  telegram:
    extra:
      dm_topics:
        - chat_id: <CHAT_ID>
          topics:
            - name: BLOG
              thread_id: <THREAD_ID>
```

**Why it is not managed.** The Telegram adapter reads its `extra.dm_topics` from the effective config
and, for a named topic, reuses `thread_id` when the entry has one; otherwise it calls
`createForumTopic` and saves the new id back into `/opt/data/config.yaml`
(`_persist_dm_topic_thread_id`). The managed overlay replaces list-valued keys wholesale rather than
merging into them, so a managed `dm_topics` entry shadows the volume entry and the saved `thread_id`
is never seen. Declaring the topic in Git therefore recreated it on every start: three `BLOG` topics
after three boots, each one overwriting the id saved by the last. The managed section now carries a
comment only, and the volume entry holds the id, so restarts reuse the single topic.

**Changing the topics.** Edit the volume config — the owner-only dashboard (`hermes-5-users`; the file,
config and environment pages are the owner's) or `kubectl --context=grigri exec -n hermes-5 hermes-5-0
-c hermes-5 -- $EDITOR /opt/data/config.yaml` — keep `chat_id` equal to `TELEGRAM_HOME_CHANNEL`, drop
`thread_id` to have Hermes create a fresh topic, then restart the gateway:

```bash
kubectl --context=grigri exec -n hermes-5 hermes-5-0 -c hermes-5 -- pkill -f "hermes gateway"
```

Set the file to `0640 hermes:hermes` if you touch it by hand. Removing a stray topic:
`curl -s "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/deleteForumTopic" -d
chat_id=$TELEGRAM_HOME_CHANNEL -d message_thread_id=<ID>` from inside the pod, so no token is
entered on a workstation. Keep the newest id and delete the rest.

**Caveat.** `config.yaml` is on the PVC. A PVC recreated from scratch loses the pinned `thread_id` and
Hermes creates a new topic on the next start (harmless, but it is a new thread); a restore from one of
the daily ZFS snapshots keeps it.

### Tool surface and what the dashboard shows

Worker output is untrusted text that reaches the agent through four entry points: the webhook route,
Telegram, cron and the dashboard chat. The pod environment holds the Forkline token, the Telegram token,
the route secret and the OIDC client secret. The machine tools are granted per entry point — only to the
two the owner types into — so the paths a worker reaches still get nothing of that kind:

- `platform_toolsets` pins `cli` (the dashboard chat) and `telegram` to
  `[forkline, homelab-grafana, homelab-forgejo, file, terminal, memory, cronjob]`, `cron` to
  `[forkline, cronjob]`, and `webhook` to `[forkline]`. A pin is an allowlist, so the worker-carrying
  paths get no shell, no files and no memory: what a worker says cannot be written down and read back
  into a later run. The route holds no native tool beyond the harmless `clarify`; cron holds only
  `cronjob`.
- `agent.disabled_toolsets` (subtracted last, for every platform) keeps web, search, browser, code
  execution, skills management, delegation, session search, vision and the rest off everywhere,
  including on the two paths that now do have files and a shell.
- **Cron scheduling is on (owner decision 2026-12-19).** `cron.allow_agent_scheduling: true` drops
  Hermes' built-in policy denial of the `cronjob` toolset for cron-spawned runs (the "cron-librarian"
  pattern), and `cronjob` joins the `cli`/`telegram`/`cron` pins and leaves `disabled_toolsets` — the
  gate alone is a no-op while the denylist or the allowlists block it. The owner can schedule from chat,
  and a cron run can manage the cron table. The webhook route stays Forkline-only, so worker text on the
  route cannot schedule jobs; cron still gets no shell, files or memory.

**Two details of how Hermes resolves that cost time.**

- **`coding` and `debugging` had to leave `disabled_toolsets`** along with `file`, `terminal` and
  `memory`. They are composites containing every file, terminal and memory tool, and the agent subtracts
  the list at TOOL granularity (`tools/toolsets.py::_prune_toolsets_stripped_by_disabled` also drops a
  toolset whose tools are all stripped). Keeping them makes the pin a silent no-op: it reads correctly in
  the config and only `memory` comes through. Their other tools stay off through the individual entries,
  which the test asserts (`web`, `browser`, `code_execution`, `skills`, `delegation`, `session_search`).
- **Memory is on, so the forks that write to it by themselves must not be.** `memory.memory_enabled` and
  `user_profile_enabled` are true with hermes-0's limits (`memory_char_limit: 2200`, `user_char_limit:
  1375`, `flush_min_turns: 6`, `nudge_interval: 10`). `auxiliary.background_review.enabled`,
  `curator.enabled` and `skills.creation_nudge_interval` deliberately stay `false`/`false`/`0`: background
  review and the curator fork an agent with its own memory/skill whitelist that ignores both
  `agent.disabled_toolsets` and the per-route `toolsets` pin, so they would capture worker text into
  memory however the routes are pinned. The other instances keep them on.

`tests/test_hermes_toolsets.py` proves the result with the real Hermes code: the toolsets and the tool
list per entry point, that the machine tools reach `cli` and `telegram` only and never the route, cron or
webhook, and that nothing else arrived with them.

Memory serves the owner's own work, not the Foreman's. That path is still stateless by pin and Forkline
is still its ledger: the skill reads `list_events`, `get_task_result` and `list_tasks`, uses deterministic
`h5-...` correlation ids and idempotency keys, and the owner can ask in Telegram to "catch up" after an
outage. There is no reconcile cron job. What keeps the blog workflow from acting on its own — verify
before acting — is a rule in the `forkline-blog` skill, not something the toolsets enforce; its pipeline
record is private (`multivara/automations`, `playbooks/blog-pipeline/`) and not in this repository.

What stays exposed:

- **The two MCP servers are the blast radius on the worker path.** The Forkline token can start and stop
  staging runners within the token's scopes and budget; the Grafana service account is a Viewer.
- **Files, a shell and memory on the owner's path.** `telegram` and `cli` can read and write the pod as the
  agent user (`hermes`, uid 10000, home `/opt/data`): the whole PVC, the SSH deploy key under
  `/opt/data/home/.ssh`, the Forkline clone, the pod environment. Prompt injection reaching those two
  paths therefore has real local effect — the containment is who may talk to them (`hermes-5-users`,
  `TELEGRAM_ALLOWED_USERS`, owner only) and that worker text arrives on the pinned route instead.
- **Memory persists** in `/opt/data/memories/` on the PVC and is carried between sessions. Nothing on the
  worker path can write it (no memory tool there, and the auto-capture forks are off), so its content is
  what the owner's own conversations put there.
- **Dashboard.** `GET /api/config` returns the config with `${VAR}` expanded, so whoever can log in to
  the dashboard reads the Forkline token and the route secret. Hermes has no header source that stays
  unexpanded (`${env:VAR}` expands the same way and other sources are not resolved), so the mitigation is
  access: only `hermes-5-users`, owner only, instead of the shared `hermes-users` whose members are
  managed by hand and not recorded in Git. The dashboard's file, config and environment pages are the
  owner's by the same rule. Other dashboard pages were not audited.
- **Not pinned away:** `api_server` and `discord` are not enabled by this chart, but they are also not
  pinned, so they take whatever `agent.disabled_toolsets` allows — which now includes file, terminal and
  memory. Enabling either is a config change that widens the shell surface; the test records the current
  answer rather than assuming the old one.
- Not restricted by config: the owner's own `kubectl exec` and dashboard access (by design), and the
  receiver's shared connection slots (a flood of slow unsigned connections is cut at 10 s, but can still
  delay a delivery; Forkline retries).

### Known limits (not changed now)

- Concurrent webhook runs can overshoot the prompt-level budget (3 workers, 8 per piece, 20 per day):
  the limit is read by each run from Forkline, not enforced by a lock.
- The keeper uses the same Forkline token as the agent. A subscribe-only token for the keeper is a
  follow-up that needs a fifth Vault entry.
- The gateway group (`mcp-gateway-agents`) also grants the Firecrawl and Context7 scopes
  (owner-approved); the Foreman has no tool that uses them.
- `advanced` (the model tier) is unconfirmed until first use.
- **Dashboard chat toolset.** The chat in the dashboard is built by the TUI gateway (`tui_gateway`) from the
  `cli` pin — `forkline`, `homelab-grafana`, `file`, `terminal`, `memory` — and it does **not** apply
  `agent.disabled_toolsets`, so anything reachable there is reachable through the pin alone. `project` is
  still disabled and the TUI catalog resolves to the file/terminal/memory tools (plus `process_manage`,
  which registers with the terminal toolset). If loading the config throws it falls back to every toolset.
  The `cli` pin is therefore the only control on that path, and the dashboard is owner only
  (`hermes-5-users`). `test_hermes_toolsets.py` runs `tui_gateway`'s own toolset construction and asserts
  the pin and that catalog; it cannot test the failure fallback.
- **Tool-surface tests run against a newer Hermes than the image.** `/tmp/opencode/hermes-src` is not the
  pinned tag: five of the original ten assertions fail against the *committed* config with that checkout,
  and some pinned strings differ (per-route `toolsets` is keyed on `user_id` there, and it logs topic
  reuse the deployed build does not). The expectations encode the intended resolution; re-check them
  against the image's own release before trusting a green run as proof about the pod.

### Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Hermes rejects the delivery, 401 "invalid signature", with `webhook-*` headers | Hermes' webhook platform reads the Svix header names (`svix-*`), Forkline sends `webhook-*`. That is why the receiver sits in between and re-signs; never point Forkline at port 8644. |
| The route's `events:` filter never matches | Hermes reads the event type from `event_type` or `type`; Forkline bodies carry `name`. Filter on a body field instead (`filters` on `data.correlation_id`, as the route does). |
| No events arrive after about a week | A subscription made with a token lives at most 7 days. Keeper off or failing: `kubectl --context=grigri logs -n hermes-5 hermes-5-0 -c forkline-keeper`; resubscribe (step 9). |
| Deliveries stopped, subscription listed as suspended | Forkline suspends after 20 consecutive failed deliveries (and at once on a 410). Fix the cause (receiver down, wrong secret, 4xx/5xx), then subscribe again. Failed signatures from unsigned traffic are limited in their own bucket and never count against signed deliveries. |
| `forkline` CLI refuses to create the token or subscription | CLI v0.86.0 rejects the events scope: create the token in the staging web UI. |
| Grafana tools missing or their calls refused | `hermes-5-mcp` missing from `serviceMembers`, the `mcp-gateway-token` init container failed, or `/opt/data/mcp-tokens/homelab-grafana.json` missing: check the init container log. |
| A new Grafana user "hermes-5-mcp" appears | Expected: the first call auto-creates a Viewer (`auth.jwt` auto sign-up). |
| Pod in `CreateContainerConfigError` | A Vault entry is missing or misnamed (`kubectl --context=grigri describe externalsecret -n hermes-5`). |
| Agent answers 401 from `isidoro.grigri.cloud`, or "model not found" | `auth.json` missing, wrong or root-owned, or the tier does not exist: see "Model provider: Isidoro". |
| `hermes-5.internal.grigri.cloud` does not resolve | The `external-dns.kubernetes.io/enabled: "true"` annotation is missing on the HTTPRoute (no wildcard DNS). |
| Kanidm refuses the dashboard login | Your account is not in `hermes-5-users` (step 8). |
| Dashboard login fails with `Unknown provider in cookie: 'self-hosted\\073state=...` | An Envoy OIDC `SecurityPolicy` is on the route: remove it ([details](../troubleshooting/envoy-oidc-breaks-quoted-app-cookies.md)). |

### To verify on the first live delivery

Checked on 2026-12-13 by the subscription's verification round-trip (Forkline control plane log:
`answered an event subscription verification request ... result="ok"`; receiver log: `answered
subscription verification`), which is a real delivery from the Forkline worker to the receiver:

- [x] The Forkline worker reaches the receiver: port 443 admitted by the egress policy, the denied-range
      carve-out effective.
- [x] DNS for `hermes-5.internal.grigri.cloud` resolves from the Forkline namespace (`calypso`).
- [x] TLS: the internal gateway's certificate is accepted by the delivery worker.
- [x] Kata: the receiver's httpGet probes pass under the Kata runtime (pod stays Ready, 4 containers).

Still open until the first real task event:

- [ ] The `subPath` mount of `/etc/hermes/config.yaml` is the managed file Hermes reads (agent log shows the
      `forkline` route and both MCP servers).
- [ ] One real event produces exactly one run, and a replayed delivery answers `duplicate`.
- [ ] Port 10443 (the second port the egress policy admits) is exercised: nothing used it yet.

Also seen at the first start (harmless so far): the agent container logs `config predates version 12 ...
can no longer be auto-migrated` for the volume's seeded `config.yaml`; the managed config is unaffected.

### Design notes

- **Why a receiver in front of Hermes.** Forkline signs with Standard Webhooks (`webhook-*` headers) and
  verifies every new subscription with a challenge that must be echoed within 5 s. Hermes validates the
  same HMAC scheme under the Svix names but cannot echo a challenge. The receiver answers Forkline 2xx
  only after Hermes accepted the event, so a Hermes restart makes Forkline retry (30 s, 2 min, 5 min,
  10 min) instead of losing it.
- **Event data is untrusted.** The route's toolset is the `forkline` MCP server only, and the route
  prompt contains ids only (never `error_message`). Memory exists on this instance now, but the route
  carries no memory tool and the auto-capture forks are off, so an event cannot write it; that is what
  makes enabling `memory` on `cli`/`telegram` compatible with the worker path.
- **Only `/hooks/forkline` bypasses the dashboard.** Everything else on the host goes to the dashboard
  and its own OIDC login, except the public paths listed in "Create `values.yaml`" above.
  No NetworkPolicy, like `hermes` to `hermes-4` (an LLM harness would normally get one, see
  `docs/conventions/deploying-new-apps.md` 2.7, but ingress isolation is off cluster-wide and the
  existing instances have none; revisit for all instances together).

## Common Pitfalls

### Dashboard Login Fails: `Unknown provider in cookie`

An Envoy Gateway OIDC `SecurityPolicy` is on the dashboard route. **Solution**: remove it, the
dashboard has its own OIDC login. See
[Envoy OIDC breaks quoted app cookies](../troubleshooting/envoy-oidc-breaks-quoted-app-cookies.md).

### ArgoCD Shared Resource Conflicts

If RBAC Roles have the same name across instances (e.g., `hermes-agent-radarr` in both `hermes` and `hermes-2`), ArgoCD reports `SharedResourceWarning` and the app stays `OutOfSync`. **Solution**: Use unique Role names per instance (`hermes-N-agent-*`).

### Dashboard Refuses to Bind (No Auth Provider)

Dashboard logs `Refusing to bind dashboard to 0.0.0.0` and the route returns 502. **Solution**: Ensure `HERMES_DASHBOARD_OIDC_ISSUER` is set and the Kanidm OAuth2 client is registered with the correct origin and redirect URL.

### Kanidm Rejects Redirect URI

Login redirects to Kanidm but shows an error. **Solution**: Set `HERMES_DASHBOARD_PUBLIC_URL` to the exact external URL (with `https://`). Kanidm requires an exact match.

### Telegram Bot Not Responding

Gateway logs show `No messaging platforms enabled`. **Solution**: Ensure `.env` file has `TELEGRAM_BOT_TOKEN` set and the file is readable by the hermes user. Restart the gateway after changes.

### OIDC Issuer Must Be Unique

Each instance needs its own Kanidm OAuth2 client with a unique issuer URL (`openid/hermes-N`). Sharing the same issuer across instances causes redirect conflicts.

## Checklist

- [ ] Kanidm users are members of `hermes-users` (shared, `hermes` to `hermes-4`) or of the instance's own group (`hermes-5-users`)
- [ ] DNS propagated for `hermes-N.internal.grigri.cloud`
- [ ] Route `Accepted` and no `SecurityPolicy` on it (`kubectl --context=grigri get httproute,securitypolicy -n hermes-N`)
- [ ] Dashboard accessible at `https://hermes-N.internal.grigri.cloud`
- [ ] OIDC login works (Kanidm OAuth2 client registered)
- [ ] Inference provider configured: `auth.json` copied and the Isidoro one-shot answers ("Model provider: Isidoro")
- [ ] Required skills/plugins enabled
- [ ] Messaging channels connected (if needed)
- [ ] Required standalone CLI tools and their configuration are stored under `/opt/data`

## Useful Commands

```bash
# Check pod status
kubectl --context=grigri get pod/hermes-N-0 -n hermes-N -o wide

# View logs
kubectl --context=grigri logs -n hermes-N hermes-N-0 --tail=50 -f

# Open interactive session
kubectl --context=grigri exec -n hermes-N -it hermes-N-0 -- /opt/hermes/.venv/bin/hermes

# Health check
kubectl --context=grigri exec -n hermes-N hermes-N-0 -- /opt/hermes/.venv/bin/hermes doctor
```
