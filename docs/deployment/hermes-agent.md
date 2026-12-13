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
| Kanidm OAuth2 Client | `hermes-N` (dashboard login) and `hermes-N-envoy` (gateway `SecurityPolicy`) |
| Kanidm Group | `hermes-users` (shared across all instances) |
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

**Important**: the `SecurityPolicy` (`templates/security-policy.yaml`) and the `hermes-N-envoy`
client (`templates/kanidm-oauth2-client-envoy.yaml`) keep the scope map group `hermes-users` — all
instances share the same Kanidm group — but each instance has its own client and its own claim
value (`access` = `[hermes-N-envoy]`). Recipe:
[`gateway-api-routes.md`](../conventions/gateway-api-routes.md#authentication).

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

**Note**: No `kanidm-group.yaml` — all instances share the existing `hermes-users` group.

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

```bash
# Copy config files from hermes to hermes-N
kubectl --context=grigri exec -n hermes hermes-0 -- cat /opt/data/config.yaml > /tmp/config.yaml
kubectl --context=grigri exec -n hermes hermes-0 -- cat /opt/data/auth.json > /tmp/auth.json
kubectl --context=grigri exec -n hermes hermes-0 -- cat /opt/data/.env > /tmp/.env

# Update instance-specific values in config.yaml:
# - dashboard.public_url: https://hermes-N.internal.grigri.cloud
# - dashboard.oauth.self-hosted.issuer: https://idm.grigri.cloud/oauth2/openid/hermes-N

# Copy to new instance
kubectl --context=grigri cp /tmp/config.yaml hermes-N/hermes-N-0:/opt/data/config.yaml
kubectl --context=grigri cp /tmp/auth.json hermes-N/hermes-N-0:/opt/data/auth.json
kubectl --context=grigri cp /tmp/.env hermes-N/hermes-N-0:/opt/data/.env
```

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

`apps/hermes-5` is a Hermes Agent that coordinates **Forkline staging** runners from outside: it
starts worker tasks through the Forkline MCP server, is woken by a signed webhook when a worker
ends, reads the result and tells the owner on Telegram only when a human is needed. Unlike
`hermes` to `hermes-4`, its configuration is in Git (managed scope, secrets from Vault) instead of
copied onto the PVC.

```text
Forkline staging worker --HTTPS 443--> Envoy internal (192.168.193.13)
   POST https://hermes-5.internal.grigri.cloud/hooks/forkline   (Exact path, POST only, no OIDC)
        |
        v   pod hermes-5 (Kata, prusik)
   receiver :8080   verify Standard Webhooks signature + timestamp, echo the subscription
        |           challenge, dedupe on webhook-id, size/rate caps, re-sign (Svix headers)
        v   127.0.0.1:8644   (Hermes webhook platform, bound to loopback only)
   hermes-5 agent   route `forkline`: only correlation_id h5-*, toolsets forkline + memory,
        |           skill forkline-foreman, answer -> Telegram (or [SILENT])
        +--> https://mcp.staging.forkline.dev/mcp          Bearer = Forkline PAT (direct)
        +--> https://mcp.grigri.cloud/grafana/mcp          OAuth via the homelab MCP gateway
```

What is where:

| Piece | Source |
|---|---|
| `/etc/hermes/config.yaml` (MCP servers, webhook route) | `apps/hermes-5/files/hermes-managed-config.yaml`, Hermes managed scope: wins over the PVC `config.yaml` leaf by leaf, agent cannot change it |
| Foreman skill | `apps/hermes-5/files/skills/forkline-foreman/SKILL.md`, copied to `/opt/data/skills/` by an init container on every start |
| Receiver | `apps/hermes-5/files/receiver.py` (stdlib Python, sidecar), tests `apps/hermes-5/tests/test_receiver.py` |
| Grafana MCP | same pattern as `apps/hermes`: Kanidm service account `hermes-5-mcp` (token Secret `hermes-5-mcp-token`), `files/mcp_gateway_token.py` (byte-identical copy, guarded by `tests/test_render.py`) as init container + refresher sidecar, member of `mcp-gateway-agents` in `apps/mcp-gateway/values.yaml` |
| Secrets | ExternalSecrets (`templates/external-secrets.yaml`) |

### Vault entries (owner creates them; KV v2 mount `secret`)

```bash
export VAULT_ADDR=https://vault.internal.grigri.cloud
# Forkline staging PAT: name hermes-5-foreman, scopes runners:read runners:write repositories:read
# events:write, expiry <= 90 days (staging web app: Settings -> API Tokens). Clipboard, nothing shown:
wl-paste | tr -d '\n' | vault kv put secret/hermes-5/forkline-token token=-
# two random signing secrets, `whsec_` + base64 of 32 bytes (Forkline -> receiver, receiver -> Hermes):
printf 'whsec_%s' "$(openssl rand -base64 32)" | vault kv put secret/hermes-5/forkline-webhook secret=-
printf 'whsec_%s' "$(openssl rand -base64 32)" | vault kv put secret/hermes-5/forkline-hermes-route secret=-
# Telegram: a NEW bot from BotFather for this instance; user id(s) allowed to talk to it
read -rs BOT; printf %s "$BOT" | vault kv put secret/hermes-5/telegram bot-token=- allowed-users="<id>[,<id>]" home-channel="<id>"; unset BOT
```

| Vault path | Key | Read by (Secret) |
|---|---|---|
| `/hermes-5/forkline-token` | `token` | agent (`hermes-5-hermes-env`), keeper |
| `/hermes-5/forkline-webhook` | `secret` | receiver (`hermes-5-forkline-receiver`), keeper |
| `/hermes-5/forkline-hermes-route` | `secret` | agent and receiver |
| `/hermes-5/telegram` | `bot-token`, `allowed-users`, `home-channel` | agent (`TELEGRAM_*` env; Hermes reads them from the process environment, so nothing goes to `/opt/data/.env`) |

Until all four exist the ExternalSecrets cannot sync, the Secrets are missing and the pod stays in
`CreateContainerConfigError`; nothing is lost and it starts by itself once the entries exist. The
Grafana credential needs no Vault entry: Kaniop creates `hermes-5-mcp-token` from the
`KanidmServiceAccount`.

### After the first sync (owner)

1. Kanidm: members of `hermes-users` can open the dashboard (shared group, nothing new).
2. Inference provider: Hermes needs credentials for its model. Copy **only** `auth.json` from an
   existing instance as in "Copy Configuration from Existing Instance" above, and never `config.yaml`
   (see the config-overwrite recovery doc); set the model in the dashboard.
3. Send the bot one message from an allowed Telegram account.
4. Reconcile run (events are at least once; this catches a lost delivery). Hermes cron jobs live
   on the PVC, so this one is created by hand once:

   ```bash
   kubectl --context=grigri exec -n hermes-5 hermes-5-0 -c hermes-5 -- /opt/hermes/.venv/bin/hermes cron create \
     "every 30m" "Scheduled reconcile run of your forkline-foreman skill: read list_events from the stored cursor and handle what was missed. Answer [SILENT] unless a human is needed." \
     --skill forkline-foreman --deliver telegram --name forkline-reconcile
   ```

5. Checks: `kubectl --context=grigri get pod,externalsecret,httproute -n hermes-5`; routes `Accepted`;
   `kubectl --context=grigri logs -n hermes-5 hermes-5-0 -c receiver`; Grafana MCP connected in the
   agent log (`/reload-mcp` in Telegram after the first start if needed). The first Grafana call makes
   Grafana create a Viewer user for the new service account (`auth.jwt` auto sign-up).

### Creating the Forkline subscription

Prerequisites: the Forkline staging worker may call `hermes-5.internal.grigri.cloud` (callback
allowlist and egress, gitops #370) and the route answers. Check from the LAN:

```bash
curl -sk --resolve hermes-5.internal.grigri.cloud:443:192.168.193.13 -o /dev/null -w '%{http_code}\n' \
  -X POST https://hermes-5.internal.grigri.cloud/hooks/forkline     # 401: reaches the receiver, unsigned
```

Then enable the keeper (`app-template.controllers.hermes-5.containers.forkline-keeper.enabled: true`,
which also renders its ExternalSecret). It sends the subscribe request on start and renews it every
few hours (a token subscription lives at most 7 days), no LLM involved. Equivalent one-off call, with
the secrets read from Vault and never put on a command line:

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

`GET /v1/event-subscriptions` (same token) lists it. Rotating `forkline-webhook` needs a new
subscribe with the new secret; rotating `forkline-hermes-route` only a pod restart (Reloader does it).

### Design notes

- **Why a receiver in front of Hermes.** Forkline signs with Standard Webhooks (`webhook-*` headers)
  and verifies every new subscription with a challenge that must be echoed within 5 s. Hermes
  validates the same HMAC scheme under the Svix names (`svix-*`) but cannot echo a challenge, and
  its route filter reads `event_type`/`type` while Forkline bodies carry `name`. The receiver answers
  Forkline 2xx only after Hermes accepted the event, so a Hermes restart makes Forkline retry (30 s,
  2 min, 5 min, 10 min) instead of losing it.
- **Event data is untrusted.** The route's toolset is the `forkline` MCP server and `memory` only, no
  terminal, files or web, and the route prompt contains ids only (never `error_message`).
- **Only `/hooks/forkline` is unauthenticated.** Everything else on the host stays behind Envoy OIDC.
  No NetworkPolicy, like `hermes` to `hermes-4` (an LLM harness would normally get one, see
  `docs/conventions/deploying-new-apps.md` 2.7, but ingress isolation is off cluster-wide and the
  existing instances have none; revisit for all instances together).
- **Forkline token in the dashboard.** `${FORKLINE_TOKEN}` is expanded in memory when the config is
  loaded, so the dashboard's config view may show it to people who can log in (`hermes-users`).

## Common Pitfalls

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

- [ ] Kanidm users are members of `hermes-users` group (shared across all instances)
- [ ] DNS propagated for `hermes-N.internal.grigri.cloud`
- [ ] Route and `SecurityPolicy` `Accepted` (`kubectl get httproute,securitypolicy -n hermes-N`)
- [ ] Dashboard accessible at `https://hermes-N.internal.grigri.cloud`
- [ ] OIDC login works (Kanidm OAuth2 client registered)
- [ ] Inference provider configured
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
