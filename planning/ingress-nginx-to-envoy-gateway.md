# ingress-nginx to Envoy Gateway Migration

## Overview

Replace both ingress-nginx controllers (`nginx-internal`, `nginx-external`) with Envoy Gateway
(Gateway API: `GatewayClass`, `Gateway`, `HTTPRoute`/`TLSRoute`/`TCPRoute` and Envoy Gateway
policies), then decommission ingress-nginx and oauth2-proxy.

This also delivers the grigri (staging) platform part of the tenant's Envoy Gateway work for
Forkline Remote: experimental-channel Gateway API CRDs, a shared external Gateway with HTTPS
listeners plus a TLS passthrough listener, and the router 443 switch away from `192.168.193.4`.

**Status: Phases 0-6 executed (Phase 6 on 2026-11-10). ingress-nginx, ingress-nginx-external and
oauth2-proxy are gone; the owner leftovers are listed under Phase 6, Executed. See Execution Status.**

Strategy in one paragraph: run Envoy Gateway **side by side** on two new Cilium LB VIPs
(`.13` internal, `.14` external). Every app gets its internal and external routes and is verified
against the new VIPs **app by app**, while nginx keeps serving all real traffic. When every app is
done, traffic moves in **two single switches**, each verified and reversible in seconds:

1. **internal switch**: all internal names move to `.13` in one move (same DNS mechanism as
   today, see Phase 4);
2. **external switch**: one pfSense alias edit (`k8s_external_ingress`, `.4 -> .14`) plus the
   three DNS Resolver host overrides.
   nginx stays idle as the rollback path until both switches have soaked, then both controllers are
   removed together.

## Decisions

| #   | Topic                       | Decision                                                                                                                                                           |
| --- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| D1  | Strategy                    | Side by side. App by app: internal route, verify, external route, verify. After all apps: one internal switch, verify; then one external switch at pfSense, verify |
| D2  | VIPs and Forgejo SSH        | `.13` internal, `.14` external. Forgejo SSH (29518) as a `TCPRoute` on the external gateway, moving with the same pfSense alias                                    |
| D3  | Auth                        | Native Envoy Gateway OIDC against Kanidm + JWT authorization on `groups`; oauth2-proxy removed in Phase 6                                                          |
| D4  | Calypso runners             | TLS passthrough bridge of `*.app.staging.forkline.dev` to ingress-nginx-external until calypso emits HTTPRoutes (replaced 2026-11-10, see Phase 5 record)          |
| D5  | nginx-only behaviours       | Port and verify **all** of them (none dropped)                                                                                                                     |
| D6  | Internal DNS                | Same mechanism as today: external-dns publishes internal names to Cloudflare; the switch is one change that moves all records to `.13`                             |
| D7  | Cloudflare internal records | Keep them, pointing to `.13` (routes carry the external-dns annotation after the switch)                                                                           |
| D8  | Decommission timing         | Both controllers together at the end, after the external switch soaks                                                                                              |
| D9  | BGP ECMP                    | Not now: placement keeps proxies on `prusik`, one path per VIP as today                                                                                            |

## Execution Status

Work happens in a dedicated worktree (`git worktree add -b envoy-gateway <dir> origin/master`),
committed and pushed **directly to master** (`git push origin envoy-gateway:master`, after
`git pull --rebase origin master`). No PRs in this repo.

| Phase | State       | Notes                                                                                                                             |
| ----- | ----------- | --------------------------------------------------------------------------------------------------------------------------------- |
| 0     | done        | All steps done except step 7 (publish the listener contract to the calypso tenant): owner action, does not block Phase 1. Findings below. |
| 1     | done        | All steps done except step 6 (ZeroSSL, waits for the owner's EAB credentials) and P1.1 (optional pfSense). Gate 1 satisfied.     |
| 2     | done        | Pilots without auth and auth pilots (kanidm route, http-echo, esphome, navidrome, radarr external) live and verified without a browser; the Gate 2 owner items (interactive login, refusal for a person outside the group) stay open. Procedure: `docs/conventions/gateway-api-routes.md`. |
| 3     | done        | Every homelab Ingress host has an Envoy route on the matching gateway, tenant hosts included (calypso, isidoro). Tracking list and Gate 3 results in Phase 3. |
| 4     | done, Gate 4 running | Executed 2026-11-09 (Phase 4, Executed). Watch 3-7 days. P4.1 (pfSense) done, owner. |
| 5     | done, Gate 5 running | Executed 2026-11-10 (Phase 5, Executed). P5.1, P5.2 and P5.3 (pfSense) done, owner. Runner bridge swap done. Gate 5 watch running. |
| 6     | done        | Executed 2026-11-10 (Phase 6, Executed). Owner leftovers listed there (Vault orphan Ingress, Kanidm `spec.ingress`, namespaces, Vault metadata, `auth` DNS record). |

### Phase 1 progress (2026-11-09)

| Step | Commit                                                                                                             | Result                                                                                                                                                                                                           |
| ---- | ------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1    | `68de320f4` `envoy-gateway: Add Envoy Gateway controller and Gateway API CRDs`                                     | Controller and experimental CRDs live, Synced Healthy.                                                                                                                                                           |
| 2    | `205cb6710` + `94f45bd35` `envoy-gateway: Add internal and external gateways` / `Use one certificate per listener` | Both Gateways Accepted and Programmed on `.13` / `.14`, 7 Certificates Ready (all `letsencrypt-prod-dns`), 2 proxies per Gateway on `prusik`, `.13/32` and `.14/32` learned by pfSense.                          |
| 3    | `eef9c8613` `git: Add forgejo SSH TCPRoute on the external gateway`                                                | TCPRoute `git-forgejo-ssh` Accepted and ResolvedRefs; SSH through `.14` shows the same host keys as through nginx.                                                                                               |
| 4    | `2c0498a11` `envoy-gateway: Add monitoring`; `71d00f34e` `envoy-gateway: Add external tracing to the otel-collector`; `1ba494e72` `envoy-gateway: Add roll-test marker to the external proxy pod template` | ServiceMonitor `envoy-gateway` and PodMonitor `envoy-proxy` (5 targets up, `gateway` label), 3 upstream dashboards (v1.9.3) in folder `envoy-gateway`, PrometheusRule `envoy-gateway` (3 alerts, loaded, not firing), external tracing to Tempo (service `envoy-external`), Loki `traceID` derived field. Roll test: 0 failures (below). |
| 5    | `9bfc7a781` `external-dns: Add gateway-httproute and crd sources and forkline.io`                                  | Sources `service ingress gateway-httproute crd`, domain filters plus `forkline.io`. Pod 0 restarts, no RBAC or watch errors, every cycle "All records are already up to date"; `dig` before and after identical. |
| 6    | pending                                                                                                            | `cert-manager: Add ZeroSSL ClusterIssuer for forkline.io` waits for the owner's EAB credentials in Vault (can trail).                                                                                            |
| 7    | `874727b4a` `scripts: ...` + `9ad8e1404` `http-echo: Add HTTPRoutes on both gateways`                              | Both routes Accepted and ResolvedRefs, 200 over h2 on `.13` and `.14`, real client IP preserved; no DNS record moved. Gate 1 evidence below.                                                                     |
| 8    | `09d6fd1f8` `envoy-gateway: Add the runner passthrough bridge TLSRoute`                                            | TLSRoute `runners-bridge` (`tls-bridge-runners`, `*.app.staging.forkline.dev` -> `ingress-nginx-external-controller:443`) Accepted and ResolvedRefs, 1 attached route; ReferenceGrant in `ingress-nginx-external` (chart template). G11 below.                                                                  |
| 9    | `192d1d3ee` `envoy-gateway: Add internal isidoro listener`                                                         | Listener `https-isidoro-grigri-cloud` on `internal` Programmed, own Certificate Ready; `.13` serves `*.isidoro.grigri.cloud` over h2 for `idm-internal.isidoro.grigri.cloud`; no `OverlappingTLSConfig` on either Gateway. |

Steps 8 and 9 notes, G11 evidence (2026-11-09, from the workstation, runner host
`autonomous-runner-issue-603-09.app.staging.forkline.dev`, whose backend has no endpoints, so nginx
answers 503 on both paths):

- Bridge, `--resolve ...:443:192.168.193.14` vs `.4`: same certificate (`CN=*.app.staging.forkline.dev`,
  Let's Encrypt, sha256 `1F:98:04:6E:...:44:5F`, serial `0660DCF9...`), ALPN h2 and `HTTP/2 503` on both:
  TLS is terminated by nginx, not by Envoy.
- Wildcard depth: SNI `x.y.app.staging.forkline.dev` (two labels) **also passes through**: Envoy `.14`
  and nginx `.4` return the same "Kubernetes Ingress Controller Fake Certificate" (sha256
  `AE:95:5F:B6:...:3E:A3`), so the Gateway API wildcard matches several labels as documented.
- Coexistence with the HTTPS listeners on 443: SNI `foo.staging.forkline.dev` gets the Envoy
  `*.staging.forkline.dev` certificate, ALPN h2 (curl: `HTTP/2 404`, no route); apex
  `staging.forkline.dev` gets its own cert, h2; `http-echo.grigri.cloud` gets `*.grigri.cloud`, h2,
  `HTTP/2 200`. No passthrough leakage into the terminating listeners.
- Not covered: a runner with a live backend (none exists today), websocket upgrades and long
  streams through the bridge. The bridge hides the client address from nginx (no PROXY protocol).
- Isidoro: `openssl s_client -connect 192.168.193.13:443 -servername idm-internal.isidoro.grigri.cloud`
  returns `CN=*.isidoro.grigri.cloud` (SAN only that, Let's Encrypt, verification OK), ALPN h2;
  `curl` through `.13` gets `HTTP/2 404` (no route yet).

Steps 5 and 7 notes (2026-11-09):

- external-dns v0.23.0, chart 1.23.0: adding the two sources made the chart add `gateways`,
  `httproutes` and `namespaces` RBAC by itself. The `DNSEndpoint` CRD already existed. Policy stays
  `upsert-only`, annotation filter unchanged. After the sync the route-bearing cycle (routes created
  20:52:14, cycles 20:52:44 and 20:54:44) planned no change: the `http-echo.grigri.cloud` route
  (annotation `enabled` only, target `grigri.cloud` from the external Gateway) renders the record
  that already exists. `dig @1.1.1.1` on 4 internal (`.1`), 5 external and 2 forkline staging names is identical before and after; `http-echo.internal.grigri.cloud` still answers `.1`.
- app-template 5.3.0 renders `gateway.networking.k8s.io/v1` HTTPRoutes when the helm template gets
  `--api-versions gateway.networking.k8s.io/v1/HTTPRoute`; `scripts/deploy-dir.rh` now passes it.
  Live (Argo's own render) the routes are `v1` too.
- http-echo: `route.internal` (`internal` / `https-internal-grigri-cloud`, no annotation) and
  `route.external` (`external` / `https-grigri-cloud`, annotation `enabled`). Both Ingresses
  unchanged: nginx `.1` still 200, nginx `.4` still 302 to `auth.grigri.cloud` (oauth2-proxy), and
  the Envoy external route has no auth yet (Phase 2 SecurityPolicy).

Step 2 notes:

- **Left out: listener `https-runners-staging-forkline-dev`** (replaces `tls-bridge-runners` only
  once calypso emits HTTPRoutes). All other listeners of the contract are deployed (the internal
  `https-isidoro-grigri-cloud` came in step 9).
- One Certificate per listener (7). A first version shared one Certificate between two
  listeners (apex plus wildcard, `mintpsicologia.es` plus `www`): Envoy Gateway then sets
  `OverlappingTLSConfig` (HTTP/2 coalescing risk), so they were split. `https-grigri-cloud`
  keeps one Certificate with the four wildcard SANs.
- Gateway-wide `BackendTrafficPolicy` carries the timeouts (first a 60s request timeout, replaced
  on 2026-11-09 by idle timeouts, see "Phase 2 progress: timeouts and headers"): no `compressor`
  gateway-wide on purpose (per route, never on S3 hosts). `ClientTrafficPolicy`: ALPN, `http10`,
  `KeepUnchanged`, idle timeouts, TCP keepalive, HSTS, `Server` removed (the four extra security
  headers were removed again 2026-11-09); internal adds `xForwardedFor.numTrustedHops: 1`.
- JSON access log to stdout is on; `traceID` is filled since step 4 (external gateway only).
- Internal HPA uses `ContainerResource` metrics on the `envoy` container (the pod also runs the
  shutdown-manager sidecar, which has no requests).

Step 4 notes (monitoring, tracing, roll test; all verified 2026-11-09):

- **Scraping**: controller `Service envoy-gateway` port `metrics` (19001, `/metrics`) via
  ServiceMonitor; proxies have no Service for stats, so a PodMonitor scrapes container port
  `metrics` (19001, `/stats/prometheus`) and copies the owning-gateway pod label to a `gateway`
  label (`internal` / `external`). Both carry `release: monitoring`. 5 targets up.
- **Dashboards**: `envoy-proxy-global`, `envoy-clusters`, `envoy-gateway-global` from
  `charts/gateway-addons-helm/dashboards` at v1.9.3, as a `configMapGenerator` (sidecar label,
  folder `envoy-gateway`, ServerSideApply for size). Local edits: hardcoded datasource uid
  replaced by the `$datasource` variable, controller namespace default `envoy-gateway`. Bump them
  with the chart version.
- **Alerts** (`resources/prometheus-rules.yaml`, same thresholds, `for` and `severity` labels as
  `system/ingress-nginx-external/rules/alerts.yaml`): `IngressNginxExternalHighErrorRate` ->
  `EnvoyGatewayHighErrorRate`, `...CriticalErrorRate` -> `EnvoyGatewayCriticalErrorRate`,
  `...HighLatency` -> `EnvoyGatewayHighLatency` (p95 > 5000 ms, `cross-backups` excluded by
  cluster name `httproute/cross-backups/.*`). Envoy has no per-host metric: grouping is by
  `gateway` and `envoy_cluster_name` (`httproute/<ns>/<route>/rule/<n>`), from
  `envoy_cluster_upstream_rq_xx` and `envoy_cluster_upstream_rq_time_bucket`. Unmatched requests
  (404 no route) are not in these series. Covers both gateways (nginx-internal had no alerts).
- **Tracing**: external gateway only, like nginx (`nginx-internal` does not trace).
  `EnvoyProxy.spec.telemetry.tracing`: OpenTelemetry to
  `otel-collector-opentelemetry-collector.otel-collector:4317`, `serviceName: envoy-external`,
  `samplingRate: 100` (nginx `AlwaysOn`), tags `http.host` and `upstream.cluster`; a
  `ReferenceGrant` in `otel-collector` allows the cross-namespace backendRef. The collector
  treats `envoy-external` like `nginx-external` (tail sampling 100%, SERVER to CLIENT span kind).
  Loki gets a `traceID` derived field (the Envoy JSON key has a capital `ID`). Tempo needed no
  change. Evidence: a request with a `traceparent` through `.14` appears in Tempo as service
  `envoy-external`, root span `ingress`, parented to the incoming span id, with the same trace id
  in the access log line. Envoy exports spans for every request, including 404s.
- **Tracing does not roll pods** (dynamic xDS config). The roll test therefore rides on a no-op
  pod annotation `homelab.grigri.cloud/roll-test` on both EnvoyProxies (internal in `71d00f34e`,
  external in `1ba494e72`). It can go with the next real pod template change.
- **Roll test (Gate 1)**: ~10 req/s per VIP (3 parallel `curl` loops, 404 from Envoy, 2 s connect
  and 5 s total timeout) from the workstation, logged from before the first roll until 2 minutes
  after the last pod was replaced: **3241 requests to `.14`, 3236 to `.13`, 0 failures** (no code
  000, no timeouts, none during either roll). 4 probes took about 1 s (SYN retransmit) at two
  instants outside the roll windows, hitting both VIPs at the same time (client side). Timeline
  (UTC): internal 20:50:04-20:50:38, external 20:51:54-20:52:27; each roll: new pod created, Ready
  about 11 s later (`maxSurge: 1`, `maxUnavailable: 0`), old pod gets SIGTERM only then and exits
  about 11 s later (shutdown-manager `minDrainDuration` 10 s; no open connections to drain), next
  new pod follows. `terminationGracePeriodSeconds` 360, `--drain-time-s 60`. No tuning needed.
  Not covered: long-lived connections (websockets, big transfers) across a roll, which drain up to
  60 s and are then cut.

### Phase 2 progress: auth pilots (2026-11-09)

Pattern (recipe 1, procedure in `docs/conventions/gateway-api-routes.md` "Authentication"): one
`KanidmOAuth2Client` per app in its namespace (secret alias `client-secret`, no `ReferenceGrant`),
one `SecurityPolicy` per protected route, skip paths as separate same-host routes without a policy.
Every Ingress untouched; nginx `.1` / `.4` answers identical before and after each commit; every
route and policy Accepted; no proxy restart.

| App                                | Commit                                    | Result                                                                                                                                                                                                                                                                                                                       |
| ---------------------------------- | ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| kaniop (operator restart)          | `88ea9d945`                               | Kaniop enables `HTTPRoute` / `BackendTLSPolicy` support **only if the APIs exist at operator start** (`check_api_queryable_optional`); it started before the Gateway API CRDs, so `spec.gateway` would have been ignored. A pod annotation marker in `system/kaniop/values.yaml` restarts it (bump after CRD installs). Kanidm StatefulSet untouched. |
| kanidm (recipe 12)                 | `e02d10b8d`                               | `spec.gateway` on `external` / `https-grigri-cloud` (HTTPRoute `kanidm`, `v1`), `spec.backendTlsPolicy` emits `gateway.networking.k8s.io/v1` (hostname `idm.grigri.cloud`, `wellKnownCACertificates: System`, Service port `https`); raw `BackendTrafficPolicy` SourceIP consistent hash (nginx `upstream-hash-by $remote_addr`), merged with the gateway defaults. `spec.ingress` kept. 7 paths (UI, login, discovery, JWKS, CSS, authorize error) byte-identical on `.14` and `.4`; one client sticks to one replica through both proxies. |
| http-echo (external, headers)      | `467ba620c`                               | 302 to `/ui/oauth2` with `client_id=http-echo`, `redirect_uri=https://http-echo.grigri.cloud/oauth2/callback`, `scope=openid profile email groups`, S256 challenge, state; nonce and verifier cookies `Secure; HttpOnly`, path `/oauth2/callback`, 600 s. Forged id token cookie, forged HMAC, forged bearer, spoofed `X-Auth-Request-*`: all 302. `/oauth2/logout` clears the five cookies, 302 `/`. Wrong state / no cookies on the callback: 401. Groups: the three `k8s-oauth2-proxy` scope map groups (nginx had no `allowed_groups`). Internal route stays without auth (as nginx-internal). |
| esphome (internal)                 | `2f0d84fc0`                               | Route `esphome-internal` (`forceRename`), group `esphome-users` (exists in Kanidm: scope map accepted). Same probes on `.13`: 302 with `client_id=esphome`, forged/spoofed 302, logout clears cookies. No identity headers (nginx passed none). |
| navidrome (skip paths, Lua)        | `885e0d580`, `10bd7446f`                  | Four routes: `navidrome-{internal,external}` (policy, `X-Auth-Request-Preferred-Username` from `preferred_username`) and `navidrome-{internal,external}-subsonic` (`/rest`, `/share`, no policy, `X-Auth-Request-*` removed). Ten paths compared with nginx on both hosts: identical, except `/restx` now needs login (nginx's skip regex had no segment boundary). External `/api` answers 401 without redirect (`denyRedirect` on `:path`, as nginx's `api` Ingress without `auth-signin`). Spoofed `X-Auth-Request-Preferred-Username` on `/rest/ping.view`: Subsonic `missing parameter: 'u'`, same as nginx. Lua body rewrite (`EnvoyExtensionPolicy`, only uncompressed `text/html`, `Accept-Encoding` removed on the UI route) Accepted, not yet exercised on real HTML (needs a login). |
| radarr external (apiKey skip, Lua) | `8271a906f`, `4b56f4801`                  | Raw routes in `templates/httproute-external.yaml` (the internal ones untouched): protected catch-all and movie list (one policy, group `radarr-users`), `radarr-external-apikey` (`/api/v3/.*` + `queryParams apiKey .+`) and `radarr-external-apikey-movie-list` (`(?-i)/api/v3/movie`), no policy. **`queryParams` regex works.** 10 cases identical to nginx (wrong case `apikey`, empty value, `/api/v3?apiKey`, `/API/...` all 302; key present 401 from radarr). Lua: access log path gains `&excludeLocalCovers=true`, explicit `false` left alone. |

Findings:

- **EG regex route order**: regex routes sort by regex length, then query match count (EG
  `sort.go`). The first radarr version let `/API/v3/movie?apiKey=` skip auth through the longer
  `(?i)` skip regex; `(?-i)` fixed it (`4b56f4801`).
- **`claimToHeaders` appends, but `jwt_authn` first removes every configured claim header**
  (Envoy `sanitizeHeaders`), so a protected route overwrites spoofed values. Route-level header
  removal cannot be used there (it runs in the router, after `jwt_authn`).
- **Client secret and HMAC delivered**: a callback with the real state and a bogus code reaches
  Kanidm's `handle_oauth2_token_exchange` and fails on the code (`Failed to deserialise a valid
  JWE`), for all four clients on both gateways. The token exchange and JWKS go through cluster DNS
  to `idm.grigri.cloud` (today pfSense `.4`); JWKS fetch success 3, failure 1 (a startup race,
  `cluster ... is not configured`, retried).
- **#10075**: no Envoy restart on any proxy across 6 OIDC policy creations or updates. Each proxy
  logged `initial fetch timed out for ...tls.v3.Secret` twice at 21:26:51 (navidrome, policy
  became valid when the Kaniop Secret appeared 15 s earlier); the bogus-code check afterwards
  passed, so the secrets arrived. See Open Items.
- **Security headers differ from nginx** (not auth, Phase 1 platform): the nginx ConfigMaps put the
  four headers under `configuration-snippet`, which is not a valid ingress-nginx ConfigMap key, so
  nginx never sent them (`.4` sends only HSTS). Envoy's `lateResponseHeaders.set` now adds them on
  every app and **overrides the app's own values** (Kanidm `Referrer-Policy: origin` and
  `Permissions-Policy` replaced, `X-Frame-Options: DENY` added everywhere, which can break apps
  embedded in iframes). **Decided (D5, parity with nginx): dropped**, see "Phase 2 progress:
  timeouts and headers".
- **Kanidm replica restarts during a reindex** (pre-existing, not caused by the route):
  `kanidm-default-1` started a replication-triggered `System reindex` at 21:16:29, failed probes and
  was liveness-killed 6 times between 21:17 and 21:24:18 (Ready at 21:21:04, again killed at
  21:24:18, stable since); `kanidm-default-0` served throughout, no 5xx on the nginx path. Consumer reindexes run 10-28 times per hour per replica since at least 2026-11-08.
  The StatefulSet has no startupProbe and a 1 s probe timeout. Owner follow-up.
- Envoy logs the raw cookie value when it cannot decrypt a token cookie (`failed to decrypt
  token:`): treat proxy logs as sensitive.

Interactive login: **not done**. The agent browser (passless, RP `idm.grigri.cloud`) stopped at
"User Verification Required" (no PIN set, `require_uv`); not retried. Owner test in Gate 2.

### Phase 2 progress: pilots without auth (2026-11-09)

All routes are internal (`internal` / `https-internal-grigri-cloud`, no external-dns annotation),
every Ingress is untouched, every Argo app Synced Healthy, every route and policy Accepted and
ResolvedRefs, no `response_flags` other than `-` in the Envoy access log, client IP preserved
(`client_address` is the LAN address), external-dns planned no record change for these hosts. No
NetworkPolicy or CiliumNetworkPolicy exists in any of the six namespaces, so none was needed.

| App (style)                          | Commit      | Result                                                                                                                                                                                                                                                             |
| ------------------------------------ | ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| firecrawl (A, app-template `route:`) | `3ff1f435c` | `firecrawl.internal` 200 h2 on `.13`, same JSON body as `.1`; cert `*.internal.grigri.cloud` verifies, ALPN h2, HSTS and security headers, no `Server`.                                                                                                            |
| rsshub (kustomize, raw)              | `1b918d1d6` | Raw `HTTPRoute` in `resources/` (kustomize has no cluster capabilities, so no chart `route:`). `/`, `/healthz`, `/test/1` (1911 B XML) identical on `.13` and `.1`.                                                                                                |
| hubble (cilium, raw)                 | `671ec0200` | Raw `HTTPRoute` in `system/kube-system/resources/cilium/`, `hubble.ui.ingress` untouched. UI HTML (642 B) identical on `.13` and `.1`. gRPC-web streaming not exercised (see below).                                                                              |
| vault (operator CR, standalone)      | `83f440b77` | `HTTPRoute` + `BackendTLSPolicy` (`Secret vault-tls` `ca.crt`, hostname `vault.vault.svc.cluster.local`, port `api-port`); `spec.ingress` kept. `/v1/sys/health` 200 h2 through `.13` with the same body as `.1`, also without `-k`; `/v1/pki/iot/ca/pem` returns the `iot.grigri` CA on both; `/ui/` 200. Proxy config dump shows SNI, SAN match and the SDS CA `vault/vault-ca`. |
| unifi (self-signed backend)          | `1fe3f7726` | EG `Backend` (FQDN `unifi.unifi.svc.cluster.local:8443`, `insecureSkipVerify`) as backendRef. `/` 302 `/manage`, `/status` JSON `rc: ok` on `.13` and `.1`. Same trust as nginx.                                                                                  |
| radarr (Lua request case)            | `8de64d1dc` | Second `HTTPRoute` `radarr-movie-list` (path `RegularExpression (?i)/api/v3/movie`, wins over the catch-all `/`) + `EnvoyExtensionPolicy` with the Lua. Proof with the API key (header, never printed): no param 8129801 B / 0 local images = explicit `excludeLocalCovers=true`; explicit `false` 8367716 B / 4034 local images; identical on `.1`. `/API/V3/Movie` (case) filtered too, `/api/v3/movie/1` and `/api/v3/movies` 404 as on nginx, `?tmdbId=` passes through. |

Skipped on purpose: **`radarr.grigri.cloud` external route** (oauth2-proxy `auth-url`, `auth-snippet`
apiKey bypass, buffer 16k): not created here, done by the auth pilots below (`8271a906f`).

Findings:

- Lua works (`enableLua`), a second same-host HTTPRoute with a regex path overrides the catch-all
  `/`, and `(?i)` regexes work in route paths.
- `BackendTLSPolicy` accepts `kind: Secret` CA references (key `ca.crt`, same namespace); `sectionName`
  is the Service port name.
- Routes got `timeout: 60s` plus `idle_timeout: 3600s` and `upgrade_configs: websocket`. The 60 s
  **total** timeout cut a never-idle 50 KB/s download; the websocket question is settled in "Phase 2
  progress: timeouts and headers" (Radarr SignalR as test target).
- Hubble UI uses gRPC-web streaming on `/api`; the probe path 404s on nginx and Envoy alike, so the
  stream itself still needs a browser check before the switch.
- Procedure written: `docs/conventions/gateway-api-routes.md`; `helm.md` and
  `deploying-new-apps.md` now point to it instead of the nginx snippet guidance.

### Phase 2 progress: timeouts and headers (2026-11-09)

Settled before Phase 3 scales to ~90 routes. Commits `fe6fe1792` (timeouts), `79749296a` (headers).

**nginx inventory** (live `nginx.conf` of both controllers; the ConfigMaps set none of these):
`proxy_connect_timeout 5s`, `proxy_read_timeout` / `proxy_send_timeout 60s`, `client_header_timeout`
and `client_body_timeout 60s`, client `keepalive_timeout 75s` (`keepalive_requests 1000`,
`keepalive_time 1h`), upstream `keepalive 320`, `keepalive_timeout 60s`, `keepalive_requests 10000`,
`proxy_buffering off`, `proxy_request_buffering on`, `proxy_next_upstream error timeout` (3 tries),
websocket upgrade through `$connection_upgrade` on every location. Per-Ingress annotations (99
Ingresses): `proxy-read-timeout` 13 (300, 1800, 3600, 3601), `proxy-send-timeout` 13 (same set plus
600), `proxy-connect-timeout` 10 (10, 60, 300, 600, 3600), `proxy-buffering` 13, `proxy-request-buffering`
10 (all `off`), `proxy-body-size` 20; table of apps and the Envoy values in
`docs/conventions/gateway-api-routes.md` (Timeouts).

**Reproduction before the fix** (Radarr movie list 8129801 B, `curl --limit-rate 50k`, header API
key): nginx `.1` complete in 158.3 s; Envoy `.13` cut at 60.27 s with 3072000 B (h2 `INTERNAL_ERROR`),
caused by the route `timeout: 60s` (a total limit). A websocket (Radarr SignalR, 15 s pings) was **not**
cut by the route timeout: held 200.7 s and 200.7 s on `.13`, 150.9 s on `.1`; Envoy does not apply
the route timeout to upgraded streams. One earlier `.13` websocket closed at 121.6 s: a listener
modification by a parallel auth change (`listener_modified`, OIDC/JWT filters at 21:26:35) drained it
after the 60 s drain time; any listener-modifying sync cuts long connections (nginx keeps old workers).
A client that stops reading for 100 s: cut on both (nginx reset, Envoy EOF at about 2 MB).

**Fix** (policies in `system/envoy-gateway/resources/policies.yaml`, values in "Target Design"):
total limit off (`requestTimeout: 0s`), idle limits instead. Config dump confirms on both proxies:
route `timeout: 0s`, `idle_timeout: 60s`, HCM `stream_idle_timeout: 60s`, client idle 75 s,
cluster `connect_timeout: 5s`, upstream idle 60 s. Before this, EG set a route `idle_timeout` of
3600 s that overrode the listener value.

**After the fix:** the 8129801 B download completed in 158.5 s on `.13` (nginx 158.3 s); a websocket
held 160.5 s; a 40 s read stall resumed and completed on both `.13` and `.1`; a 100 s stall is cut
on both. Short requests unchanged (all seven pilots answer as before, unifi 302). Route override pattern proven on the
rsshub pilot with a temporary `StrategicMerge` BTP (`45b2fd050`, removed in `cf60dc878`): route kept
`timeout: 0s`, got `idle_timeout: 3600s` and `connect_timeout: 60s`, upstream idle stayed 60 s.
Not proven: a silent websocket or silent backend (no pilot can be made silent without a mutation),
slow-upload behaviour (Envoy streams request bodies, nginx buffers them).

**Headers (D5, parity):** nginx sends only `Strict-Transport-Security: max-age=31536000;
includeSubDomains`, set in its Lua header filter (replaces an app's value, https only, and only
when a certificate is configured for the host) and no `Server`. The four extra headers were removed
from the gateway policies; the `http` listener of each gateway has its own CTP so the redirect
carries no HSTS. Verified `.13`/`.14` vs `.1`/`.4` on http-echo, rsshub, vault (one HSTS line) and
Kanidm (its own `Referrer-Policy: origin` and `Permissions-Policy` pass through).

### Phase 0 findings (2026-11-09)

- `.13` and `.14` are free on the cluster side too.
- Internal switch coverage: 42 of 45 internal hosts move (annotation `external-dns.kubernetes.io/enabled=true`).
  Three use the `external-dns.alpha.kubernetes.io/enabled` key, which the external-dns filter
  ignores, so their Cloudflare records (`.1`) are never updated and will not move:
  `idm.staging.internal.forkline.dev` (calypso tenant `keycloak`), `vault.staging.internal.forkline.dev`
  (calypso tenant `calypso`), `idm-internal.isidoro.grigri.cloud` (isidoro tenant `isidoro-keycloak`). Owners
  must switch to the non-alpha key (or the records are edited by hand) before Phase 4 (done in the
  Phase 4 window through the tenant routes, see Phase 4, Executed).
- Records that must not move (Service-sourced): `ldaps.idm.internal` (.8), `mosquitto.internal`
  (.9), `mosquitto-tls.internal` (.10), `transcoder-rabbit.internal` (.3), `turn` (.5, CNAME),
  `*.app.staging.forkline.dev` (CNAME, from the nginx-external Service). No `DNSEndpoint` exists yet.
- Pods resolve via nodelocaldns/CoreDNS -> node resolv.conf -> pfSense: `idm`, `git`, `auth`,
  `grafana` = `.4` (override); `mcp` = public IP (NAT reflection); `*.internal` = `.1` (Cloudflare).
- External Secrets uses `https://vault.vault:8200` (unaffected). **cert-manager `iot` ClusterIssuer
  uses `https://vault.internal.grigri.cloud` on purpose** (Vault custom CA): the vault route must
  be verified before Phase 4. Other ingress-path consumers: kanidm backups and velero cross-backup
  rclone (`s3.internal`), velero `publicUrl`, unpackerr (`sonarr/radarr.internal`), self URLs and
  OAuth redirect origins.
- TLS secret consumers: only `kanidm/idm-external-tls-certificate` (SANs `idm.grigri.cloud`,
  `ldaps.idm.internal.grigri.cloud`), mounted by the kanidm pods, owned by the kaniop-generated
  Ingress: needs an explicit `Certificate` before Phase 6.
- Fourth Ingress source: the **isidoro tenant** (third-party owner) owns `isidoro`
  (external) and `isidoro-keycloak` (internal + external, operator-generated). The calypso tenant owns
  calypso (5 + vault), keycloak (2), gitlab. These need routes from their tenants before the
  corresponding switch: only the runner wildcard was bridged (until 2026-11-10), so a host without a
  route 404s on `.14` after P5.1. Full analysis: [Tenant apps on grigri](#tenant-apps-on-grigri-calypso-isidoro).
- The alpha key is not limited to the three internal hosts: **every tenant Ingress** (external
  ones included) uses `external-dns.alpha.kubernetes.io/*`, so their records are frozen. The
  external ones are CNAMEs to the apex and need no move; `idm.isidoro.grigri.cloud` is the one
  external tenant record that is an **A to `.4`** and must be moved by the route annotation at P5.

#### Envoy Gateway and Gateway API (researched 2026-11-09, read-only)

| Topic                  | Result                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Envoy Gateway version  | **v1.9.3** (2026-10-26, supported until 2027-02-14, tested on k8s 1.33-1.36; live is 1.35.8). v1.10.0 (2026-11-06) is too new                                                                                                                                                                                                                                                                                                                                 |
| Envoy image            | v1.9.3 defaults to `distroless-v1.39.5`, which still trusts the compromised eMudhra CAs. Pin `docker.io/envoyproxy/envoy:distroless-v1.39.6` (`global.images.envoyProxy.image`, and `envoyDeployment.container.image` on each EnvoyProxy, which replaces)                                                                                                                                                                                                     |
| Gateway API            | v1.6.1 bundled. TCPRoute, UDPRoute GA in 1.6, TLSRoute standard since 1.5                                                                                                                                                                                                                                                                                                                                                                                     |
| CRD install            | `oci://docker.io/envoyproxy/gateway-crds-helm` (`crds.gatewayAPI.enabled`, `.channel: experimental`, `crds.envoyGateway.enabled`) plus `gateway-helm` with `crds.enabled: false`. CRDs are in `templates/`, so no `includeCRDs`                                                                                                                                                                                                                               |
| CRD channel            | Experimental kept: standard would be enough for `v1` TCPRoute/TLSRoute, but experimental also serves `v1alpha2` (needed by calypso and the Forkline Remote relay)                                                                                                                                                                                                                                                                                             |
| Safe-upgrades policy   | The main chart's `ValidatingAdmissionPolicy` (`failurePolicy: Fail` on all CRD writes) goes away with `crds.enabled: false`                                                                                                                                                                                                                                                                                                                                   |
| ServerSideApply        | Required: `envoyproxies` 649 KB, `securitypolicies` 275 KB, `httproutes` 299 KB (experimental) exceed the 262144-byte last-applied limit. Same as `system/tempo/kustomization.yaml:36`. Upstream's Argo guide uses it too                                                                                                                                                                                                                                     |
| Chart values           | `config.envoyGateway.extensionApis.enableBackend` and `enableLua` (Lua is off by default since v1.9.0). `topologyInjector.enabled` defaults true (turn off). No ServiceMonitor in the chart (metrics on controller Service port 19001)                                                                                                                                                                                                                        |
| Argo CD 3.6.1 health   | Built in for Gateway, GatewayClass, HTTPRoute, GRPCRoute, TLSRoute, BackendTLSPolicy, ListenerSet and the Envoy Backend, BackendTrafficPolicy, ClientTrafficPolicy, EnvoyExtensionPolicy, EnvoyPatchPolicy, SecurityPolicy. **None** for TCPRoute, UDPRoute, ReferenceGrant, EnvoyProxy, HTTPRouteFilter (they show Healthy without a check; fine)                                                                                                            |
| publish-status-address | Confirmed on the forkline chart: `controller.publishService.enabled: false` plus `extraArgs.publish-status-address=192.168.193.13` renders `--publish-status-address`. The two flags are mutually exclusive (controller exits if both are set); `--update-status` must stay true; the leader syncs status every 60s, so expect about 1 minute after a rollout; `--update-status-on-shutdown` only clears status with a single pod                             |
| app-template `route:`  | Supports HTTPRoute, GRPCRoute, TCPRoute, TLSRoute, UDPRoute, several routes per release, `tpl` in hostnames. It picks `v1` only if `gateway.networking.k8s.io/v1/HTTPRoute` is in `Capabilities.APIVersions`: local renders need `--api-versions gateway.networking.k8s.io/v1/HTTPRoute` (`scripts/deploy-dir.rh:26-31` passes only the Ingress one); Argo's discovery is expected to give `v1` (unchecked). A `RequestRedirect` rule cannot have backendRefs |

Native route support per component (B group); everything else is a raw `HTTPRoute` template:

| Component                              | Native key                                                                                       | Gotcha                                                                                                                                                                                                                                                                                                                    |
| -------------------------------------- | ------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| argo-cd 10.17.0                        | `server.httproute.*`                                                                             | Shared hostnames: native for `argocd.internal`, raw route for the external `/api/webhook` on `argocd-server:80` (`server.insecure` is set)                                                                                                                                                                                |
| forgejo 17.3.2                         | `httpRoute.*`, `tcpRoute.*` (creates `<fullname>-ssh`, `v1alpha2`)                               | `httpRoute.matches.timeouts` renders invalid: do not use it, set timeouts in Envoy policies. Values sit under `forgejo:`                                                                                                                                                                                                  |
| minio 5.4.0                            | none (raw)                                                                                       | Disable chart `ingress` and `consoleIngress`                                                                                                                                                                                                                                                                              |
| kube-prometheus-stack 92.22.0, grafana | `prometheus.route.main`, `alertmanager.route.main`, `grafana.route.main`                         | Disable the matching `ingress` blocks; grafana is external today                                                                                                                                                                                                                                                          |
| loki 20.4.1, prometheus-long-term      | raw                                                                                              | Replace both raw Ingresses; ports are named `http-metrics` and `http-web`                                                                                                                                                                                                                                                 |
| oauth2-proxy 10.7.2                    | `gatewayApi.*`                                                                                   | Single `gatewayRef`; set `rules[].matches` to `PathPrefix /oauth2` (default is `/`). Removed in Phase 6 anyway                                                                                                                                                                                                            |
| ollama 1.95.0                          | `httpRoute.*`                                                                                    | No `annotations` key; `hostnames` defaults to `ollama.local`, always override                                                                                                                                                                                                                                             |
| open-webui 17.5.0                      | `route.*`                                                                                        | `httpsRedirect` adds a second route defaulting to `sectionName: http`                                                                                                                                                                                                                                                     |
| bitnami wordpress 34.2.6               | `wordpress.httpRoute.*` (internal host)                                                          | `parentRefs` defaults to a Gateway named `gateway`: always set. Pulling from `charts.bitnami.com` fails (pre-existing); OCI `registry-1.docker.io/bitnamicharts/wordpress` works. External and www redirect stay raw                                                                                                      |
| cilium 1.20.4 (hubble UI)              | none (raw)                                                                                       | Set `hubble.ui.ingress.enabled: false`                                                                                                                                                                                                                                                                                    |
| Kaniop Kanidm CR 0.21.1                | `spec.gateway.*` (HTTPRoute `kanidm`, optional `backendTlsPolicy`), coexists with `spec.ingress` | Default backend port 8443 hard-coded; no BackendTrafficPolicy/ClientTrafficPolicy, so the source-IP hash is a separate raw CR. Before removing `spec.ingress`: set `spec.tlsSecretName: idm-external-tls-certificate` and add an explicit `Certificate` (keeps the `ldaps.idm.internal` SAN), else the pods fail to start |
| Vault operator CR 1.24.1               | none (`spec.ingress` only)                                                                       | Remove `spec.ingress`, add raw HTTPRoute and `BackendTLSPolicy`. The operator has no delete path: removing `spec.ingress` **leaves an orphan Ingress** that Argo will not prune                                                                                                                                           |

Backend Service and port per host (confirmed against live Ingresses and Services):

| Host                                                         | Service : port                                                                                   |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------ |
| `argocd.internal`, `argocd.grigri.cloud` `/api/webhook`      | `argocd/argocd-server` : 80                                                                      |
| `git.grigri.cloud`                                           | `git/git-forgejo-http` : 3000 (`http`); SSH `git-forgejo-ssh` : 22                               |
| `s3` / `mc-s3` internal                                      | `minio/minio` : 9000, `minio-console` : 9001                                                     |
| `s3` / `mc-s3` external                                      | `s3-public/s3-public-minio` : 9000, `s3-public-minio-console` : 9001                             |
| `cross-backups` / `mc-cross-backups`                         | `cross-backups/cross-backups-minio` : 9000, `cross-backups-minio-console` : 9001                 |
| `prometheus.internal`, `alertmanager.internal`               | `monitoring/monitoring-kube-prometheus-prometheus` : 9090, `...-alertmanager` : 9093             |
| `prometheus-long-term.internal`                              | `monitoring/prometheus-long-term` : 9090                                                         |
| `grafana.grigri.cloud`                                       | `monitoring/monitoring-grafana` : 80                                                             |
| `loki.internal`                                              | `loki/loki` : 3100 (`http-metrics`)                                                              |
| `auth.grigri.cloud` `/oauth2`                                | `oauth2-proxy/oauth2-proxy` : 80                                                                 |
| `ollama.internal`                                            | `ollama/ollama` : 11434                                                                          |
| `open-webui.grigri.cloud`                                    | `open-webui/open-webui` : 80                                                                     |
| `mintpsicologia.internal`, `mintpsicologia.es`, `www.` (301) | `mintpsicologia/mintpsicologia-wordpress` : 80 (www: `RequestRedirect` route, no backend)        |
| `hubble.internal`                                            | `kube-system/hubble-ui` : 80                                                                     |
| `idm.grigri.cloud`                                           | `kanidm/kanidm` : 8443 (`https`, headless, backend TLS required; ldaps 3636 on the same Service) |
| `vault.internal`                                             | `vault/vault` : 8200 (`api-port`), TLS backend (hostname = in-cluster FQDN)                      |

Auth, Kanidm and external-dns results (applied in recipe 1 and the Target Design below):

| Topic                | Result                                                                                                                                                                                                                                                                                                         |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| PKCE                 | No field; Envoy always sends S256 (verifier cookie `CodeVerifier-<suffix>`), Kanidm accepts it: no PKCE opt-out anywhere. Token auth is `client_secret_basic`                                                                                                                                                  |
| OIDC discovery       | Runs on every translation, no cache between rounds. A failure marks the policy not accepted and routes return 500 until a later reconcile; the last-good fallback arrives in v1.10. Set `provider.authorizationEndpoint` and `tokenEndpoint` explicitly: discovery is skipped                                  |
| Kanidm URLs          | Issuer `https://idm.grigri.cloud/oauth2/openid/<client>`, JWKS `.../<client>/public_key.jwk`, authorize `https://idm.grigri.cloud/ui/oauth2`, token `https://idm.grigri.cloud/oauth2/token`, ID tokens ES256, no `end_session_endpoint` (Kanidm 1.11.2, Kaniop 0.21.1)                                         |
| Groups claim         | Scope `groups` emits UUIDs and SPNs (`name@idm.grigri.cloud`) in one flat `groups` array; `groups_spn` emits SPNs only. Authorization rules match the SPN values                                                                                                                                               |
| ID token from cookie | The oauth2 filter runs before jwt_authn and decrypts the cookies. Set `oidc.cookieNames.idToken: <fixed>` and `jwt.providers[].extractFrom.cookies: [<fixed>]` (default name has a random suffix)                                                                                                              |
| Client secret        | EG wants key `client-secret`; Kaniop's secret has `CLIENT_ID`/`CLIENT_SECRET`: use `secretKeyAliases.clientSecret: [client-secret]`. Cross-namespace needs a `ReferenceGrant` from `SecurityPolicy` (group `gateway.envoyproxy.io`)                                                                            |
| `claimToHeaders`     | Array claims are not supported. If a groups header is needed, `claimMap[].joinStrategy: csv` on the Kaniop client makes a string claim                                                                                                                                                                         |
| directResponse       | `directResponse.header.set`/`add` work (`Location` included); `remove` is ignored                                                                                                                                                                                                                              |
| queryParams regex    | `RegularExpression` supported (full match), maps to Envoy `safe_regex`                                                                                                                                                                                                                                         |
| BackendTrafficPolicy | `compression` is deprecated: use `compressor: [{type: Brotli}, {type: Gzip}]` (mutually exclusive with `compression`). `timeout.http.requestTimeout: 0s` works; a route's own `timeouts.request` wins. Local rate limit has no burst field (bucket = `requests`)                                               |
| external-dns v0.23.0 | `--annotation-filter` applies to routes. `target` is read only from Gateways/ListenerSets, never routes. Default target is Gateway `status.addresses` (`.13`/`.14`, from the LB Service). Chart RBAC follows `sources`. Do not add `gateway-tcproute` (reads `v1alpha2`; forgejo SSH shares the `git.` record) |
| cert-manager 1.21.3  | Nothing needed: explicit Certificates in `envoy-gateway` issued by `letsencrypt-prod-dns`, same-namespace `certificateRefs` need no `ReferenceGrant`                                                                                                                                                           |

## Autonomy Scope (agreed with the owner 2026-11-09)

**Autonomous, no check-backs** (no real traffic moves; nginx keeps serving `.1`/`.4`):

- Phase 0 read-only work; docs and plan updates committed and pushed.
- Phase 1 additive platform commits, one at a time, each followed by Argo `Synced Healthy` and the
  step's checks before the next.
- Phases 2-3: internal routes (no DNS annotation) and external routes (same CNAME annotations as
  today) app by app, with policies, Lua, Kaniop OAuth2 client changes in git; verify against
  `.13`/`.14`.
- Rollback of my own push: revert commit and push immediately, then report.
- Stop and alert the owner when: Argo stays Degraded after a revert, an existing app's error rate
  moves on nginx, an alert fires that could be ours, or a CRD conflicts.

**Autonomous since 2026-11-09 (the owner changed the rule):** changes to the `grigri.cloud`
environment of the two tenants (calypso, isidoro), and for the calypso tenant only placeholders in
the other environment where its promotion rule requires. Record: [Tenant apps on grigri](#tenant-apps-on-grigri-calypso-isidoro).

**Needs the owner's explicit yes, each time:** any communication to the tenants or any change to the
calypso application itself or anything else outside those tenant environments; the manual delete of
the orphan Ingress the Vault operator leaves behind after `spec.ingress` is removed (it has no
delete path); the Phase 5 external switch; Phase 6 decommission; anything outside this plan. The
Phase 4 internal switch was approved and run unattended on 2026-11-09 (executed, verified and
rolled back autonomously if needed).

**Owner only:** pfSense edits (P4.1, P5.x, P6.x). The agent prepares exact steps and verifies
read-only before and after.

**Rules from `AGENTS.md`:** commit first, then push; never `kubectl apply/patch/delete/edit`,
never `helm install/upgrade`; read-only `kubectl --context=grigri`; no attribution lines in
commits; public repo hygiene. Reports: one hand-back per phase, or when stopped.

## Context & Current State

Facts gathered 2026-11-09 from this repo, a read-only look at the live cluster, a read-only look
at pfSense (`pfsense.grigri`, 2.8.1) and the calypso tenant manifests.

### Controllers

|                      | internal                                                                     | external                                                                                                                                                               |
| -------------------- | ---------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Argo app / namespace | `system/ingress-nginx` / `ingress-nginx`                                     | `system/ingress-nginx-external` / `ingress-nginx-external`                                                                                                             |
| Chart                | forkline `ingress-nginx` 2026.11.6 (OCI)                                     | same                                                                                                                                                                   |
| IngressClass         | `nginx-internal` (default)                                                   | `nginx-external`                                                                                                                                                       |
| LB VIP               | `192.168.193.1`, `externalTrafficPolicy: Local`                              | `192.168.193.4`, `Local`                                                                                                                                               |
| Replicas             | HPA 2-11                                                                     | 2                                                                                                                                                                      |
| Placement            | preferred `prusik` (100) and amd64 (50), spread `maxSkew: 4`, no tolerations | same                                                                                                                                                                   |
| Forwarded headers    | `use-forwarded-headers: true`                                                | `false` (real client IP via `Local`)                                                                                                                                   |
| Extras               |                                                                              | OTel tracing (`service.name=nginx-external`), `limit-req-status-code: 429`, trace ids in access log, external-dns wildcard `*.app.staging.forkline.dev` on its Service |

Shared controller config: snippets allowed (`annotations-risk-level: Critical`), brotli, HSTS
(the `configuration-snippet` security headers are an invalid ConfigMap key and never took effect),
`proxy_cache_path` zone `static-cache` (kroki), TCP map `29518 -> git/git-forgejo-ssh:22` on both.

### Cluster network

- 3 nodes: `prusik` (control plane), `grigri`, `k8s-amd64-1` (tainted `dedicated=ci:NoSchedule`,
  CI only).
- Cilium 1.20.4, kube-proxy replacement, BGP v2 (cluster ASN 64513, pfSense `192.168.192.1` ASN
  64512), pool `default` = `192.168.193.0/24`, every LB Service advertised unless labelled
  `cilium.io/bgp-skip`. Cilium's own Gateway API and ingress controller are **off** (no conflict).
- VIPs in use: .1 nginx-int, .2 unifi, .3 transcoder-rabbit, .4 nginx-ext, .5 coturn,
  .7 qbittorrent, .8 kanidm-ldaps, .9 mosquitto, .10 mosquitto-tls. pfSense aliases also name
  .6 (`k8s_deluge`) and .11 (`k8s_pt`), both unadvertised. **.12-.15 appear nowhere** in pfSense
  config or BGP.

### DNS: how names resolve today

| Names                                                                                                             | Resolved by                                                                                                                       | Answer            | Moved by                      |
| ----------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- | ----------------- | ----------------------------- |
| `*.internal.grigri.cloud`, `*.staging.internal.forkline.dev`                                                      | Cloudflare (public A records written by external-dns from the Ingress status); pfSense unbound just recurses, no rebind filtering | `192.168.193.1`   | the internal switch (Phase 4) |
| external names on the override list (idm, git, argocd, grafana, auth, ... 28 + forkline staging + mintpsicologia) | pfSense unbound host overrides (LAN and cluster pods)                                                                             | `192.168.193.4`   | pfSense P5.2                  |
| external names, from the internet                                                                                 | Cloudflare CNAME to `grigri.cloud` / `ddns.staging.forkline.dev` -> public IP -> pfSense NAT                                      | public IP -> `.4` | pfSense P5.1                  |
| external names not on the override list (mcp, photos, requests, ...) from LAN                                     | Cloudflare -> public IP -> NAT reflection                                                                                         | `.4`              | pfSense P5.1                  |
| `k8s.grigri` (`*.k8s.grigri`)                                                                                     | unbound custom option (redirect zone)                                                                                             | `.1`              | pfSense P4.1 (done, `.13`)    |

external-dns: Cloudflare, `sources: [service, ingress]`, `policy: upsert-only`, annotation filter
`external-dns.kubernetes.io/enabled=true`. Internal Ingresses carry no `target`, so the record is
the Ingress status address, which ingress-nginx sets from its LB Service (`.1`). The `DNSEndpoint`
CRD is already installed.

### pfSense (read-only inventory, 2026-11-09)

Not in git today; Phase 0 writes it to `docs/network/pfsense.md`.

- **WAN** `pppoe0`, single public IPv4, no WAN VIPs. No HAProxy or other proxy package: public
  ports are plain pf port forwards. NAT reflection on globally (pure NAT + NAT proxy helper).
- **Port forwards touching the cluster:**

| NAT rule                 | Ports (alias)                               | Target (alias)                           | Notes                                                                                                   |
| ------------------------ | ------------------------------------------- | ---------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| grigri port redirect tcp | `external_ingress_tcp` = 80, 443, **29518** | `k8s_external_ingress` = `192.168.193.4` | the only ingress rule; WAN pass rule auto-associated; rdr also on every LAN-side interface (reflection) |
| TURN tcp/udp             | `turn_tcp`/`turn_udp`                       | `k8s_turn` = .5                          | coturn, untouched                                                                                       |
| qbittorrent              | `qbittorrent_tcp` = 50413                   | `k8s_qbittorrent` = .7                   | untouched                                                                                               |

- **Mosquitto (.9/.10) is not public.** No WAN NAT or pass rule; only reachable from LAN-side
  interfaces. It has its own VIPs and is not on the ingress path: this migration does not touch
  it.
- **No bandwidth limiter on `.4`.** `docs/conventions/bandwidth-protection.md` describes one as a
  recommendation; the only limiters configured are the guest Wi-Fi ones.
- **DNS Resolver (unbound) overrides:**

| Override                   | IP  | Aliases                                                                                                                                                                                                                                                              |
| -------------------------- | --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `freshrss.grigri.cloud`    | .4  | 28 names: api.m.rajoy, m.rajoy, gitea, navidrome, wallabag, argocd, bazarr, jackett, sonarr, radarr, accounts, nextcloud, qbittorrent, jellyfin, idm, auth-kanidm, grafana, antdroid, auth, appdaemon, dawarich, atuin, git, gitlab, hass, isidoro, searxng, readest |
| `app.staging.forkline.dev` | .4  | auth, idm, api, mcp-fixture `.staging.forkline.dev`                                                                                                                                                                                                                               |
| `mintpsicologia.es`        | .4  | www                                                                                                                                                                                                                                                                  |
| `turn.grigri.cloud`        | .5  |                                                                                                                                                                                                                                                                      |
| `unifi-controller.grigri`  | .2  | unifi.grigri                                                                                                                                                                                                                                                         |
| custom options             | .1  | `local-zone: "k8s.grigri" redirect` + `local-data: "k8s.grigri A 192.168.193.1"`                                                                                                                                                                                     |

- **FRR/BGP:** route-map `allow-all` in/out, `next-hop-self`, `allowas-in` on neighbors
  `grigri` (.2) and `prusik` (.3). Neighbor `k8s-amd64-1` (.11) is Established without a
  route-map, so it exchanges no prefixes; harmless here because that node never runs a proxy. No
  `maximum-paths`. Every ingress VIP is learned from `prusik` today.
- Live states: 48 to `.4:443`, 0 to `.4:29518`, 0 to `.1`, 6 to `.9:1883`.

### Gateway API state

No Gateway API CRDs, no Envoy Gateway. cert-manager 1.21.3 without Gateway API support.

### Ingress inventory

98-99 Ingresses live (53-54 external, 45 internal; runner Ingresses come and go).

- **This repo:** 85 (43 ext, 42 int).
- **calypso tenant**, 10 incl. one runtime runner (9 static; per-app
  analysis in the tenant section below):

| Ingress                                     | Class | Host                                                      | Notable                                                                                                                                                                                                       |
| ------------------------------------------- | ----- | --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| calypso                                     | ext   | `app.staging.forkline.dev` `/`                            | oauth2-proxy auth (in-cluster), CSP snippet                                                                                                                                                                   |
| calypso-api                                 | ext   | `app.staging.forkline.dev` `/api`, `/webhooks`, `/public` | auth with `auth-snippet` skips, body 6m                                                                                                                                                                       |
| calypso-external-api                        | ext   | `api.staging.forkline.dev` `/v1(/\|$)(.*)`                | regex rewrite to `/public-api/v1/$2`, `limit-rps 20` x5 burst                                                                                                                                                 |
| calypso-landing-page                        | ext   | `staging.forkline.dev`                                    | auth, CSP snippet                                                                                                                                                                                             |
| oauth2-proxy                                | ext   | `app.staging.forkline.dev/oauth2`                         |                                                                                                                                                                                                               |
| keycloak-ingress                            | ext   | `idm.staging.forkline.dev`                                | backend HTTPS                                                                                                                                                                                                 |
| gitlab-webservice-default                   | ext   | `gitlab.grigri.cloud`                                     | 35G, 3600s, buffering off                                                                                                                                                                                     |
| vault                                       | int   | `vault.staging.internal.forkline.dev`                     | backend HTTPS                                                                                                                                                                                                 |
| keycloak-admin-ingress                      | int   | `idm.staging.internal.forkline.dev`                       | backend HTTPS                                                                                                                                                                                                 |
| **runners** (created by calypso at runtime) | ext   | `<runner>.app.staging.forkline.dev`                       | nginx `auth-url` to calypso-auth-proxy `?runner_id=`, Authorization passthrough, 3600s, buffering off; wildcard cert `calypso-runners/runners-subdomain`; DNS from the wildcard on the nginx-external Service |

- **isidoro tenant** (third party), 3: `isidoro` (ext), `isidoro-keycloak`
  `keycloak-ingress` (ext, operator-generated) and `keycloak-admin-ingress` (int). The
  `mcp-gateway` namespaces are this repo (`apps/mcp-gateway`, `apps/mcp-gateway-admin`).

The calypso control plane built runner Ingresses with nginx-only auth annotations at the time, and
its RBAC only granted `ingresses`: no HTTPRoute support existed (hence the D4 bridge).

Annotation load (live, all sources):

| Feature                                                                           | Count | Envoy Gateway equivalent                       | Difficulty |
| --------------------------------------------------------------------------------- | ----- | ---------------------------------------------- | ---------- |
| `auth-url` / `auth-signin` (oauth2-proxy, per-app `allowed_groups`)               | 24    | `SecurityPolicy` OIDC + JWT authorization      | high       |
| `auth-snippet` bypasses (navidrome `/rest\|/share`, radarr `apiKey`, calypso-api) | 4     | extra route rule without the policy            | medium     |
| `auth-response-headers`                                                           | 9     | `SecurityPolicy` `claimToHeaders`              | medium     |
| `proxy-buffer-size`                                                               | 28    | none needed (Envoy header limits are larger)   | none       |
| `proxy-body-size`                                                                 | 20    | none needed (Envoy has no default body limit)  | none       |
| proxy timeouts                                                                    | 14    | `BackendTrafficPolicy` / route `timeouts`      | low        |
| `proxy-buffering off`                                                             | 14    | none needed (Envoy streams)                    | none       |
| `backend-protocol: HTTPS`                                                         | 8     | `BackendTLSPolicy` or EG `Backend` with TLS    | medium     |
| `rewrite-target` (regex)                                                          | 3     | `URLRewrite` / `HTTPRouteFilter` regex         | medium     |
| `configuration-snippet`                                                           | 16    | case by case (snippet table)                   | high       |
| `server-snippet`                                                                  | 9     | case by case (snippet table)                   | high       |
| `upstream-hash-by $remote_addr` (kanidm)                                          | 1     | `BackendTrafficPolicy` ConsistentHash SourceIP | low        |
| `permanent-redirect` (www.mintpsicologia.es)                                      | 1     | `RequestRedirect` 301                          | low        |
| `limit-rps` (calypso-external-api)                                                | 1     | `BackendTrafficPolicy` local rate limit        | low        |
| `whitelist-source-range`, GRPC, websocket annotations                             | 0     |                                                |            |

How Ingresses are defined in this repo (decides how routes get written):

- **A. app-template 5.3.0 `ingress:` block** (~40 apps): app-template already supports `route:`
  (HTTPRoute). Mechanical switch per app.
- **B. upstream chart values**: argocd, forgejo, minio, s3-public, cross-backups, monitoring
  (prometheus, alertmanager, grafana), oauth2-proxy, ollama, open-webui, mintpsicologia
  (wordpress), hubble UI, kanidm (Kaniop CR), vault (operator CR). Use the chart's own route
  support where it exists, else disable its ingress and add a raw `HTTPRoute` template.
- **C. raw `Ingress` manifests**: mcp-gateway, mintpsicologia external, tanque (2), nextcloud,
  rsshub, searxng, argocd webhook, loki, prometheus-long-term. Rewrite as raw `HTTPRoute`.

### Things that pin nginx today (break silently if missed)

- `apps/hermes/values.yaml:158` hostAliases `mcp.grigri.cloud -> 192.168.193.14` (moved from `.4`
  at P5.2), plus tests asserting `.14`: `apps/hermes/tests/test_hostaliases_mcp_dns.py`,
  `test_render_enable.py`. P6.2 still removes them (delete or update the first test and the `.14`
  asserts in the second).
- NetworkPolicies admitting the nginx namespaces: `apps/mcp-gateway/templates/ciliumnetworkpolicy.yaml:65-72`,
  `apps/mcp-gateway-admin/templates/ciliumnetworkpolicy.yaml` (moved from `networkpolicy.yaml` by work in progress on 2026-11-09), `test/mcp-gateway/jobs/*.yaml`.
  **Update 2026-11-09 (later):** `networkIsolation: true` is now committed in both apps, so these
  CNPs are live or about to be: `mcp-gateway` admits port 3000 only from the `ingress-nginx-external`
  controller pods (`apps/mcp-gateway/templates/ciliumnetworkpolicy.yaml:65-75`) and `mcp-gateway-admin`
  only from the `ingress-nginx` controller pods (`apps/mcp-gateway-admin/templates/ciliumnetworkpolicy.yaml:66-77`).
  **Their Phase 3 step must add the Envoy proxy pods before their routes can work** (503 `UF`
  otherwise): `io.kubernetes.pod.namespace: envoy-gateway`, `app.kubernetes.io/name: envoy`,
  `gateway.envoyproxy.io/owning-gateway-name: <gw>` (`external` for mcp-gateway, `internal` for
  the admin). `apps/grafana-mcp/templates/ciliumnetworkpolicy.yaml` (also `networkIsolation: true`)
  does not pin nginx: it admits port 8000 only from the `agentgateway-standalone` pod of
  `mcp-gateway`, so it needs no change. (Not edited here: another session owns these CNPs.)
  **Earlier live check 2026-11-09 (before the flag was enabled):** both rendered only with
  `networkIsolation: true` (off), so no active homelab policy admitted only nginx then. Cluster-wide, the only live policies naming the nginx namespaces are
  tenant ones: the operator-generated Keycloak NetworkPolicies in `keycloak` and
  `isidoro-keycloak` (8443 only from `ingress-nginx*`: Envoy gets 503 `UF`) and
  `calypso-runners/calypso-control-plane-runner-policy` (egress hairpin to
  `ingress-nginx-external`). Details and fixes in the tenant section.
- Monitoring: dashboards in `system/ingress-nginx/dashboards/`, alerts in
  `system/ingress-nginx-external/rules/alerts.yaml`, OTel tail sampling keyed on
  `service.name == "nginx-external"` (`system/otel-collector/values.yaml:58-111`), Loki trace id
  regex (`system/loki/resources/configmap-grafana-datasource-loki.yaml:23`), Tempo alert
  (`system/tempo/resources/prometheus-rules-telemetry-alerts.yaml:25`).
- In-cluster clients of ingress hostnames: many apps use `https://idm.grigri.cloud` as OIDC
  issuer, plus vault, git, s3 URLs. Pods resolve through pfSense, so `idm`, `git`, `argocd`,
  `grafana`, `auth` reach `.4` via the override and move at P5.2; `*.internal` names move at the
  internal switch.
- Ingress-owned certificates: cert-manager runs with `--enable-certificate-owner-ref=true`, so
  deleting an Ingress deletes its `Certificate` **and the TLS Secret**. Any workload mounting an
  ingress TLS secret breaks (suspect: kanidm `ldaps.idm.internal...` SAN on the ingress cert).
- Tenant coupling (calypso, isidoro; section above): a frozen **A `.4`** record for
  `idm.isidoro.grigri.cloud` and frozen A `.1` records for three internal hosts (alpha key), nginx
  metrics in tenant alerts and dashboards, literal `192.168.193.4` and nginx pod labels in the
  unmerged calypso network policies.
- The external-dns wildcard `*.app.staging.forkline.dev` lives as annotations on the
  nginx-external **Service**; runner hosts depend on it.
- Docs that still teach nginx: `AGENTS.md` tech stack, `docs/conventions/helm.md:48-66`,
  `docs/conventions/deploying-new-apps.md:155-173`, README network section,
  `docs/conventions/bandwidth-protection.md` (names `.4`).

### Tenant apps on grigri (calypso, isidoro)

Read-only analysis 2026-11-09: the tenant manifests, the live cluster, `dig @1.1.1.1`. Two tenants
run apps on this cluster, deployed by Argo ApplicationSets that are ours (`bootstrap/root/templates/stack-*.yaml`,
values in `bootstrap/root/values.yaml`): the **calypso** tenant (namespaces `calypso`, `keycloak`,
`gitlab`, and `calypso-runners` for runtime runners) and the **isidoro** tenant (`isidoro`,
`isidoro-keycloak`, third-party owner). **Rule changed 2026-11-09 (the owner):** the migration may
change the `grigri.cloud` environment of both tenants, and only placeholders in any other
environment of the calypso tenant where its promotion rule requires. The earlier rule was "owner
action only, the agent never writes to either tenant"; the analysis below was written under it.
What landed: "Tenant changes landed" below. Changes outside those environments still follow the
Autonomy Scope. Unmerged tenant work in progress (a newer calypso chart, a managed remote MCP and a
test fixture) was read but is not counted as deployed; where it matters it is marked WIP.

**What the cluster provides and expects**

- Sync is automated (`prune` + `selfHeal`, retry 10, `CreateNamespace`, project `default`, no
  restriction): a tenant push is applied within minutes with no review on our side. An agent may
  only trigger the sync of an already pushed commit.
- The calypso environment is also the promotion source for a separate production cluster (not part
  of this plan): everything outside its environment-specific files is copied verbatim, so Gateway
  API objects live in environment-specific files and the shared files stay identical. Whether the
  isidoro tenant promotes elsewhere is unknown.
- The tenants consume charts from our Forgejo (`git.grigri.cloud`, so Argo and the OCI chart pulls
  go through the ingress path) and from a third-party registry for isidoro (not touched by this
  migration). Neither calypso's chart release nor isidoro's had route support at the
  time, so their Ingresses were replaced by raw routes; oauth2-proxy and the vendored gitlab chart
  have native Gateway API support; Keycloak and Vault (bank-vaults) are operator CRs.
- Trust boundary, unchanged by this migration: any tenant commit can create routes on our Gateways
  (`allowedRoutes.from: All`) for any hostname its listener matches, exactly as it can create an
  Ingress today. The isidoro owner is a third party, so a hostname lint (see Target Design) is
  cheap insurance.

**Every ingress dependency (live and in the tenant manifests)**

| Tenant | App (namespace) | Host -> backend | Today (class nginx-external unless noted) | Target | By |
| --- | --- | --- | --- | --- | --- |
| calypso | calypso `calypso` | `app.staging.forkline.dev` `/` -> `calypso-web:80` | `auth-url` `http://oauth2-proxy.calypso.svc/oauth2/auth` + `auth-signin` redirect + `auth-response-headers` (`X-Auth-Request-*`), CSP `add_header`; cert `staging-forkline-dev-tls` (LE); DNS CNAME | external `https-wildcard-staging-forkline-dev`; HTTPRoute, auth policy (decision A below), CSP via `ResponseHeaderModifier` | P3 |
| calypso | calypso `calypso-api` | same host `/api`, `/webhooks`, `/public` -> `calypso-control-plane:8080` | as above, plus `auth-snippet` skips (`/api/v1/health`, `/webhook*`, `/public*`, `device-auth/start` and `/poll`), body 6m | same listener; the skip paths as more specific rules without the auth policy, `/api` under it | P3 |
| calypso | calypso `calypso-external-api` | `api.staging.forkline.dev` `/v1(/\|$)(.*)` -> `calypso-control-plane:8080` | regex rewrite to `/public-api/v1/$2`, `proxy-redirect` `/public-api/` -> `/`, `limit-rps 20` x5 burst, body 6m; cert `api-staging-forkline-dev-tls` | same listener; `HTTPRouteFilter` regex rewrite + local rate limit (recipe 13). `proxy-redirect` has no Envoy equivalent: confirm the API never redirects | P3 |
| calypso | calypso `calypso-landing-page` | `staging.forkline.dev` `/` -> `calypso-landing-page:80`, `/public` -> control plane | auth (staging is not public) + CSP; cert `landing-page-tls`; DNS CNAME to `ddns.staging.forkline.dev` | external `https-staging-forkline-dev` (apex), HTTPRoute + auth + CSP | P3 |
| calypso | oauth2-proxy (`calypso`, **its own instance**, Keycloak realm `forkline`; not `system/oauth2-proxy`) | `app.staging.forkline.dev` `/oauth2` -> `oauth2-proxy:80` | buffer 16k, no TLS block (host cert by SNI) | external wildcard listener; chart `gatewayApi` (`PathPrefix /oauth2`) | P3 |
| calypso | keycloak `keycloak-ingress` (CR `spec.ingress`) | `idm.staging.forkline.dev` -> `keycloak-service:8443` HTTPS | backend TLS without verify, buffer 128k; cert `keycloak-external-ingress-tls`; DNS CNAME | external wildcard listener; HTTPRoute + `BackendTLSPolicy` (hostname `keycloak.keycloak.svc`, the only SAN match; CA secret `keycloak-ca`) | P3 |
| calypso | keycloak `keycloak-admin-ingress` (static, class nginx-internal) | `idm.staging.internal.forkline.dev` -> same backend | same, internal; DNS A `.1`, alpha key: **frozen** | internal `https-staging-internal-forkline-dev`, same `BackendTLSPolicy` | P4 |
| calypso | calypso `vault` (bank-vaults CR `spec.ingress`, nginx-internal) | `vault.staging.internal.forkline.dev` -> `vault:8200` HTTPS | backend TLS; cert `vault-tls-certificate`; DNS A `.1`, alpha: **frozen** | internal `https-staging-internal-forkline-dev`; HTTPRoute + `BackendTLSPolicy` (hostname `vault.calypso.svc.cluster.local`, CA = `vault-tls` key `ca.crt`) | P4 |
| calypso | gitlab `gitlab-webservice-default` | `gitlab.grigri.cloud` -> `gitlab-webservice-default:8181` | body 35G, 3600s, buffering off; cert `gitlab-wildcard-tls`; DNS CNAME to `grigri.cloud`; on the pfSense override list; in-cluster runner uses `https://gitlab.grigri.cloud`; SSH is not exposed (ClusterIP only) | external `https-grigri-cloud`; `gitlab.webservice.gatewayRoute` (`enabled: true`, `gatewayName: external`, `gatewayNamespace: envoy-gateway`, `sectionName: https-grigri-cloud`, per-rule `timeouts`), `global.ingress.enabled: false`; keep `global.gatewayApi.installEnvoy: false` so the chart creates no Envoy policies on our Gateway | P3 |
| calypso | runners (runtime, `calypso-runners`, 1 live) | `<runner>.app.staging.forkline.dev` -> `<runner>:opencode` | Ingress built by the control plane: `auth-url` `calypso-auth-proxy:8080/auth?runner_id=`, `Authorization` passthrough, 3600s, no buffering, websockets; wildcard cert `runners-subdomain-tls`; DNS wildcard CNAME (ours, nginx Service) | now: passthrough bridge to nginx-external (**homelab-owned** `TLSRoute`, dies with nginx). Later: `https-runners-staging-forkline-dev` + per-runner HTTPRoute + ext auth (decision B) | P6 |
| calypso | calypso `mcp-fixture` (**WIP**, unmerged) | `mcp-fixture.staging.forkline.dev` -> fixture:8080 | new Ingress, non-alpha key, target `staging.forkline.dev`; no DNS record yet | external wildcard listener; HTTPRoute; DNS by `DNSEndpoint` (a route's `target` is not read) | P3 |
| calypso | Forkline Remote relay (not deployed) | `remote-relay.staging.forkline.dev` (HTTPRoute), `*.remote.staging.forkline.io` (TLSRoute passthrough) | none yet | `https-wildcard-staging-forkline-dev`, `tls-remote-staging-forkline-io`, namespace `calypso-remote` | after P5 |
| isidoro | isidoro `isidoro` | `isidoro.grigri.cloud` -> `isidoro:8080` (LLM gateway, SSE) | read/send 1800s, connect 10s, buffering off, body 50m, `least_conn`, OTel snippet; cert `isidoro-tls`; DNS CNAME to `grigri.cloud`; on the override list; clients incl. hermes and the voice assistant (`/v1`) | external `https-grigri-cloud`; raw HTTPRoute (chart has no route support) + `BackendTrafficPolicy` (idle >= 1800s, `LeastRequest`) + tracing tag `peer.service` | P3 |
| isidoro | isidoro-keycloak `keycloak-ingress` (CR) | `idm.isidoro.grigri.cloud` -> `keycloak-service:8443` HTTPS | as the calypso Keycloak, plus OTel annotations; DNS **A `.4`**, alpha: frozen, the only tenant external record that is not a CNAME | external `https-grigri-cloud` (cert already has SAN `*.isidoro.grigri.cloud`); HTTPRoute + `BackendTLSPolicy` | P5 |
| isidoro | isidoro-keycloak `keycloak-admin-ingress` (static, nginx-internal) | `idm-internal.isidoro.grigri.cloud` -> same | internal; DNS A `.1`, alpha: **frozen** | internal gateway has **no listener or cert** for this name (gap, see below) | P4 |

(By = latest phase that needs it done. P3 means routes verified against `.13`/`.14` before Gate 3.)
Counts match the live inventory: 10 calypso-tenant Ingresses (9 static, 1 runner) and 3 isidoro,
all 13 on nginx. **Status 2026-11-10:** every P3 and P4 row has landed (see "Tenant changes
landed"); the P5 row (`idm.isidoro`) landed in the Phase 5 window; P6 rows are open.

**Gaps in our side of the contract**

- **`idm-internal.isidoro.grigri.cloud`** is internal but two labels under `grigri.cloud`; no
  internal listener or certificate covers it. **Closed (2026-11-09, Phase 1 step 9):** internal
  listener `https-isidoro-grigri-cloud` (hostname `*.isidoro.grigri.cloud`, its own Certificate
  from `letsencrypt-prod-dns`, one Certificate per listener) is deployed.
- A new Certificate `*.app.staging.forkline.dev` in `envoy-gateway` is needed for
  `https-runners-staging-forkline-dev` (the `*.staging.forkline.dev` wildcard does not cover two
  labels). Not needed while the bridge passed TLS through; issued ahead of the swap on 2026-11-10.
- The bridge `TLSRoute` (`*.app.staging.forkline.dev` -> `ingress-nginx-external:443`) is ours,
  not the tenant's: its backend is our nginx and it is deleted with it. **Deployed (2026-11-09,
  Phase 1 step 8):** `TLSRoute runners-bridge` in `envoy-gateway`, its `ReferenceGrant` is a
  chart template of `system/ingress-nginx-external`. The `TLSRoute` was removed on 2026-11-10
  (Phase 5 record); the `ReferenceGrant` stays until Phase 6.

**Non-Ingress coupling found**

| What | Where | Effect when Envoy replaces nginx | What the cluster expects | By |
| --- | --- | --- | --- | --- |
| NetworkPolicy `keycloak/keycloak-network-policy` and `isidoro-keycloak/keycloak-network-policy`, generated by the operator from Keycloak CR `spec.networkPolicy.https` | port 8443 only from namespaces `ingress-nginx`, `ingress-nginx-external` and the import job (8080, 9000 open) | Envoy proxies are dropped: 503 `UF` on every idm host (OIDC for calypso and isidoro) | `envoy-gateway` admitted on 8443 (a list patch replaces the whole list: write all entries); nginx namespaces dropped in Phase 6. Alternative: backend the plain `http` port 8080 (open) | P3 (needed to verify) |
| CiliumNetworkPolicy `calypso-runners/calypso-control-plane-runner-policy` | ingress to runner :3000 from `ingress-nginx-external` (also open to `cluster`/`host`/`world` entities, so unaffected); **egress** from runners to that namespace on 80/443 (hairpin: names that resolve to the LB VIP) | after P5.2 `idm`, `git`, `app`/`api` names resolve to `.14` (Envoy pods): runner egress to them is dropped | an egress rule for the Envoy proxies on the container ports 10443/10080, not 443/80; keep the nginx-external rule while runners are bridged | before P5.2 |
| WIP network policies of the calypso tenant | MCP gateway/broker egress to `192.168.193.4/32:443` and the nginx-external pod labels, fixture ingress from nginx-external pods on 8080, MCP egress allowlist hairpin | same failure; literal `.4` | the Envoy equivalents (`.14`, namespace `envoy-gateway`, labels `app.kubernetes.io/name=envoy`, `app.kubernetes.io/component=proxy`, `gateway.envoyproxy.io/owning-gateway-name=external`) in the same change | P3 / P5 |
| chart-defaulted ingress namespace selectors (calypso git proxy policy, isidoro policy), default `ingress-nginx` | both policies disabled on grigri today | none now; a trap if enabled later | note for the tenants | n/a |
| In-cluster callers of tenant names, through the pfSense override (move at P5.2, no tenant change) | calypso control plane and its oauth2-proxy -> `idm.staging.forkline.dev`; gitlab-runner -> `https://gitlab.grigri.cloud`; hermes and the voice assistant -> `isidoro.grigri.cloud/v1`; Argo and chart pulls from `git.grigri.cloud`; isidoro -> its Keycloak (issuer is in a Secret, not read: assumed `idm.isidoro.grigri.cloud`, an A `.4` record that never goes through pfSense) | none if routes are live | verify at P5 (Phase 5 step 6); blackbox probes for `app.staging.forkline.dev` and `api.staging.forkline.dev` already exist in `system/monitoring` | P5 |
| nginx metrics in tenant monitoring | the isidoro edge alerts (`nginx_ingress_controller_requests{exported_service="isidoro"}`: the 5xx and 413 alerts go silent), the calypso landing analytics dashboard (8 nginx queries, also promoted to prod: query both) | silent alerts, empty panels | rewrite on Envoy metrics, keep nginx series via `or` where the content is promoted | P6 gate |
| `hostAliases`, `ingress-nginx` Service references, `192.168.193.1` | none in either tenant (only the WIP `.4` above) | | | |
| cert-manager ownership | no pod mounts an ingress TLS secret in any tenant namespace (checked live, with a positive control `vault-tls`) | deleting the Ingresses deletes their Certificates and Secrets safely | none | n/a |

**Certificates and DNS per zone**

| Zone / names                                        | DNS today                                                                                                                                                                                                                                                                                         | Certificate today                                                                                        | On our gateway                                                    | Result                                                            |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- | ----------------------------------------------------------------- |
| `staging.forkline.dev` apex, `app.`, `api.`, `idm.` | CNAME chain to `ddns.staging.forkline.dev` -> WAN. Written earlier by our external-dns (TXT owner `default`) under the alpha key, now **frozen** (the filter only matches `external-dns.kubernetes.io/enabled`); `upsert-only` keeps them. In the LAN: override `.4` for `app`/`auth`/`idm`/`api` | LE `letsencrypt-prod-dns` (our ClusterIssuer, Cloudflare DNS-01) by ingress-shim in `calypso`/`keycloak` | `staging-forkline-dev-tls`, `wildcard-staging-forkline-dev-tls`   | terminated by us; tenant TLS secrets become unused                |
| `*.app.staging.forkline.dev`                        | wildcard CNAME to `app.staging...`, from the nginx-external **Service** annotations (ours). Survives their removal (`upsert-only`)                                                                                                                                                                | `runners-subdomain` in `calypso-runners` (LE)                                                            | bridge: passthrough, nginx keeps terminating with that secret     | keep Certificate and nginx-external until runners emit HTTPRoutes |
| `*.staging.internal.forkline.dev`                   | A `.1` from Cloudflare, alpha key: **frozen**                                                                                                                                                                                                                                                     | LE                                                                                                       | `staging-internal-forkline-dev-tls`                               | records flip only when a route carries the non-alpha key          |
| `gitlab.`, `isidoro.grigri.cloud`                   | CNAME to `grigri.cloud`, frozen                                                                                                                                                                                                                                                                   | LE                                                                                                       | `grigri-cloud-tls`                                                | covered                                                           |
| `idm.isidoro.grigri.cloud`                          | **A `.4`**, frozen                                                                                                                                                                                                                                                                                | LE                                                                                                       | `grigri-cloud-tls` (SAN `*.isidoro.grigri.cloud`)                 | must move to `.14`                                                |
| `idm-internal.isidoro.grigri.cloud`                 | A `.1`, frozen                                                                                                                                                                                                                                                                                    | LE                                                                                                       | none on the internal gateway                                      | gap above                                                         |
| `forkline.io` (Remote relay, not deployed)                        | zone has no NS yet                                                                                                                                                                                                                                                                                | none; ZeroSSL issuer pending                                                                             | passthrough: the relay terminates TLS with per-user ZeroSSL certs | pending: zone NS records and the ZeroSSL issuer                                          |
| cluster-internal CAs                                | n/a                                                                                                                                                                                                                                                                                               | `keycloak-ca` (both Keycloaks), `vault-tls` (bank-vaults CA), `calypso-root-ca` (git-proxy)              | never exposed                                                     | only used as `BackendTLSPolicy` CA                                |

DNS rules for tenant routes:

1. **External tenant routes carry no external-dns annotation.** The CNAMEs are already right; a
   route-sourced record would be an A to `.14` (a private address), replacing the public CNAME
   path and breaking internet access.
2. **Frozen internal records and `idm.isidoro` (A)** flip when the route carries
   `external-dns.kubernetes.io/enabled: "true"` (target defaults to the Gateway address,
   `.13` / `.14`). Add it in the same window as the switch (Phase 4 for the three internal
   names, Phase 5 for `idm.isidoro`) and keep the alpha key on the Ingress, so the two sources
   never overlap. Rollback: `upsert-only` never reverts a record, so set it back by hand (the
   owner) and keep serving from nginx.
3. **New names** (`mcp-fixture`, `remote-relay`, per-user `*.remote.staging.forkline.io`) use
   `DNSEndpoint` (the `crd` source, Phase 1 step 5).

DNS rules for tenant routes:

1. **External tenant routes carry no external-dns annotation.** The CNAMEs are already right; a
   route-sourced record would be an A to `.14` (a private address), replacing the public CNAME
   path and breaking internet access.
2. **Frozen internal records and `idm.isidoro` (A)** flip when the route carries
   `external-dns.kubernetes.io/enabled: "true"` (target defaults to the Gateway address,
   `.13` / `.14`). Add it in the same window as the switch (Phase 4 for the three internal
   names, Phase 5 for `idm.isidoro`) and keep the alpha key on the Ingress, so the two sources
   never overlap. Rollback: `upsert-only` never reverts a record, so set it back by hand (the
   owner) and keep serving from nginx.
3. **New names** (`mcp-fixture`, `remote-relay`, per-user `*.remote.staging.forkline.io`) use
   `DNSEndpoint` (the `crd` source, Phase 1 step 5).

**Decisions for the calypso tenant (spike in Phase 2, before Phase 3 routes were written)**

Status 2026-11-10: A taken (option 1, see below), C taken (BackendTLS), B recorded as the runner
listener spec (recipe 14), D not needed.

- **A. Web auth.** Today nginx `auth_request` to the in-cluster oauth2-proxy, which answers 401
  and nginx redirects to `/oauth2/start`. Envoy `extAuth` returns the auth service's 401 to the
  browser: there is no `auth-signin` equivalent. Options: (1) `SecurityPolicy.extAuth.http` to
  `oauth2-proxy.calypso:80` with oauth2-proxy in auth-only mode so its own sign-in redirect is
  what the browser sees, `headersToBackend` for the four `X-Auth-Request-*` headers and the
  access token header; **taken and live (2026-11-09):** `SecurityPolicy` `calypso-web-auth`
  on the web, api and landing routes, `failOpen: false`, `headersToExtAuth` `Cookie`,
  `Authorization`, `X-Forwarded-Proto`. EG `extAuth` has `pathOverride`, so the request path is not
  forced onto the auth service: an assumption that the appended path blocked this option was wrong.
  Details in recipe 14; (2) the native `SecurityPolicy` OIDC against the
  Keycloak realm (same pattern as recipe 1; array claims need a CSV mapper; one re-login;
  oauth2-proxy and its Redis go away). Chosen: (1); (2) stays the fallback. The auth must
  also be skipped on the `/api` skip paths and `/public`.
- **B. Runner auth and routes.** Per runner: HTTPRoute (host -> runner Service `opencode` port) and
  ext auth to `calypso-auth-proxy`. One `SecurityPolicy` can cover all runner routes with
  `targetSelectors` on a route label if the auth proxy derives `runner_id` from the `Host`
  header (today it comes from the Ingress annotation query string). Needs the control plane to
  create and delete HTTPRoutes (RBAC), websockets/SSE verified, timeout `0s`.
- **C. Keycloak backend.** BackendTLS (parity, needs the NetworkPolicy fix and
  `BackendTLSPolicy`) or plain `http` 8080 (already open in the NetworkPolicy, no TLS policy,
  but an unencrypted in-cluster hop and `proxy.headers: xforwarded` trusts what reaches 8080).
  Envoy does not add `X-Forwarded-Host`; the CRs pin `hostname` with `strict: true`, so
  verify login and redirects on a test host first.
- **D. If the isidoro tenant cannot act in time**, fallback (needs the homelab owner's decision):
  homelab-owned HTTPRoutes plus a `ReferenceGrant` in the tenant namespace, removed when the
  tenant takes over. Not planned.

**What each tenant must land, in order** (Gate 3 and Phase 4 columns: done 2026-11-09, record below; Phase 5 and 6 remain)

| Before | calypso tenant | isidoro tenant |
| --- | --- | --- |
| Gate 3 (Phase 3) | routes + policies for every row marked P3; Keycloak NetworkPolicy fix; `BackendTLSPolicy`s; decision A and C taken; WIP network policies and fixture route authored for both controllers | route for `isidoro` + policies; Keycloak NetworkPolicy fix; `BackendTLSPolicy` for `idm.isidoro` |
| Phase 4 (internal) | internal routes for `idm.staging.internal`, `vault.staging.internal` verified on `.13`; non-alpha annotation on them in the window; vault orphan Ingress deleted (owner yes) | route for `idm-internal.isidoro` (after our listener exists) + annotation in the window |
| Phase 5 (external) | runner egress rule for Envoy; `mcp` hairpin rules (WIP); landing/CSP/auth verified from the LAN on `.14` | `idm.isidoro` A record to `.14` in the window (a `DNSEndpoint`, see the Phase 5 record) |
| Phase 6 (remove both) | `ingress.enabled: false` everywhere, Keycloak `spec.ingress` and Vault `spec.ingress` off, runners on HTTPRoute, nginx namespaces out of every NetworkPolicy, nginx metrics replaced; **runners are the only thing still on nginx (bridge replaced 2026-11-10)** | `ingress.enabled: false`, nginx namespaces out of the Keycloak NetworkPolicy, alerts rewritten |

What was bridged, and no longer is: `*.app.staging.forkline.dev` was a TLS passthrough to
nginx-external (which then saw Envoy pod IPs as clients; no PROXY protocol). The bridge was replaced
on 2026-11-10 by the HTTPS listener `https-runners-staging-forkline-dev` on `external` (Phase 5
record, runner bridge swap). Until Phase 6 step 3 the runners keep `ingress-nginx-external`, the
Certificate `calypso-runners/runners-subdomain`, the runner CiliumNetworkPolicy selector and the
control plane's `ingressClass: nginx-external` (runner `exposure: both`). Nothing else may stay on
nginx past P5: hosts without a route would 404 on `.14`.

**Tenant changes landed (2026-11-09)**

calypso tenant:

- calypso app: 8 HTTPRoutes, SecurityPolicy, BackendTrafficPolicy, BackendTLSPolicy, runner
  CiliumNetworkPolicy, DNSEndpoint identical to the existing wildcard CNAME.
- keycloak: routes, BackendTLSPolicy (hostname must match a certificate SAN:
  `keycloak.keycloak.svc`, CA `keycloak-ca`) and a NetworkPolicy admitting the Envoy pods, set
  through the Keycloak CR `spec.networkPolicy` (a list patch replaces the whole list).
- gitlab: chart `gatewayRoute` plus BackendTrafficPolicy `gitlab-timeouts`.
- oauth2-proxy: `redirect-url` `https://app.staging.forkline.dev/oauth2/callback` and an
  `api-route` regex (the flag is `--api-route`, singular; matched against path plus query; RE2 has
  no lookahead).
- Phase 4 internal DNS (keycloak-admin and vault routes annotated).
- The tenant's chart release gained the runner exposure switch (default `ingress`).

isidoro tenant:

- isidoro route and BackendTrafficPolicy (1800s idle, 10s connect, LeastRequest).
- isidoro-keycloak routes, BackendTLSPolicy (`keycloak.isidoro-keycloak.svc`) and a NetworkPolicy
  (Envoy on 8443).
- Edge alerts that work on nginx or Envoy.
- Phase 4 internal DNS for `idm-internal.isidoro.grigri.cloud`.
- Phase 5: the A record of `idm.isidoro.grigri.cloud` to `.14` through a `DNSEndpoint` (see the
  Phase 5 record).

Tenant open item: isidoro `/metrics` was publicly reachable (the tenant owner's call); it is now
denied at the public edge on both nginx and Envoy (recipe in `docs/conventions/gateway-api-routes.md`),
in-cluster scraping is unaffected.

**Remaining tenant work** (under the 2026-11-09 rule, in the tenant `grigri.cloud` environments
unless marked):

- [x] Phase 5: the `idm.isidoro` record (done in the Phase 5 window); runner egress toward the
  Envoy proxies must allow the container ports 10443/10080 (recipe 14), checked before P5.2;
  `mcp` hairpin rules (WIP, unmerged: `.14`, Envoy pod labels, same ports);
  landing/CSP/auth verified from the LAN on `.14`.
- [ ] Phase 6: `ingress.enabled: false` everywhere, Keycloak and Vault `spec.ingress` off, the
  orphan Vault Ingress deleted (needs the owner's yes), nginx namespaces out of every
  NetworkPolicy, nginx metrics replaced (isidoro edge alerts, calypso landing analytics,
  shared with the promoted production tree: query both).
- [ ] Owner, outside our reach: the remaining Forkline Remote items (zone, ZeroSSL, relay).

Homelab (us, autonomous): internal listener for `*.isidoro.grigri.cloud` and the bridge
`TLSRoute` (both deployed, Phase 1), the `*.app.staging.forkline.dev` Certificate when the runner
listener is added, the Gate 3 diff script over tenant hosts (done), the blackbox probes.

## Target Design

```
                 pfSense (BGP peer, NAT, unbound)
       LAN clients |                      | public 80/443/29518 -> NAT alias k8s_external_ingress
                   v                      v
     VIP .13 Gateway "internal"     VIP .14 Gateway "external"
                   |   EnvoyProxy "internal"   |   EnvoyProxy "external"
                   +----------+   +------------+
                              v   v
       HTTPRoutes / TLSRoutes / TCPRoute in app namespaces (parentRef picks gateway + listener)
```

- **One app** `system/envoy-gateway` (namespace `envoy-gateway`), two OCI charts at **v1.9.3**
  via kustomize `helmCharts`, each with a Renovate hint: `gateway-crds-helm` (experimental channel,
  Gateway API v1.6.1 plus the Envoy Gateway CRDs) and `gateway-helm` with `crds.enabled: false`
  (this also drops the safe-upgrades `ValidatingAdmissionPolicy`). CRDs sync with
  `ServerSideApply=true` (several exceed 262144 bytes). **Gateway API experimental channel**: it
  keeps serving `v1alpha2` for calypso compatibility (the standard channel would be enough for
  `v1` `TCPRoute`/`TLSRoute`). Envoy image pinned to `docker.io/envoyproxy/envoy:distroless-v1.39.6`
  (eMudhra CA fix). Controller config: `extensionApis.enableBackend: true` (unifi), `enableLua: true`
  for `EnvoyExtensionPolicy` (readest, radarr, navidrome), `topologyInjector.enabled: false`. Sync
  waves: CRDs/controller, then GatewayClass, EnvoyProxy, Certificates, Gateways, global policies.
  Argo CD 3.6.1 has no health check for `TCPRoute`, `UDPRoute`, `ReferenceGrant`, `EnvoyProxy`,
  `HTTPRouteFilter` (they show Healthy unchecked; read their status by hand).
- **One `GatewayClass` (`envoy`), two `Gateway`s** (`internal`, `external`) in `envoy-gateway`,
  each with its own `EnvoyProxy` (via `spec.infrastructure.parametersRef`), so each gets its own
  Deployment and LB Service:
  - Service: `loadBalancerClass: io.cilium/bgp-control-plane`, `lbipam.cilium.io/ips: <VIP>`,
    `externalTrafficPolicy: Local` (real client IP through pfSense DNAT).
  - Deployment, PDB `minAvailable: 1`, `rollingUpdate: {maxSurge: 1, maxUnavailable: 0}` (avoid
    a roll gap with `Local`).
  - **Placement copied from ingress-nginx** (`system/ingress-nginx/values.yaml:56-90`), set in
    `EnvoyProxy.spec.provider.kubernetes.envoyDeployment.pod` / `.envoyHpa`: preferred node
    affinity `kubernetes.io/hostname In [prusik]` (weight 100) and `kubernetes.io/arch In
[amd64]` (weight 50); topology spread `maxSkew: 4` on `kubernetes.io/hostname`,
    `DoNotSchedule`, `matchLabelKeys: [pod-template-hash]`, selector on the gateway's own proxy
    labels; no tolerations (never on the CI node); internal HPA 2-11, external 2 replicas.
- **Listeners (this is the contract the tenants reference with `parentRefs.sectionName`):**

| Gateway  | Listener                              | Port / protocol     | Hostname                                     | Cert / backend                                                                                                              |
| -------- | ------------------------------------- | ------------------- | -------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| internal | `http`                                | 80 HTTP             |                                              | redirect route                                                                                                              |
| internal | `https-internal-grigri-cloud`         | 443 HTTPS           | `*.internal.grigri.cloud`                    | wildcard                                                                                                                    |
| internal | `https-staging-internal-forkline-dev` | 443 HTTPS           | `*.staging.internal.forkline.dev`            | wildcard (calypso tenant vault, keycloak admin)                                                                                  |
| internal | `https-isidoro-grigri-cloud`          | 443 HTTPS           | `*.isidoro.grigri.cloud`                     | own wildcard Certificate (isidoro tenant `idm-internal.isidoro`; deployed 2026-11-09)                                                |
| internal | `https-rajoy-internal-grigri-cloud`   | 443 HTTPS           | `*.rajoy.internal.grigri.cloud`              | own Certificate `m.rajoy.internal...` + `*.m.rajoy.internal...` (the two-label hosts of m-rajoy-front and m-rajoy-api; deployed 2026-11-09) |
| internal | `https-runners-staging-forkline-dev`  | 443 HTTPS Terminate | `*.app.staging.forkline.dev`                 | calypso runner verification listener (cert `*.app.staging.forkline.dev`, no DNS points here); kept during the migration, removed in Phase 6 step 3 |
| external | `http`                                | 80 HTTP             |                                              | redirect route                                                                                                              |
| external | `https-grigri-cloud`                  | 443 HTTPS           | `*.grigri.cloud`                             | wildcards `*.grigri.cloud`, `*.rajoy.grigri.cloud`, `*.m.rajoy.grigri.cloud`, `*.isidoro.grigri.cloud` (Envoy picks by SNI) |
| external | `https-staging-forkline-dev`          | 443 HTTPS           | `staging.forkline.dev`                       | apex cert                                                                                                                   |
| external | `https-wildcard-staging-forkline-dev` | 443 HTTPS           | `*.staging.forkline.dev`                     | wildcard (app, api, idm)                                                                                                    |
| external | `https-runners-staging-forkline-dev`  | 443 HTTPS Terminate | `*.app.staging.forkline.dev`                 | live since 2026-11-10 (homelab `4b39c7d42`), replaced the `tls-bridge-runners` passthrough listener and its `TLSRoute runners-bridge`; cert `*.app.staging.forkline.dev`, routes only from `calypso-runners`; removed in Phase 6 step 3 once calypso is on `exposure: gateway-api` |
| external | `tls-remote-staging-forkline-io`      | 443 TLS Passthrough | `*.remote.staging.forkline.io`               | `TLSRoute` from the `calypso-remote` relay                                                                           |
| external | `https-mintpsicologia-es` / `-www`    | 443 HTTPS           | `mintpsicologia.es`, `www.mintpsicologia.es` | per-host certs                                                                                                              |
| external | `tcp-forgejo-ssh`                     | 29518 TCP           |                                              | `TCPRoute` to `git/git-forgejo-ssh:22`                                                                                      |

`allowedRoutes.namespaces.from: All` (single-owner cluster). All certs live in
`envoy-gateway`, issued by `letsencrypt-prod-dns` (DNS-01, Cloudflare), so no `ReferenceGrant`
and no cert-manager Gateway API support are needed; ~100 per-host certs go away. A Gateway API
wildcard matches several labels, so `*.grigri.cloud` would also accept an
`x.internal.grigri.cloud` route, but the external gateway holds no cert for it and the TLS
handshake fails: keep it that way and add a lint (route with `.internal.` host must not
reference `external`).

- **Gateway-wide defaults** (one `ClientTrafficPolicy` + one `BackendTrafficPolicy` per gateway),
  matching nginx so apps don't notice:
  - **timeouts: idle, not total.** nginx `proxy-read/send-timeout` (60s) are idle timeouts, Envoy's
    route `requestTimeout` is a TOTAL limit (a 60s one cut a 50 KB/s, never-idle 8 MB download at
    60.3s; nginx delivered it in 158s). Gateway-wide: BTP `requestTimeout: 0s`, `streamIdleTimeout:
    60s` (no bytes in either direction, also bounds websockets and SSE), `connectionIdleTimeout:
    60s` (nginx upstream keepalive), `tcp.connectTimeout: 5s`; CTP `streamIdleTimeout: 60s`,
    `idleTimeout: 75s` (nginx `keepalive_timeout`), `requestHeadersReceivedTimeout: 60s`;
    `requestReceivedTimeout` stays unset (it is a total upload limit). Route-level overrides only
    where an annotation sets a longer idle value (forgejo, gitlab, immich, nextcloud, transcoder,
    runners 3600s; minio/s3 3601s; isidoro, jellyseerr 1800s; prowlarr 300s): a route BTP with
    `mergeType: StrategicMerge` setting `streamIdleTimeout`, never `timeouts.request`. Rule and
    table: `docs/conventions/gateway-api-routes.md` (Timeouts);
  - HSTS identical to nginx (`max-age=31536000; includeSubDomains`, https only, replaces an app's
    own value), remove `Server`, **no other security headers** (nginx sends none; gateway-wide
    values would override apps such as Kanidm; per-app hardening is a later per-route addition). The
    port 80 listener has its own CTP without headers because a listener policy replaces the gateway
    one;
  - `tls.alpnProtocols: [h2, http/1.1]` pinned (**mandatory here**: hostname-scoped TLS
    listeners silently drop h2 gateway-wide otherwise), `http1.http10` enabled, path
    `escapedSlashesAction: KeepUnchanged`, TCP keepalive set explicitly;
  - compression (`compressor: [{type: Brotli}, {type: Gzip}]`; the older `compression` field is deprecated) **only per route, never on MinIO/S3 hosts** (compression rewrites
    `Accept-Encoding`, which breaks SigV4-signed requests);
  - every route-level `BackendTrafficPolicy` uses `mergeType: StrategicMerge`, otherwise it
    replaces the gateway one instead of extending it.
- **Auth (D3)**: `SecurityPolicy` OIDC against Kanidm + JWT `authorization` on the `groups`
  claim, one policy per app; recipe 1 below.
- **Telemetry**: Prometheus scraping of controller and proxies (ServiceMonitor/PodMonitor with
  `release: monitoring`), Envoy Gateway's Grafana dashboards, external proxy tracing via
  `EnvoyProxy.telemetry.tracing` to `otel-collector...:4317`, JSON access logs with trace id.
- **DNS**: external-dns gains sources `gateway-httproute` and `crd`, and `forkline.io` in
  `domainFilters` (Forkline Remote). Not `gateway-tcproute` (v0.23 reads `v1alpha2`; forgejo SSH shares the
  `git.` record). `--annotation-filter` applies to routes, so every route carries
  `external-dns.kubernetes.io/enabled=true`; the `target` annotation is read **only from the
  Gateway** (never routes) and defaults to its `status.addresses` (`.13`/`.14`). The runner wildcard moves from the nginx Service annotations to a
  `DNSEndpoint` owned by the calypso tenant.
- **Forgejo SSH (D2)**: `TCPRoute` on the external gateway, sharing `git.grigri.cloud`, the
  pfSense port alias and the unbound override with HTTPS; no pfSense rule of its own.

### Special case recipes (D5: all ported and verified)

Recipes below are the ones proven in a previous production migration of the same kind, adapted
to this repo. "Unproven" marks a mechanism with no prior use: spike it in Phase 2. Lua runs in an
`EnvoyExtensionPolicy` (EEP) targeting the route; attach it only to the narrowest route that
needs it.

**Rules that apply to every case**

- nginx snippets are never converted by tools (`ingress2gateway` and friends silently drop auth,
  backend protocol and snippets, and mistranslate sizes): translate each one by what it does,
  after capturing its live behaviour with `curl`.
- Gateway API path matching is case-sensitive and segment-based (`PathPrefix /api` matches
  `/api` and `/api/x`, not `/apix`); `Exact` beats the longest prefix; a regex path match is a
  full match (append `.*`).
- A route-level `BackendTrafficPolicy` replaces the gateway one unless it sets
  `mergeType: StrategicMerge`.
- A `requestBuffer` anywhere in scope breaks websockets, WebDAV and large uploads: never set one.
- A route that bypasses auth must not carry `claimToHeaders`, and must strip any incoming
  `X-Auth-Request-*` headers (otherwise a client can spoof identity). On a listener, strip
  client-sent `X-Auth-Request-*` with `ClientTrafficPolicy.earlyRequestHeaders.removeOnMatch`
  (calypso finding, recipe 14).
- Cilium egress rules toward Envoy (hairpin names that resolve to `.13`/`.14`) must allow the
  **container ports 10443/10080**, not 443/80 (calypso finding, recipe 14).

**1. Auth (24 Ingresses, D3)**: proven on the Phase 2 pilots (http-echo, esphome, navidrome,
radarr). Full procedure, nginx mapping and checks: `docs/conventions/gateway-api-routes.md`
("Authentication").

```yaml
apiVersion: kaniop.rs/v1beta1
kind: KanidmOAuth2Client # one per app, in the app namespace
metadata: { name: <app> }
spec:
  kanidmRef: { name: kanidm, namespace: kanidm }
  displayname: <app>
  origin: https://<host>/
  redirectUrl: [https://<host>/oauth2/callback] # every host of the app
  scopeMap: [{ group: <app>-users, scopes: [openid, profile, email, groups] }]
  preferShortUsername: true
  strictRedirectUrl: true
  secretKeyAliases: { clientSecret: [client-secret] }
---
apiVersion: gateway.envoyproxy.io/v1alpha1
kind: SecurityPolicy # one per protected route (may target several routes of one host)
metadata: { name: <app>-<gateway> }
spec:
  targetRefs: [{ group: gateway.networking.k8s.io, kind: HTTPRoute, name: <route> }]
  oidc:
    provider:
      issuer: https://idm.grigri.cloud/oauth2/openid/<app>
      authorizationEndpoint: https://idm.grigri.cloud/ui/oauth2 # explicit: no discovery
      tokenEndpoint: https://idm.grigri.cloud/oauth2/token
    clientID: <app>
    clientSecret: { name: <app>-kanidm-oauth2-credentials } # same namespace, key client-secret
    redirectURL: https://<host>/oauth2/callback
    logoutPath: /oauth2/logout
    scopes: [openid, profile, email, groups]
    cookieNames: { accessToken: oidc-access-token, idToken: oidc-id-token }
  jwt:
    providers:
      - name: kanidm
        issuer: https://idm.grigri.cloud/oauth2/openid/<app>
        audiences: [<app>]
        extractFrom: { cookies: [oidc-id-token] }
        remoteJWKS: { uri: https://idm.grigri.cloud/oauth2/openid/<app>/public_key.jwk }
        claimToHeaders: [{ header: X-Auth-Request-Preferred-Username, claim: preferred_username }]
  authorization:
    defaultAction: Deny
    rules:
      - name: allowed-groups
        action: Allow
        principal:
          jwt:
            provider: kanidm
            claims: [{ name: groups, valueType: StringArray, values: [<app>-users@idm.grigri.cloud] }]
```

- **One Kanidm client per app** (changed from "one shared client in `envoy-gateway`"): the secret
  lands next to the policy (no `ReferenceGrant`), Kanidm refuses users outside the scope map group
  at `/ui/oauth2` already (the JWT rule is the second gate), a token of one app is not valid for
  another (per-client issuer and audience), and it is the repo's existing per-app Kaniop pattern.
- The OIDC cookie is **per host**: there is no cross-app cookie. Single sign-on still works
  because Kanidm keeps its own session, so each new app is a silent redirect (after a one-time
  consent per client). Don't rely on `cookieDomain`.
- Identity headers: replicate what nginx `auth-response-headers` passed (navidrome:
  `X-Auth-Request-Preferred-Username`; esphome and radarr: none; http-echo: user, email, preferred
  username). `claimToHeaders` cannot copy arrays: for a groups header use `claimMap[].joinStrategy:
  csv` on the client. searxng is still open.
- **Kanidm facts (verified 2026-11-09):** Envoy always sends PKCE S256 and Kanidm accepts it (no
  opt-out anywhere); per-client issuer and JWKS; ID tokens ES256; no `end_session_endpoint`, so
  `logoutPath` only clears the Envoy cookies; the `groups` scope emits UUIDs and SPNs in one flat
  array and the rules match the SPN; `secretKeyAliases.clientSecret: [client-secret]`.
- Skip paths: a separate same-host route without the policy that removes `X-Auth-Request-*`;
  query skips with `queryParams` regex (works); mind EG's regex order (length, then query count).
- 401 instead of a redirect (nginx `auth-url` without `auth-signin`): `oidc.denyRedirect` on the
  `:path` pseudo-header.
- Verify: `docs/conventions/gateway-api-routes.md` "Verification (no browser needed)", then Gate 2.

**2. Global controller behaviour** (per gateway)

| nginx                                                                                              | Envoy Gateway                                                                                                                                                                                                                                                               |
| -------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| HSTS (`max-age=31536000; includeSubDomains`, https only), `server_tokens`                          | `ClientTrafficPolicy.headers.lateResponseHeaders.set` Strict-Transport-Security and `remove: [Server]` (no other security headers: nginx never sent them)                                                                                      |
| brotli                                                                                             | `BackendTrafficPolicy.compressor: [{type: Brotli}, {type: Gzip}]` on routes only, never on S3 or navidrome routes                                                                                                                                                           |
| `use-forwarded-headers: true` (internal)                                                           | internal `ClientTrafficPolicy.clientIPDetection.xForwardedFor.numTrustedHops: 1` (or `trustedCIDRs`); external: none                                                                                                                                                        |
| OTel tracing, trace_id in access log                                                               | `EnvoyProxy.telemetry.tracing` (`provider.type: OpenTelemetry`, backendRef to the otel-collector Service :4317, `samplingRate: 100`) + `ReferenceGrant`; JSON access log with `"traceID": "%TRACE_ID%"`; service name via `customTags` or check what the collector receives |
| `limit-req-status-code: 429`                                                                       | default for Envoy local rate limits                                                                                                                                                                                                                                         |
| implicit nginx defaults                                                                            | `tls.alpnProtocols: [h2, http/1.1]`, `path.escapedSlashesAction: KeepUnchanged`, `http1.http10: {}`, `timeout.http.idleTimeout: 75s`, `streamIdleTimeout: 60s`, `tcpKeepalive`, BTP `requestTimeout: 0s` plus `streamIdleTimeout: 60s`                                                                                                  |

Verify: `curl -skI https://<host>/ | grep -i 'strict-transport\|x-frame\|referrer\|permissions\|server'`,
`curl -sk --http2 -o /dev/null -w '%{http_version}'` = 2.

**3. readest** (`apps/readest/values.yaml` ~L340-385, ~L411-460)

- nginx: on `/auth/v1/authorize`, when the query is empty or names `provider=google|apple|github|discord`,
  302 to the same path with `?provider=custom:kanidm&redirect_to=<redirect_to arg, else
https://readest.grigri.cloud/auth/callback>`; `/callback` 301 to `/auth/v1/callback` keeping
  the query; `/auth/v1(/|$)(.*)` rewritten to `/$2`.
- Envoy: Lua on the authorize rule (no Gateway API filter can compute a query):

```lua
function envoy_on_request(h)
  local path, q = h:headers():get(":path"):match("^([^?]*)%??(.*)$")
  if path ~= "/auth/v1/authorize" then return end
  local ql, hit = q:lower(), (q == "")
  for _, v in ipairs({"google", "apple", "github", "discord"}) do
    if ql:find("provider=" .. v, 1, true) then hit = true end
  end
  if not hit then return end
  local rt = q:match("redirect_to=([^&]*)") or "https://readest.grigri.cloud/auth/callback"
  h:respond({[":status"] = "302", ["location"] = path .. "?provider=custom:kanidm&redirect_to=" .. rt}, "")
end
```

`/callback`: rule `Exact /callback` + `RequestRedirect {path: {type: ReplaceFullPath,
  replaceFullPath: /auth/v1/callback}, statusCode: 301}` (query preserved). Rewrite: rule
`PathPrefix /auth/v1` + `URLRewrite ReplacePrefixMatch: /`.

- Gotcha: check whether nginx evaluated `$uri` before or after the rewrite (curl the live host
  first); the internal host's default `redirect_to` may differ, read both snippets.
- Verify: `curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' 'https://<host>/auth/v1/authorize?provider=google&redirect_to=X'`, then a full login on web and app.

**4. radarr** (`apps/radarr/values.yaml` ~L62-69, ~L94-106)

- nginx: append `excludeLocalCovers=true` to `/api/v3/movie` when absent; external skips auth when
  `^/api/v3/...[?&]apiKey=` is present.
- Envoy: a dedicated `Exact /api/v3/movie` rule with Lua
  (`if not q:find("excludeLocalCovers=", 1, true) then h:headers():replace(":path", <path with
the param appended, "?" or "&">) end`), attached to both the protected and the bypass copy.
  Bypass: a second HTTPRoute, `PathPrefix /api/v3` + `queryParams: [{type: RegularExpression,
name: apiKey, value: ".+"}]`, no SecurityPolicy (radarr validates the key, as today).
  `queryParams` regex match is unproven: spike.
- Verify: with `apiKey` 200 without login, without it 302 to Kanidm; radarr log shows
  `excludeLocalCovers=true` on a request that did not send it.

**5. navidrome** (`apps/navidrome/values.yaml` ~L65-106)

- nginx: auth skip `^/(rest|share)`; external also disables compression, clears
  `Accept-Encoding` and injects a `#/login -> /` script before `</html>`.
- Envoy: bypass = second HTTPRoute with `PathPrefix /rest` and `PathPrefix /share`, no policy,
  `RequestHeaderModifier remove: [X-Auth-Request-User, X-Auth-Request-Email, ...]`. UI route:
  `RequestHeaderModifier remove: [Accept-Encoding]`, no compression, Lua response body rewrite
  (unproven, no prior use):

```lua
function envoy_on_response(h)
  local ct = h:headers():get("content-type") or ""
  if not ct:find("text/html", 1, true) then return end   -- never buffer audio
  local body = h:body()
  local s = body:getBytes(0, body:length())
  local out = s:gsub("</html>", '<script>if(location.hash==="#/login"){location.replace("/")}</script></html>')
  body:setBytes(out)
end
```

- Gotcha: `body()` buffers the whole response, hence the content-type guard; check
  `content-length` is fixed up. With native OIDC the `#/login` landing may no longer happen:
  verify before and after, keep the Lua only if still needed.
- Verify: `curl -sk https://navidrome.grigri.cloud/app/ | grep -c location.replace` = 1; a
  Subsonic client works without login.

**6. kroki** (`apps/kroki/values.yaml` ~L77-81, cache zone in the nginx `http-snippet`)

- nginx: `proxy_cache` 7d on a 300 MB `/dev/shm` zone, `expires 7d`, `X-Cache-Status`.
- Envoy has no production-grade response cache (the HTTP cache filter is experimental, in-memory
  per pod, and needs `EnvoyPatchPolicy`). Exact parity: a small caching sidecar (nginx or
  Varnish) in the kroki pod with the same zone, 7d validity and `X-Cache-Status`; the route
  points at the sidecar port. Plus `ResponseHeaderModifier` `Cache-Control: public,
max-age=604800` if the sidecar does not set it.
- Verify: two identical GETs, the second shows `X-Cache-Status: HIT` and is faster.

**7. tanque-stream** (`apps/tanque/templates/stream-ingress.yaml`)

- nginx: `/` 302 to `/stream.html?src=tcp_magic`, before auth.
- Envoy: `HTTPRouteFilter.directResponse` with `statusCode: 302` and `header.set: [{name:
Location, value: /stream.html?src=tcp_magic}]` (`set` works, `remove` is ignored; no Lua needed).
  Rule `Exact /` on a route **without** the SecurityPolicy (keeps "redirect before login").
- Verify: `curl -sk -o /dev/null -w '%{http_code} %{redirect_url}\n' https://tanque-stream.grigri.cloud/`.

**8. nextcloud** (`apps/nextcloud/nextcloud.yaml` server-snippet)

| nginx                                                                   | Envoy Gateway                                                                                                                          |
| ----------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `server_tokens off`                                                     | gateway-wide `remove: [Server]`                                                                                                        |
| `proxy_hide_header X-Powered-By`                                        | `ResponseHeaderModifier remove: [X-Powered-By]`                                                                                        |
| `= /` with UA `^DavClnt` -> 302 `/remote.php/webdav/`                   | rule `Exact /` + `headers: [{type: RegularExpression, name: User-Agent, value: "^DavClnt.*"}]` + `RequestRedirect ReplaceFullPath` 302 |
| `/.well-known/carddav`, `/.well-known/caldav` -> 301 `/remote.php/dav/` | two `Exact` rules + `RequestRedirect ReplaceFullPath` 301                                                                              |
| `^~ /.well-known` -> 301 `/index.php$uri`                               | `PathPrefix /.well-known` + `RequestRedirect path ReplacePrefixMatch /index.php/.well-known` 301                                       |
| `^/(build\|tests\|config\|lib\|3rdparty\|templates\|data)(/\|$)` -> 404 | one rule with 7 `PathPrefix` matches + `HTTPRouteFilter.directResponse` 404                                                            |
| `^/(\.\|autotest\|occ\|issue\|indie\|db_\|console)` -> 404              | `RegularExpression` `^/(\.\|autotest\|occ\|issue\|indie\|db_\|console).*` + `directResponse` 404                                       |
| `robots.txt` logging off                                                | nothing                                                                                                                                |
| 3600s, buffering off, 35G                                               | route BTP `streamIdleTimeout: 3600s` (`StrategicMerge`); no buffer, no body limit                                                                                       |

Verify: `curl -A DavClnt` on `/`, `/.well-known/caldav`, `/config/x` (404), desktop and mobile
sync, a multi-GB upload over a slow link (stream idle timeout).

**9. wallabag**: rule with `queryParams: [{type: RegularExpression, name:
PHP_SESSION_UPLOAD_PROGRESS, value: ".*"}]` + `directResponse` 403 ahead of the catch-all
(unproven; for nginx's case-insensitive substring parity use Lua on `:path` + `respond` 403).
Verify `?PHP_SESSION_UPLOAD_PROGRESS=x` = 403, normal URL = 200.

**10. home-assistant**: rule `Exact /api/prometheus` + `directResponse` 403 ahead of `/`
(Prometheus scrapes the Service directly). Verify 403 from outside.

**11. MinIO** (`platform/minio`, `apps/s3-public`, `apps/cross-backups`): route BTP `streamIdleTimeout: 3601s` (`StrategicMerge`; no total limit anywhere);
nothing for body, buffering or chunked; `ClientTrafficPolicy.headers.withUnderscoresAction:
Allow` if clients send underscore headers (`ignore_invalid_headers off`); **no compression**
(it strips the signed `Accept-Encoding`, SigV4 fails with 400/403). Verify with a real SDK
(`aws s3 ls --debug`, `mc`) and an upload longer than 60s.

**12. Backend TLS**

- kanidm (**done 2026-11-09**, `e02d10b8d`, see Phase 2 auth progress): the Kaniop CR's native `spec.gateway` (HTTPRoute `kanidm`, optional `backendTlsPolicy`,
  coexists with `spec.ingress`, backend port 8443) + a separate raw
  `BackendTrafficPolicy.loadBalancer: {type: ConsistentHash, consistentHash: {type: SourceIP}}`
  (needs `Local`, kept). Before removing `spec.ingress`: `spec.tlsSecretName:
idm-external-tls-certificate` and an explicit `Certificate` (keeps the LDAPS SAN), otherwise
  the pods fail to start. Check the `BackendTLSPolicy` apiVersion the operator emits.
- vault: operator CR `ingress` off, standalone HTTPRoute, `BackendTLSPolicy` with the
  operator's TLS secret CA and the in-cluster Service FQDN as `hostname`. The operator never
  deletes the Ingress it created: delete it by hand (needs the owner's yes, Autonomy Scope).
- unifi (self-signed): EG `Backend` (`enableBackend: true`) with `tls.insecureSkipVerify: true`,
  same trust as nginx today (don't tighten unasked).
- Verify: policies `Accepted=True`, 200 not 503 with response flag `UF`.

**13. Small ones**

- forgejo SSH: listener `tcp-forgejo-ssh` (TCP 29518) + `TCPRoute` to `git-forgejo-ssh:22`;
  `kubectl get crd tcproutes.gateway.networking.k8s.io`; `ssh -p 29518 git@...`.
- `www.mintpsicologia.es`: HTTPRoute with no backend, `RequestRedirect {scheme: https,
hostname: mintpsicologia.es, statusCode: 301}`.
- calypso-external-api (calypso tenant): `HTTPRouteFilter.urlRewrite.path.replaceRegexMatch` with the
  nginx regex; `BackendTrafficPolicy.rateLimit` `type: Local`, `mergeType: StrategicMerge`. A
  local limit is per route per proxy pod, not per client IP like nginx: size it
  (20 rps x 5 burst x proxy pods) and add a `clientSelectors` source-IP rule if per-IP limiting
  matters.

**14. Calypso tenant: ext auth, header strip, runner listener** (hand-back findings,
2026-11-09)

- Web auth is `SecurityPolicy.extAuth.http` to the tenant oauth2-proxy (decision A): EG `extAuth`
  has `pathOverride`, so the original request path is not forced onto the auth service. A browser
  gets the sign-in redirect and API clients a 401 from oauth2-proxy itself: its `--api-route` regex
  (flag singular, matched against path plus query, RE2 so no lookahead) picked the 401 paths for
  `/api`, which fixed the host diff (302 vs 401).
- Strip client-sent identity headers on the listener with
  `ClientTrafficPolicy.earlyRequestHeaders.removeOnMatch` for `X-Auth-Request-*`; the extAuth
  `headersToBackend` then adds the real values.
- Cilium egress toward Envoy (runner policy, any hairpin after P5.2): allow ports 10443 and 10080,
  the container ports the Service ports 443 and 80 map to; rules on 443/80 never match.
- Runner listener for Phase 5/6 (replaced the bridge in one change, done 2026-11-10): listener
  `https-runners-staging-forkline-dev`, HTTPS Terminate, certificate `*.app.staging.forkline.dev`,
  `allowedRoutes` only from namespace `calypso-runners`, plus an optional internal test listener.

## Strategy: why side by side

|                                     | Side by side (chosen)                                                                 | Big bang, Envoy takes `.1`/`.4`                                         |
| ----------------------------------- | ------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| Per-app testing before real traffic | full: `curl --resolve`, `ssh -p 29518`, browser with `/etc/hosts` against `.13`/`.14` | none in place                                                           |
| Switch                              | two single moves (internal, external), each with a seconds-long rollback              | everything at once                                                      |
| Rollback                            | revert one change; nginx is still running                                             | revert git and wait for Argo, while ArgoCD/Vault/idm may be unreachable |

### Expected unavailability

| Service                                        | When                                 | How long                                                                                                  | Why                                                   |
| ---------------------------------------------- | ------------------------------------ | --------------------------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| internal names                                 | internal switch (Phase 4)            | none in practice: clients that cached `.1` (Cloudflare TTL, 300s auto) keep reaching nginx, still running |                                                       |
| all external hosts                             | pfSense P5.1 apply                   | seconds (filter reload); open connections keep their pf state to `.4` and nginx until they close          |                                                       |
| LAN clients on overridden names                | pfSense P5.2 (unbound restart)       | ~1-2 s DNS blip; cached answers keep hitting `.4` (still served)                                          |                                                       |
| forgejo SSH (29518)                            | pfSense P5.1                         | same seconds; open SSH sessions continue on `.4`                                                          | moves with 80/443                                     |
| everyone using auth                            | first visit after their app's switch | one re-login                                                                                              | oauth2-proxy cookie replaced by the Envoy OIDC cookie |
| mosquitto (.9/.10), coturn, qbittorrent, unifi | never                                | 0                                                                                                         | own VIPs and NAT rules, not on the ingress path       |

## pfSense change plan

Manual in the pfSense UI by the owner; each change has its verify and rollback. Read-only checks
can be run by an agent (`ssh pfsense.grigri`, show-only commands).

| #        | When                 | Change                                                                                                                                                                                                                         | Verify                                                                                                                         | Rollback              |
| -------- | -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------ | --------------------- |
| P0.1     | Phase 0              | Export the cluster-relevant config (tables above) into `docs/network/pfsense.md`                                                                                                                                               | committed                                                                                                                      |                       |
| P0.2     | optional, any time   | FRR neighbor `192.168.192.11` (k8s-amd64-1): route-map `allow-all` in/out, `next-hop-self`, `allowas-in` like grigri/prusik; update `docs/deployment/cilium-bgp-control-plane.md`. Hygiene only, not needed for this migration | `vtysh -c 'show ip bgp summary'` shows prefixes, not `(Policy)`                                                                | remove the route-maps |
| P1.1     | Phase 1, optional    | Aliases `k8s_internal_gateway` = .13, `k8s_external_gateway` = .14 (documentation)                                                                                                                                             | `pfctl -t <alias> -T show`                                                                                                     | delete                |
| P1.2     | Phase 1              | nothing else: BGP `allow-all` accepts the new /32s, LAN-side interfaces already pass to the VIP range                                                                                                                          | `vtysh -c 'show ip bgp 192.168.193.0/24 longer-prefixes'` has .13 and .14                                                      |                       |
| P4.1     | **internal switch**  | Unbound custom options: `local-data: "k8s.grigri A 192.168.193.13"` (or delete both lines if nothing uses `k8s.grigri`; only a doc mention found). **Status 2026-11-10: done, the owner changed it to `192.168.193.13` (2026-11-09/10)**                                                                              | `drill k8s.grigri @192.168.192.1`                                                                                              | restore `.1`          |
| **P5.1** | **external switch**  | Firewall > Aliases > `k8s_external_ingress`: `192.168.193.4` -> `192.168.193.14`. Retargets the WAN port forward (80, 443, 29518), its WAN pass rule and reflection on every interface                                         | from mobile data: `curl -I https://git.grigri.cloud`, `ssh -p 29518 git@git.grigri.cloud`; `pfctl -sn \| grep 29518` shows .14 | alias back to .4      |
| **P5.2** | **external switch**  | DNS Resolver host overrides `freshrss.grigri.cloud` (28 aliases), `app.staging.forkline.dev` (4), `mintpsicologia.es` (www): `.4` -> `.14`. IP only, no list cleanup in this window                                            | `drill idm.grigri.cloud @192.168.192.1` = .14, also from a pod                                                                 | IPs back to .4        |
| P5.3     | end of external soak | Diagnostics > States: kill remaining states to `192.168.193.4`                                                                                                                                                                 | `pfctl -ss \| grep -c 192.168.193.4` = 0 (**done 2026-11-10 ~08:20 UTC, owner**)                                               | n/a                   |
| P6.1     | Phase 6              | Point the port forward at a new `k8s_external_gateway` alias, then delete `k8s_external_ingress` (procedure: G5). **Done 2026-11-10 (owner)**                                                                                | rule shows the new alias                                                                                                       |                       |
| P6.2     | Phase 6              | Override list cleanup: drop dead names (gitea, jackett, accounts, auth-kanidm, auth.staging.forkline.dev; gitlab and isidoro still have routes), add missing external names (mcp, photos, ...); then remove the hermes hostAliases (procedure: G5). **Done 2026-11-10 except `auth.staging`; hostAliases pending** | `drill mcp.grigri.cloud` = .14 from a pod                                                                                      |                       |
| P6.3     | Phase 6              | Update `docs/network/pfsense.md` and `docs/conventions/bandwidth-protection.md`                                                                                                                                                |                                                                                                                                |                       |

## Implementation Plan

Each phase ends at a gate. Do not start the next phase until the gate passes.

### Phase 0 - Pre-flight (no cluster changes)

1. pfSense P0.1 export.
2. Confirm `.13`/`.14` free on the cluster side (`kubectl get svc -A` LB IPs) and record them.
3. DNS map: `dig` every internal ingress host against `1.1.1.1` (expect Cloudflare `.1`), list
   every Cloudflare record under `internal.grigri.cloud` and `staging.internal.forkline.dev`
   that does **not** point at `.1` (LB services such as `ldaps.idm.internal` = .8; they must not
   move), and resolve from a pod `idm`, `git`, `vault.internal`, `s3.internal`, `auth`, `mcp`.
4. Confirm the internal switch mechanism works on the forkline ingress-nginx chart: the
   controller flag `--publish-status-address` (chart `controller.publishService.enabled: false`
   - `extraArgs`) makes every `nginx-internal` Ingress report that address in its status, which
     is what external-dns publishes. Check with `helm template` and the chart source.
5. Inventory ingress TLS secret consumers: for every ingress `tls.secretName`, check nothing
   else mounts or references it (kanidm LDAPS first). Any hit gets an explicit `Certificate`
   before Phase 6 removes its Ingress.
6. Find the owner of the `isidoro`, `isidoro-keycloak`, `mcp-gateway` Ingresses.
7. Publish the listener contract to the calypso tenant (owner action) so it writes routes against it.
8. Verify the remaining assumptions (done 2026-11-09, see Phase 0 findings; the Cilium BGP
   `Local` advertisement is verified by the Gate 1 roll test):
   - Cilium BGP advertises a `Local` VIP only from nodes with a ready local endpoint: Gate 1;
   - external-dns `gateway-httproute`: the annotation filter applies to routes, `target` is read
     only from the Gateway;
   - Gateway API channel bundled with the pinned `gateway-helm`: v1.6.1 experimental, but the
     CRDs come from `gateway-crds-helm`;
   - Argo CD 3.6 health checks for Gateway API kinds: none for TCPRoute, UDPRoute,
     ReferenceGrant, EnvoyProxy, HTTPRouteFilter;
   - which upstream charts in group B support `HTTPRoute` natively: table in the findings;
   - Kanidm with Envoy Gateway OIDC: per-client issuer/JWKS, PKCE S256 accepted (recipe 1);
   - `queryParams` regex matching: supported (full match), confirm in the radarr spike.

**Gate 0:** met except the contract publication to the tenant (owner action, does not block Phase 1): pfSense
export committed, DNS map recorded here, publish-status-address confirmed.

### Phase 1 - Platform (both gateways live, no app traffic)

Commits, in order, each synced and checked before the next:

1. `envoy-gateway: Add Envoy Gateway controller and Gateway API CRDs` (`gateway-crds-helm` and
   `gateway-helm` v1.9.3, experimental channel, ServerSideApply, Renovate hints, Backend and Lua
   enabled, Envoy image pinned). Restart the Argo CD application controller if it keeps reporting
   unknown kinds after the CRDs land.
2. `envoy-gateway: Add internal and external gateways` (GatewayClass, 2 EnvoyProxy with the
   nginx placement, 2 Gateways on `.13`/`.14` with the listener table, Certificates, HTTP->HTTPS
   redirect route, gateway-wide ClientTrafficPolicy and BackendTrafficPolicy).
3. `git: Add forgejo SSH TCPRoute on the external gateway`.
4. `envoy-gateway: Add monitoring` (ServiceMonitor/PodMonitor, dashboards, alerts mirroring the
   three nginx-external ones on Envoy metrics for both gateways; external tracing to the
   otel-collector, new service name added next to `nginx-external` in otel-collector, Loki and
   Tempo configs).
5. `external-dns: Add gateway-httproute and crd sources and forkline.io`.
6. `cert-manager: Add ZeroSSL ClusterIssuer for forkline.io` (Forkline Remote; needs the owner's EAB
   credentials in Vault, can trail).
7. `http-echo: Add HTTPRoutes on both gateways` (smoke test target).

pfSense: P1.1 (optional).

**Gate 1:**

- both Gateways `Programmed=True` with the right address; pfSense learns .13 and .14 via BGP (done, step 2);
- `curl --resolve http-echo.internal.grigri.cloud:443:192.168.193.13 ...` and the external
  equivalent: 200, valid wildcard cert, h2, HSTS and security headers, no `Server`; `http://`
  redirects;
  **done 2026-11-09 (step 7):** 200, valid Let's Encrypt wildcard (`*.internal.grigri.cloud` /
  `*.grigri.cloud`), ALPN h2, HSTS plus the security headers, no `Server`, `http://` 301 to the
  https URL, on both VIPs;
- `ssh -p 29518 -o HostKeyAlias=git.grigri.cloud git@192.168.193.14` authenticates with the same
  host key as through nginx; **done 2026-11-09 (step 3):** identical host keys and authentication
  on `.14:29518`;
- http-echo sees the real LAN client IP: **done 2026-11-09:** `ip` and `x-forwarded-for` are the
  client's own address (routed LAN, no SNAT) on both VIPs;
- no-SNI behaviour (recorded, not a gate): Envoy `.13` and `.14` reset the TCP connection on a
  ClientHello without SNI (`errno=104`, no certificate); nginx `.4` and `.1` answer with the
  self-signed "Kubernetes Ingress Controller Fake Certificate" and a 404. Nothing in the
  migration depends on the nginx behaviour; revisit only if a health check or client connects by IP;
- roll test: continuous `curl` against both VIPs during `kubectl rollout restart` of each Envoy
  deployment, zero failures (or a measured gap, tuned before going further); **done 2026-11-09**
  (pod-template roll through git instead of `rollout restart`, 0 failures, see step 4 notes);
- metrics in Grafana, a test trace in Tempo; **done 2026-11-09** (step 4 notes);
- Forkline Remote gate G11 on this deployment (wildcard `TLSRoute` matches two labels, passthrough coexists
  with the HTTPS listeners, h2 still negotiated on `https-grigri-cloud`); **done 2026-11-09 (step
  8, evidence in the steps 8 and 9 notes):** same certificate and same response through the bridge
  as directly via `.4`, two-label SNI passes through, h2 on `https-grigri-cloud` and
  `https-wildcard-staging-forkline-dev`, terminating hosts never reach passthrough.

**Phase 1 closed 2026-11-09** except step 6 (ZeroSSL ClusterIssuer, owner credentials) and P1.1
(optional pfSense). Neither blocks Phase 2.

Rollback: delete the app dir; nothing depends on it.

### Phase 2 - Pilot and patterns

Goal: settle the route pattern per definition style (A, B, C) and the auth pattern before
scaling. Same per-app procedure as Phase 3.

- A, no annotations: `firecrawl`; C raw: `rsshub`;
- A, auth with group check and identity headers: `esphome` and `http-echo` (Kanidm client,
  `groups` authorization, `claimToHeaders`, spoof test);
- auth skip: `navidrome` (`/rest`, `/share`);
- B chart values / CR: `hubble` (cilium values), `vault` (operator CR, `BackendTLSPolicy`);
- self-signed backend: `unifi` (EG `Backend` with TLS skip-verify);
- the kanidm route itself first (before any OIDC policy), then one Lua request case (`radarr`)
  and the Lua body rewrite (`navidrome`), to prove `EnvoyExtensionPolicy` early.

Write the per-app procedure into `docs/conventions/` (replaces the nginx snippet in `helm.md` /
`deploying-new-apps.md`).

**Gate 2:** every pilot passes the per-route checklist on both VIPs; auth: login, 403 for a user
outside the group, logout, skip paths open.

Gate 2 auth status (2026-11-09):

- [x] unauthenticated redirect with the right authorize parameters (all four apps, both VIPs)
- [x] forged cookies / bearer / spoofed identity headers rejected (302), skip paths open and strip
      spoofed identity headers (navidrome, radarr), skip boundaries identical to nginx
- [x] logout clears the Envoy cookies (no Kanidm end-session: next request re-logs silently)
- [x] client secret and HMAC delivered (bogus-code exchange reaches Kanidm's code check)
- [ ] **owner**: interactive login per app through the VIPs (login itself done 2026-11-10 after
      the cookie size fix, see G3; the checks listed here are still open) (throwaway Chromium profile with
      `--host-resolver-rules`, command in the procedure doc): 200, `x-auth-request-*` values in
      the http-echo JSON, a client-sent `X-Auth-Request-Preferred-Username` not echoed (copy the
      Cookie header into a `0600` file, `curl -H @file -H 'X-Auth-Request-Preferred-Username:
      spoofed'`), navidrome logs in the same user as today and `/app/#/login` lands on `/`
      (Lua), esphome log websocket held longer than 60 s, radarr UI
- [ ] **owner**: refusal for a person outside the group: a test person in no scope map group is
      refused by Kanidm at `/ui/oauth2` (create and delete it by hand). The Envoy 403 itself needs
      a token without the allowed SPN: after the login test, a temporary http-echo commit that
      allows only a non-existent group SPN must answer 403 `RBAC: access denied`, then revert
- [ ] **owner**: every member of `esphome-users` / `radarr-users` is also in a
      `k8s-oauth2-proxy` scope map group today (nginx needs both, the new clients only the app
      group); otherwise the new path admits someone nginx refused

### Phase 3 - App by app (no traffic moves)

Per app, in one PR (or one per gateway if it is easier to review):

1. internal route (`parentRefs: internal`, `sectionName` from the contract) with the app's
   policies. **No external-dns annotation yet** (internal records must not flip app by app).
2. verify against `.13`: `curl --resolve <host>:443:192.168.193.13`, browser with an
   `/etc/hosts` entry, the per-route checklist, the app's special case recipe.
3. external route (`parentRefs: external`) with the definitive external-dns annotations
   (`enabled` only on the route; the `target: grigri.cloud` annotation lives on the external
   Gateway, see Open Items): safe now, because external records are CNAMEs to the apex and do
   not change.
4. verify against `.14` the same way, from the LAN.
5. NetworkPolicies: if the app, or the namespace it lives in, has a policy that admits the nginx
   namespaces (grep `ingress-nginx` in the app and `kubectl get netpol,cnp -n <ns>`), it must
   also admit the Envoy proxies (namespace `envoy-gateway`, labels
   `app.kubernetes.io/name=envoy`, `app.kubernetes.io/component=proxy`,
   `gateway.envoyproxy.io/owning-gateway-name=<gateway>`) **before** step 2: a missing rule
   shows as 503 `UF` only on the Envoy path. Egress policies of pods that call hairpin names
   (resolving to `.14` after P5.2) need the same rule, on the container ports **10443/10080**, not
   443/80.
6. tick the app in the tracking list below. The Ingresses stay untouched.

Order: plain apps, then timeouts/body, then auth, then snippets, then the control-plane names
(argocd, vault, s3/minio, kanidm, oauth2-proxy-dependent apps last).

Tenants (in parallel, against the contract; per-app table, DNS rules and what
landed in [Tenant apps on grigri](#tenant-apps-on-grigri-calypso-isidoro)): the calypso tenant
calypso web/api/external-api/landing, oauth2-proxy, keycloak (+ admin), vault, gitlab; the isidoro
tenant isidoro and isidoro-keycloak (+ admin). The calypso tenant promotes its `grigri.cloud`
environment to production, so its routes live in environment-specific files; external tenant routes carry **no**
external-dns annotation, and the Keycloak NetworkPolicies must admit `envoy-gateway` before
those routes can be verified. Ours (both deployed in Phase 1): the bridge `TLSRoute` for runners
(replaced by the runner HTTPS listener on 2026-11-10) and the internal `*.isidoro.grigri.cloud` listener.

Tracking list (fill during Phase 3): one row per app, columns `internal route` / `verified .13` /
`external route` / `verified .14`.

| App | Internal route | Verified .13 | External route | Verified .14 | SHA | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| mintpsicologia | yes (chart-native `wordpress.httpRoute`) | yes | yes (`mintpsicologia.es`, `www` 301) | yes | `668fcd9b4` | No dependency switch needed: `helm dependency build` resolves `wordpress 34.2.6` from `charts.bitnami.com` today (slow, about 2 min, pulls the OCI artifact). Rendered manifests unchanged apart from the three routes. No external-dns annotation. `www` 301 keeps path and query. 12 MB POST identical. |
| argocd | yes (chart-native `server.httproute`) | yes | yes (`/api/webhook` only) | yes | `7d15505c7` | No `grpcroute`: the Service port has no h2c appProtocol, native gRPC answers 404 on nginx and Envoy alike, grpc-web identical (CLI needs `--grpc-web` as today). Authenticated UI, SSE and websocket paths not exercised (the CLI token in the agent environment was expired). Webhook: same status on `.14` and `.4`, prefix boundary `/api/webhookx` 404 on both. |
| oauth2-proxy | no (n/a) | n/a | yes (chart-native `gatewayApi`, `PathPrefix /oauth2`) | yes | `153a0be5b` | `/oauth2/start`, `/sign_in`, `/auth`, `/userinfo`, `/ping` identical on `.14` and `.4` (302 to Kanidm with the same query, 401, 404 outside `/oauth2`). |
| mcp-gateway | n/a | n/a | yes (raw `HTTPRoute`, `mcp.grigri.cloud`) | yes, unauthenticated only | `d9be46f5e` | CNP admits the `external` proxies on 3000 next to the nginx rule. `/grafana/mcp`, `/context7/mcp` 401 with the same body, RFC 9728 metadata 200 identical on `.14` and `.4`. An authenticated MCP initialize and a stream longer than 60 s were not run (no token). `apps/hermes` hostAliases pin `.4` and move with the P5.2 commit. |
| mcp-gateway-admin | yes (app-template `route:`) | yes, unauthenticated only | n/a | n/a | `16c9e24d8` | CNP admits the `internal` proxies on 3000 next to the nginx rule. No backend route is enabled on the admin plane, so every path is the app's 404 on both VIPs. |
| wallabag | n/a | n/a | yes (app-template `route:`, `wallabag.grigri.cloud`) | yes | `d77d13fec` | server-snippet `$args ~* "PHP_SESSION_UPLOAD_PROGRESS"` is a Lua `EnvoyExtensionPolicy` on the single route (case-insensitive substring of the raw query, tested with `lua5.4`): 403 on `?PHP_SESSION_UPLOAD_PROGRESS=x` and `?a=php_session_upload_progress`, `/login` 200 (6309 B) identical on `.14` and `.4`. A `queryParams` route would only match a whole param name, hence Lua. The 403 has an empty body (nginx sent its 146 B HTML page). |
| readest | yes (`readest.internal`, app-template `route:`) | yes | yes (`readest.grigri.cloud`) | yes | `c297d5dd4` | Per host: a main route (`/auth/v1` and `/rest/v1` `ReplacePrefixMatch /`, `Exact /callback` 301 `ReplaceFullPath /auth/v1/callback` query kept, catch-all to the client) and `*-authorize` (`Exact /auth/v1/authorize` + `ReplaceFullPath /authorize` + Lua redirect, absolute `Location` like nginx, first `redirect_to` raw, default the public callback). 20 paths identical on both hosts (302 targets, 400/404/200 bodies, `/callback/` 308, `/auth/v1x`, `/restx`); only the redirect body differs (empty vs nginx's 138/162 B page). nginx matched the auth/rest regex case-insensitively (`/AUTH/V1/...` reached the auth service); Gateway API paths are case-sensitive (stricter, accepted). A 30 MB POST to `/rest/v1` fails on both (nginx 502, Envoy 503 `UC`: PostgREST closes the connection), smaller bodies identical. Full login in the browser not run (owner, Gate 2). |
| kroki | yes (`kroki.internal`) | yes | yes (`kroki.grigri.cloud`) | yes | `d352cc56c` | Recipe 6 with a sidecar: `nginxinc/nginx-unprivileged:1.31.7-alpine` (container `cache`, port 8080, config in a ConfigMap, 300 MiB tmpfs cache at `/var/cache/kroki`, memory limit 512 MiB) proxying `127.0.0.1:8000` with the same `static-cache` settings (`proxy_cache_key $scheme$proxy_host$request_uri`, lock, `use_stale updating`, `valid 200 7d`, `expires 7d`, `X-Cache-Status`). Routes point at the new Service `kroki-cache:8080`; the Ingresses still use `kroki:8000` and nginx's own cache. Config tested in Docker (read-only rootfs, uid 1001). Live: first GET MISS, then HIT (83 ms vs 1.0 s), `Cache-Control: max-age=604800` and `Expires` as on nginx, no `Server`, `/health`, `/`, a 400 and a 404 identical, POST diagram (not cached) 1971 B on both. Default `client_max_body_size 1m` in the sidecar equals the Ingress default. |
| minio | yes (`s3.internal`, `mc-s3.internal`, raw) | yes | n/a | n/a | `416bbe61a` | S3 route + route BTP `streamIdleTimeout: 3601s` (`StrategicMerge`, config dump: route `timeout 0s`, `idle_timeout 3601s`, connect 5 s), console route; no compression. Signed `ListBuckets` (rclone remote credentials via `curl --aws-sigv4 --resolve`, read only, never printed) 200 with 4 buckets on `.13` and `.1`; anonymous `/minio/health/live` 200, unsigned `/` 403 `AccessDenied` XML identical; a signed GET of a 1.6 GB velero object at 100 kB/s ran 75 s on both without a cut; a client stalled 95 s resumed on both, and both transfers later ended with a reset (Envoy `UPE`, nginx reset; same on both, cause not investigated). Console paths identical. No write was done (no upload longer than 60 s). |
| s3-public | n/a | n/a | yes (`s3.grigri.cloud`, `mc-s3.grigri.cloud`, raw) | yes | `6504c8d10` | Same as minio on `external`; annotation `external-dns.kubernetes.io/enabled` only, no record change. 8 S3 paths (health, `/`, unknown bucket, HEAD) and 5 console paths identical on `.14` and `.4`; anonymous only (no credentials). |
| cross-backups | n/a | n/a | yes (`cross-backups.grigri.cloud`, `mc-cross-backups.grigri.cloud`, raw) | yes | `2ecf5b3e7` | As s3-public (the external latency alert exclusion already matches `httproute/cross-backups/.*`). 8 S3 and 5 console paths identical on `.14` and `.4`; anonymous only. |
| nextcloud | n/a | n/a | yes (`nextcloud.grigri.cloud`, kustomize `resources/httproute.yaml`) | yes | `3c8f5ab27`, `2b2617a33` | One route, five rule groups: DavClnt `Exact /` redirect, caldav/carddav 301, `/.well-known` 301 (`ReplacePrefixMatch /index.php/.well-known`), 7 `PathPrefix` 404s, one regex 404 for `autotest\|occ\|issue\|indie\|db_\|console` and dotfiles (`HTTPRouteFilter` `directResponse`); `X-Powered-By` removed (the upstream sends it); BTP `streamIdleTimeout 3600s`, connect 60 s (copy-paste 3600 capped). **EG tries regex paths before prefix paths**: the first dotfile regex 404'd `/.well-known/webfinger`, fixed in `2b2617a33` by spelling "a dot not followed by `well-known`" in RE2 (no lookahead). about 45 paths identical (404 and redirect body sizes aside). Differences: redirects keep the query (nginx dropped it: `/.well-known/webfinger?resource=x`, `/.well-known/caldav?x=1`); `/robots.txt` reaches Nextcloud (nginx answered its own static 404, the snippet's `location` has no `proxy_pass`); `/` for a non-`DavClnt` client is the app's 302 `/login` (nginx's `location = /` falls through to the stub `/index.html`, 200); `/.well-known-foo` (no boundary) is no longer redirected. Unauthenticated PROPFIND 401 identical on `/remote.php/webdav/` and `/dav/`. A 30 MB unauthenticated PUT at 1 MB/s (h2 and HTTP/1.1, with and without `Expect`) is identical on `.14` and `.4` (401 after the full body, 28.0 s): nginx does not buffer here either (`proxy-request-buffering: off`). |
| bazarr | yes (app-template `route:`) | yes | yes (`route:`, OIDC) | yes | `03d8593b0` | Auth pattern as the pilots: one `KanidmOAuth2Client`, one `SecurityPolicy`, default Deny. Group check AND-ed with the oauth2-proxy scope map (marked parity block, claims ANDed, values ORed; RBAC in the config dump is `AND(<app>-users, OR(3 scope map groups))`). Client `bazarr` (scope map `bazarr-users`). `.internal` 200, same body (2556 B) on `.13` and `.1`. Unauthenticated `.14`: 302 to `/ui/oauth2` with `client_id=bazarr`, `redirect_uri`, scope `openid profile email groups`, S256; forged cookie, bearer, spoofed `X-Auth-Request-*` all 302; `/oauth2/logout` clears 5 cookies; bogus-code callback 401 and Kanidm `handle_oauth2_token_exchange` fails on the code (secret accepted). No `UF`/`URX`/`UC`, no external-dns change. |
| lidarr | yes (`route:`) | yes | yes (`route:`, OIDC) | yes | `86d480ce4` | Same as bazarr, client `lidarr` (`lidarr-users`). `.internal` 200 (1939 B) identical. |
| sonarr | yes (`route:`) | yes | yes (`route:`, OIDC) | yes | `a8c3622aa` | Same as bazarr, client `sonarr` (`sonarr-users`). `.internal` has no auth, so unpackerr's API key header path is unchanged: `/ping` and `/api/v3/system/status` with `X-Api-Key` 200 (`Sonarr 5.0.0.2941`), without 401, identical on `.13` and `.1`. |
| prowlarr | yes (`route:`) | yes | yes (`route:`, OIDC, timeouts) | yes | `1d7ef83e1` | Same as bazarr, client `prowlarr`. Route BTP `prowlarr-external-timeouts` (`StrategicMerge`, `streamIdleTimeout: 300s`, `connectTimeout: 60s`; nginx 300 connect capped per the procedure): config dump route `timeout 0s`, `idle_timeout 300s`, cluster `connect_timeout 60s`, `Merged=True`. |
| qbittorrent | yes (`route:`) | yes | yes (`route:`, OIDC) | yes | `5b11e6000` | Same as bazarr, client `qbittorrent`. `.internal` `/` (27719 B) and `/api/v2/app/version` identical on `.13` and `.1`. |
| searxng | yes (kustomize `resources/httproute.yaml`) | yes | yes (raw, OIDC) | yes | `a1bdbbb09` | Raw files (kustomize `helmCharts`). Client `searxng` (`searxng-users`, group already in `resources/kanidm-group.yaml`), `claimToHeaders` `X-Auth-Request-User` and `-Email` (nginx `auth-response-headers`, searxng does not read them). `.internal` `/healthz`, `/robots.txt` identical, `format=json` search 26 results on both. |
| hermes, hermes-2, hermes-3, hermes-4 | yes (`route:` `dashboard`, OIDC on the internal route) | yes (auth path) | n/a | n/a | `da100e95d`, `36cffe9ff`, `0ada00495`, `7aed20e35` | New client per instance, `hermes-envoy`, `hermes-2-envoy`, ... in a new template file: the existing `hermes*` clients are the dashboard's own login (redirect `/auth/callback`) and stay untouched. `hermes-users` is itself in the scope map, so no parity block (one group check). `hostAliases` untouched (Phase 5). `apps/hermes/tests/test_render_enable.py` now ignores the route, policy and client (they are not in its pre-feature baseline); all 5 test files pass. Pods not restarted. Backend behind the dashboard login not exercised (Gate 2). **Superseded 2026-12-17:** policies and `*-envoy` clients removed, they broke the dashboard's own login (`docs/troubleshooting/envoy-oidc-breaks-quoted-app-cookies.md`). |
| tanque | n/a | n/a | yes (raw, OIDC, `tanque.grigri.cloud`, `tanque-stream.grigri.cloud`) | yes (auth path, `/` redirect) | `b0b74dbe4`, `e697c0fb4`, `8fb103d4d` | **ExternalName Service is not a valid backend in EG** (`ResolvedRefs=False UnsupportedValue`, Argo Degraded): routes use two EG `Backend`s with the FQDN `tanque.iot.grigri` (ports 80, 1984), resolved and `healthy` in the proxy. Recipe 7: route `tanque-stream-root` (`Exact /`, no policy) + `HTTPRouteFilter` `directResponse` 302 with an absolute `Location: https://tanque-stream.grigri.cloud/stream.html?src=tcp_magic` (identical to nginx, still before auth); `/?a=1` redirects on Envoy but not on nginx (Gateway API `Exact` ignores the query). **Kaniop/Kanidm race:** the first client `tanque` was created while Kaniop hit both replicas (`404 NoMatchingEntries` on `oauth2_rs_origin`) and its Kubernetes Secret was rejected by both replicas (`Invalid OAuth2 client_id secret`, never self-healed). Fixed by a fresh client `tanque-envoy` (old one pruned by Argo): secret accepted by both replicas. Check each new client's secret on both replicas before trusting a callback. Backend request through auth not exercised (Gate 2). |
| home-assistant | n/a (`valetudopng.internal` only) | yes | yes (`hass.grigri.cloud`, `appdaemon.grigri.cloud`) | yes | `09a1e4b78` | `hass`: recipe 10, `Exact /api/prometheus` rule with `HTTPRouteFilter` `directResponse` 403 ahead of the catch-all (query ignored like nginx `=`; `/api/prometheus/` and `/API/prometheus` 404 on both, body differs: nginx HTML 146 B, Envoy `403 Forbidden`). `/`, `/manifest.json`, `/auth/providers` identical. Websocket `/api/websocket` through `.14` and `.4`: `auth_required` (`ha_version 2026.11.0`), both closed by Home Assistant itself after 10 s (auth timeout); a silent authenticated websocket over 60 s is still unproven (needs a token). Access log: three `101 DC` (the test client closing). `appdaemon`: OIDC, client `appdaemon` (`appdaemon-users`). `valetudopng.internal` `/api/map/image` 200, 19310 B identical. |
| esphome, radarr, navidrome, http-echo (parity retrofit) | n/a | n/a | n/a | n/a | `ab82475fb`, `e24f38326`, `647cec6f1`, `a9660b208` | esphome and radarr gain the parity block (config dump: `AND(<app>-users, OR(3 scope map groups))`, probes unchanged, radarr apiKey skip still 401 on both). navidrome (`navidrome-users` is in the scope map) and http-echo (no `allowed_groups`, the rule is already the scope map) need no behaviour change: comment-only commits. |
| antdroid | yes (`route:`) | yes | yes | yes | `4bfd9954e` | `/` 200 h2 38649 B identical on `.13`/`.1` and `.14`/`.4`, cert verifies, HSTS only, no `Server`; access log flags `-`; external-dns no change. |
| dawarich | yes (`route:`) | yes | yes | yes | `ff007c5fd` | `/` 302 `/users/sign_in`, sign-in page 118236 B identical on both proxies. |
| m-rajoy-api | yes (`route:`, listener `https-rajoy-internal-grigri-cloud`) | yes | yes | yes | `795a9a41a` (+ platform `025b184bb`) | **Two-label internal host** (`api.m.rajoy.internal`): `*.internal.grigri.cloud` does not cover it (nginx has per-host certs), so the internal Gateway got a listener `*.rajoy.internal.grigri.cloud` plus Certificate `rajoy-internal-grigri-cloud` (`m.rajoy.internal...` and `*.m.rajoy.internal...`). Handshake serves it, ALPN h2, verifies. `/` 404 (the app's own) identical. |
| m-rajoy-front | yes (`route:`, same listener) | yes | yes | yes | `c389369e9` | `/` 200 842 B identical on all four paths. |
| special-web | n/a | n/a | yes (`regalo.grigri.cloud`) | yes | `6cb2a2b87` | 200 741 B, 404 153 B, gzip request identical. |
| telegram-bot | yes (`route:`) | yes | yes | yes | `792a2b7e3` | `/` 200, `/nonexistent` 200, POST `/` 403 466 B: same on both. |
| freshrss | n/a | n/a | yes (`freshrss.grigri.cloud`) | yes | `32d4dc36f` | `/` 302 `/i/`, `/i/` 302 to Kanidm, `/api/` 200 1463 B identical. Only difference: the OIDC `redirect_uri` through nginx carries `:443` (`X-Forwarded-Port`), through Envoy it is exactly the registered `https://freshrss.grigri.cloud/i/oidc/` (Kanidm normalises, so both work). |
| jellyfin | yes (`route:`) | yes | yes | yes | `104585955` | `/health`, `/System/Info/Public`, `/web/` identical. A throttled (9 KB/s) ranged download of the 736 KB web bundle took 79.4 s on both and was not cut at 60 s. `/socket` upgrade 403 on both (needs a key): **held websocket and real playback not tested** (owner functional test). |
| ollama | yes (chart-native `ollama.httpRoute`) | yes | n/a | n/a | `65146cf99` | `/`, `/api/version`, `/api/tags`, `/v1/models`, `/api/generate` (unknown model, JSON error) identical. No model is pulled, so a long streaming response was **not** tested. The chart has no `annotations` key: the internal switch cannot add the external-dns annotation through chart values (needs a raw route then). |
| open-webui | n/a | n/a | yes (chart-native `open-webui.route`, no `httpsRedirect`) | yes | `927f2a1f9` | `/`, `/health`, `/api/config`, `/api/version`, static asset identical. socket.io websocket: 101 on both, the app itself closes an unauthenticated socket after 40 s on both (Envoy logs that as `UC`, the upstream closing, not a proxy fault): a >60 s held socket needs a logged-in session (owner test). |
| loki | yes (raw `resources/httproute.yaml`, `Ingress` untouched) | yes | n/a | n/a | `3d2279cf2` | `/ready`, labels, `/config`, LogQL query identical; `/loki/api/v1/tail` websocket upgrades (101) and streams on `.13` and `.1`. |
| monitoring (prometheus, alertmanager, grafana, prometheus-long-term) | yes (chart-native `prometheus.route.main`, `alertmanager.route.main`; raw for long-term) | yes | yes (`grafana.route.main`, `grafana.grigri.cloud`) | yes | `94a098980` | Chart `ingress` blocks kept. Readiness, buildinfo, a PromQL query (same answer on both), Grafana `/login`, `/api/health` and the Kanidm `generic_oauth` 302 (client `grafana`, same `redirect_uri`) identical. |
| atuin | yes (`route:`) | yes | yes | yes | `958f7ccfc` | `/`, `/healthz`, `/api/v0/me` identical; a 20 MB POST reaches the app (400) on all four paths (nginx external returned 502 once, 400 on the repeat); no body limit needed for the 1G annotation. |
| jellyseerr | n/a | n/a | yes (`forceRename: jellyseerr-external`) | yes | `e33a655d7` | Route `BackendTrafficPolicy` `jellyseerr-external-timeouts` (idle 1800s, connect 60s; the 600 s connect and send values are copy-paste). Config dump: route `timeout: 0s`, `idle_timeout: 1800s`, cluster `connect_timeout: 60s`. `/`, `/login`, status identical. |
| transcoder | yes (`forceRename: transcoder-internal`) | yes | n/a | n/a | `ae89c0ed8` | BTP idle 3600s, connect 60s (config dump confirms). Pages identical; no unauthenticated upload endpoint reads a body (404 early), so a throttled large upload is a **owner functional test**. |
| immich | yes (`forceRename: immich-internal`) | yes | yes (`immich-external`) | yes | `c7e7ab87c` | One BTP `immich-timeouts` targets both routes (idle 3600s, connect 60s; config dump confirms on both gateways, the internal cluster showed 5 s for a few seconds before the proxy applied it). `/api/server/ping`, version, config, `/api/users/me` 401 identical. `POST /api/assets` answers 401 before reading the body, so the large throttled upload (35G annotation) is an **owner functional test**. |
| git (forgejo) | n/a | n/a | yes (**raw** `templates/httproute.yaml` `git-forgejo`, not chart-native) | yes | `c60567272` | The chart fails to render with `ingress.enabled` and `httpRoute.enabled` together, and `httpRoute` would rewrite `server.DOMAIN` (a restart). So a raw route plus BTP `git-forgejo-timeouts` (idle 3600s, connect 60s; config dump confirms); SSH TCPRoute untouched and still Accepted. No Forgejo restart (count 7 before and after). Smart HTTP `info/refs` and `git ls-remote` (unknown repo, no public repos exist) give the same 404 on `.4` and `.14`; push/clone of a real repo needs credentials (owner test). |

**Gate 3 (before any switch):**

- every Ingress in the cluster, **tenant ones included** (10 calypso tenant, 3 isidoro tenant, plus the WIP
  `mcp-fixture`), has a route on the matching gateway, verified (compare
  `kubectl get ingress -A` hosts against `kubectl get httproute -A` hosts with a script; the
  runner hosts are covered by the runner listener, bridge until 2026-11-10);
- scripted diff of every host: `curl -sk -o /dev/null -w '%{http_code} %{redirect_url}'` with
  `--resolve` to the nginx IP vs the Envoy IP, identical;
- functional list from the LAN against the Envoy IPs: nextcloud sync (WebDAV), immich mobile
  upload of a large video, `git push` over HTTPS and SSH, `mc ls` against s3-public, Home
  Assistant app (websocket), jellyfin playback, navidrome Subsonic client, calypso login and SSE
  stream, one runner host through the runner listener, calypso-external-api returns 429 over 20 rps,
  calypso `/api` skip paths open and the rest behind auth, Keycloak login on `idm.staging` and
  `idm.isidoro` (checks the NetworkPolicy fix), gitlab clone and push over HTTPS (large body,
  3600s), an isidoro streaming completion longer than 60 s, the Vault UI on
  `vault.staging.internal.forkline.dev`;
- tenant prerequisites of the Gate 3 column of the tenant table are done (NetworkPolicy fixes,
  `BackendTLSPolicy`s, decisions A and C), and the existing blackbox probes for
  `app.staging.forkline.dev` and `api.staging.forkline.dev` pass against the Envoy path;
- no `UF`/`URX` response flags in Envoy access logs;
- prepared, unmerged: the internal switch commit (since executed, see Phase 4), the hermes
  hostAliases/tests commit (`.4 -> .14`), and the commit removing the external-dns annotations
  from the nginx-external Service (the last two are Phase 5 commits, still not pushed).

**Phase 3 closed 2026-11-09:** every homelab Ingress host has an Envoy route (tracking list above),
and the tenant hosts are done too (calypso and isidoro tenant routes landed, see the tenant section).

**Gate 3 results:**

- Scripted host diff `scripts/eg-host-diff.sh` (`5ed6e15c2`): read-only, one unauthenticated GET
  per Ingress host and path to the nginx VIP and the Envoy VIP (`--resolve`), verdicts SAME,
  SAME-AUTH (both sides redirect into the auth flow), DIFF, ENVOY-MISSING (`ENVOY-OK` with
  `--envoy-only`); flags `--envoy-only`, `--context`, `--delay`. Result before the tenant work: 77
  SAME, 23 SAME-AUTH, 6 tenant hosts ENVOY-MISSING (since added); no new differences after the
  tenant routes and again after Phase 4.
- DIFFs accepted as known differences: port 80 redirect 301 (nginx) vs 308 (Envoy); empty bodies on
  Envoy 404, 403 and redirects; nextcloud `/`, query-string handling and `robots.txt` (tracking
  list); readest case-sensitive paths; tanque `/?a=1`; Envoy rejects headers with underscores
  (Open Items, one entry).
- Calypso `/api` 302 vs 401 was fixed through the tenant oauth2-proxy `api-route` (recipe 14).
- Checks that need credentials, a client or a held connection stay owner functional tests where the
  tracking list says so.

### Phase 4 - Internal switch (one move)

Same DNS mechanism as today: external-dns publishes internal names to Cloudflare from the
Ingress status. The switch makes the internal controller **report `.13`** instead of its own LB
IP, so external-dns rewrites every internal record in one sync. nginx-internal keeps running on
`.1` and serving clients with cached answers.

1. Pre-checks: break-glass ready (`kubectl port-forward` to argocd-server and vault), Envoy
   internal pods ready.
2. Merge `ingress-nginx: Publish the internal Envoy gateway address` (`publishService.enabled:
false`, `--publish-status-address=192.168.193.13`). This changes the status address of
   the calypso tenant's `*.staging.internal.forkline.dev` and the isidoro tenant's internal Ingresses too, but their
   Cloudflare records use the alpha key and **do not follow it**: the three frozen internal names
   (`idm.staging.internal`, `vault.staging.internal`, `idm-internal.isidoro`) flip only when
   the tenant route carries the non-alpha annotation in this window (tenant commits, see Executed
   and the tenant section). Verify them in step 4 against `.13`.
3. pfSense P4.1 (`k8s.grigri`; done by the owner, `.13`).
4. Verify: `kubectl get ingress -A` internal ones show `.13`; external-dns log shows the
   updates; `dig @1.1.1.1 argocd.internal.grigri.cloud` = .13; the records from the Phase 0
   exception list are unchanged; from a pod, `vault.internal`/`s3.internal` resolve to .13;
   External Secrets syncs (force one refresh), one backup job writes to minio, argocd and vault
   UIs, Grafana datasources (loki, prometheus-long-term) healthy.
5. Right after: `*: Publish internal routes in DNS` (external-dns annotation on all internal
   routes; same target `.13`, so no record changes; D7).
6. Watch 3-7 days: nginx-internal request rate goes to ~0 (residual = a client pinned to `.1`
   or a cached answer, find it).

Rollback: revert step 2 (records go back to `.1` within one external-dns interval + TTL) and
P4.1.

**Executed 2026-11-09** (the owner approved running it unattended):

- Step 2, commit `1d6e9da50` (`publishService.enabled: false`, `publish-status-address:
  192.168.193.13`): the nginx-internal Ingress statuses moved to `.13`; external-dns rewrote 41
  internal A records to `.13` at 23:15 UTC (DELETE+CREATE each, no errors); the LAN resolver caught
  up by 23:19 UTC.
- Step 5, commit `f1adb3e02`: `external-dns.kubernetes.io/enabled: "true"` on the 44 internal
  HTTPRoutes (ollama moved to a raw route `apps/ollama/templates/httproute.yaml`, chart
  `httpRoute.enabled: false`, since the chart has no annotations key). All Argo apps Synced Healthy
  by 23:24 UTC; external-dns made no A record change from it (ownership TXT only), so the routes
  own the records ahead of Phase 6.
- Tenant internal names (`idm.staging.internal.forkline.dev`, `vault.staging.internal.forkline.dev`,
  `idm-internal.isidoro.grigri.cloud`) moved to `.13` at 23:27 UTC through the tenant commits
  the tenants' own commits.
- Verification: every internal host on `.13` through real DNS; host diff shows no new differences;
  nginx-internal residual traffic zero; Envoy internal access logs show no upstream failure flags
  and no 5xx; ESO (87 ExternalSecrets Ready), Vault, Argo CD, Grafana datasources and the Velero
  BSL healthy; `s3.internal` serves sccache traffic through Envoy; no alert attributable. Not yet
  exercised: the weekly `rclone-sync` CronJobs to `s3.internal` (Thu/Fri 02:30 UTC).
- P4.1 (pfSense unbound `k8s.grigri` local-data pointing at `.1`): nothing uses it; the owner
  changed it to `192.168.193.13` (2026-11-09/10). Done.
- Phase 5 commits are prepared locally and not pushed: hermes `hostAliases` `.4` to `.14`, and the
  nginx-external Service external-dns annotations removed.
- Rollback reminder: revert `1d6e9da50` and `f1adb3e02`; external-dns is upsert-only, so records
  follow the nginx status again only for names the Ingress still owns; the tenant names need a
  manual reset.

**Gate 4 (running since 2026-11-09 23:27 UTC, watch 3-7 days before Phase 5):** nginx-internal near zero requests for 3+ days, no regressions.

### Phase 5 - External switch (one window, at pfSense)

Low-traffic time. The owner does the pfSense steps; an agent watches and verifies.

1. Pre-checks: Gate 3 diff script re-run against `.14`, external Envoy pods ready, nginx
   healthy (rollback target), tenant routes (calypso, isidoro) and the bridge `Accepted`,
   runner egress to the Envoy proxies in place on the container ports 10443/10080
   (before P5.2: the hairpin names resolve to `.14`), the WIP calypso `mcp` rules updated from `.4` to `.14`.
2. pfSense **P5.1** (alias `k8s_external_ingress` -> .14), apply.
3. pfSense **P5.2** (3 host overrides -> .14), apply.
4. Merge the prepared commits (hermes hostAliases/tests, nginx-external Service annotations
   removed; the `*.app.staging` wildcard record stays, `upsert-only`). In the same window the
   isidoro tenant publishes the `idm.isidoro.grigri.cloud` A record to `.14` (the one external
   tenant record that goes to `.14` only this way; as executed, through a `DNSEndpoint`); the
   Ingress keeps its alpha key until Phase 6.
5. Check that every OIDC `SecurityPolicy` is still `Accepted` (the explicit
   `authorizationEndpoint`/`tokenEndpoint` mean no discovery against the moved `idm.grigri.cloud`,
   so no controller restart is needed).
6. Verify from outside (phone on mobile data) and from the LAN: the Gate 3 functional list,
   OIDC login on argocd/grafana/forgejo/freshrss/dawarich (in-cluster OIDC clients reach idm
   through the override, now `.14`), argocd webhook delivery from GitHub, Argo still syncing
   the tenant manifests from `git.grigri.cloud` (the isidoro tenant is pulled from a third-party forge,
   unaffected), external-dns healthy, the Forkline Remote passthrough listener reachable on
   public 443, from a runner: `git` and `idm.staging.forkline.dev` reachable (egress
   rule), `idm.isidoro.grigri.cloud` resolves to `.14` and isidoro logins work.
7. Watch one week: Envoy 5xx/latency alerts; nginx-external request rate drops to bridge
   traffic only. Then P5.3.

Rollback: P5.1 and P5.2 back to `.4` (seconds), revert the hermes commit, and set the
`idm.isidoro.grigri.cloud` A record back to `.4` by hand (`upsert-only` never reverts it). Routes
stay in place.

**Executed 2026-11-10** (P5.1 and P5.2 by the owner at pfSense, the rest by an agent):

- Pre-window (06:40-06:50 UTC): homelab `67badb6dc` runner Certificates `app-staging-forkline-dev`
  and `internal-app-staging-forkline-dev` Ready and the internal verification listener
  `https-runners-staging-forkline-dev` Programmed; `2121ca476` hermes `hostAliases` to `.14`;
  the calypso tenant's runner change (a newer chart release, `exposure: both`,
  parentRefs external and internal, auth proxy sign-in settings; adds RBAC for httproutes and
  securitypolicies, ReferenceGrant `calypso/calypso-auth-proxy-runner-extauth`, BackendTrafficPolicy
  `calypso-runners/calypso-control-plane-runners`). Argo showed calypso Progressing while that
  BackendTrafficPolicy had no status (no runner routes yet); it became Healthy later.
- P5.1 (~07:04 UTC): alias `k8s_external_ingress` changed to `192.168.193.14` (21 rdr rules, 29518
  included, follow it).
- P5.2 (~07:05 UTC): the three host overrides (`freshrss.grigri.cloud` +28 aliases,
  `app.staging.forkline.dev` +4 aliases, `mintpsicologia.es` + www) changed to `.14`: 36 names on
  `.14`, 0 on `.4`. Lesson: the `app.staging.forkline.dev` override was missed on the first pass and
  caught by the post-check script (`overrides(.4)` count); keep that check in any future pfSense step.
- Verification: post-check ALL PASS; from an outside host 48 of 49 public hosts match nginx's status
  with valid TLS (the 49th, `idm.isidoro.grigri.cloud`, publishes a private IP and is LAN-only by
  design); Forgejo SSH 29518 shows the same host key from outside; argocd `/api/webhook` 400
  unsigned from outside and GitHub webhook deliveries 200 after the switch; websocket upgrade 101
  (Home Assistant); OIDC logins pass for Grafana, Forgejo, Dawarich (app OIDC clients, hairpin to
  `idm.grigri.cloud` via `.14`) and Navidrome (Envoy native OIDC, token exchange from the proxies to
  `idm.grigri.cloud` via `.14`, the previously untestable Envoy-to-own-VIP idm path, now verified);
  Envoy cluster `idm_grigri_cloud_443` 0 connect failures; no UF/UH/URX/UC flags; no new alert
  attributable to the switch.
- Post-window commits (07:20 UTC): homelab `b81237b22` nginx-external Service no longer publishes
  DNS; the isidoro tenant's DNSEndpoint `isidoro-keycloak/idm-isidoro`, A
  `idm.isidoro.grigri.cloud` to `192.168.193.14` (external-dns changed it at 07:21:53).
- P5.3, done (~08:20 UTC, owner): kill of the leftover pf states to `192.168.193.4`, deferred from
  the window until traffic on nginx-external decayed. State before it (07:48 UTC): nginx-internal had
  0 requests in the last hour and pfSense 0 states to `.1`; nginx-external had about one request
  every few minutes, all on connections opened before the switch (one HTTP/2 connection and one SSH
  29518 connection from a LAN workstation, a LAN Home Assistant app webhook, and an outside client
  with 6 old port-80 states), and 16 pf states to `.4`. Why those connections survived P5.1: pf
  keeps the rdr target of an existing state, and one HTTP/2 connection can carry several hostnames.
  Checked at 08:21 and again 5 minutes later: 0 states to `.4`, 0 to `.1`, 50 then 84 to `.14`, and 0
  non-probe requests on nginx-external in those 5 minutes. Gate 5 watch running (a few days); next is
  Phase 6, which needs the owner's yes.
- Runner bridge swap, done (07:25 UTC): a test runner `eg-runner-test` (repository test-forgejo, size
  basic) started with the forkline CLI got Ingress + HTTPRoute + SecurityPolicy (`pathOverride
  /auth/runner/<uuid>`, `failOpen: false`). Verified first through the internal verification
  listener (`.13`), then, after homelab `4b39c7d42` (external listener `tls-bridge-runners` replaced
  by HTTPS listener `https-runners-staging-forkline-dev`, TLSRoute `runners-bridge` removed,
  ReferenceGrant kept until Phase 6), on `.14` and from an outside host: Let's Encrypt
  `*.app.staging.forkline.dev` served by Envoy (no longer nginx's `runners-subdomain`); no
  credentials 302 to `app.staging.forkline.dev/oauth2/start?rd=...`; bad Basic credentials on
  `/api/info` 401; spoofed `X-Auth-Request-*` headers plus `?runner_id=` 401; a valid attach grant
  (from `forkline runner attach`) 200 JSON on `/api/info` and `/api/session`; SSE `/api/event` idle
  for 75 s not cut. Stopping the runner removed Deployment, Service, Ingress, HTTPRoute and
  SecurityPolicy. Post-check after the listener change: 49 external hosts still TLS-verified and h2.
  Note for test writers: the runner's OpenCode server serves its web app shell (`/`, any non-`/api/`
  path) with 200 to any request that passes the gateway, wrong Basic credentials included,
  identically on nginx and Envoy; the API is under `/api/` and is what must be checked for 401.
  Remaining runner items for Phase 6: switch calypso to `exposure: gateway-api` after the soak, then
  remove the ReferenceGrant in `ingress-nginx-external`, the `runners-subdomain` Certificate, the
  runner CNP nginx rules, the internal runner listener and its Certificate, and the `internal`
  parentRef (all in Phase 6 step 3).
- Known non-regressions seen in tests: `argocd.grigri.cloud/` is 404 on both (only `/api/webhook`
  is public; the UI is on `argocd.internal`); the Navidrome PWA manifest request is redirected to idm
  and blocked by CORS (cosmetic).

**Gate 5:** one week without regressions (waived 2026-11-10 by the owner: Phase 6 starts on the owner's go).

### Phase 6 - Decommission (both controllers together, D8)

Separate commits, in order:

1. Explicit `Certificate`s for any TLS secret found in Phase 0.5, then delete every `ingress:`
   block, raw Ingress template and chart `ingress.enabled` (grep templates for each removed
   values key so nothing falls back to a chart default). The tenants do the same in
   their environments (under the 2026-11-09 rule; `ingress.enabled: false`, Keycloak and Vault
   `spec.ingress` off, the orphan Vault Ingress deleted with the owner's yes). Gate it with
   `grep -rn 'nginx\|192.168.193.[14]'` over both tenant `grigri.cloud` environments (no hits left
   except the runner path until calypso is on `exposure: gateway-api`).
2. Remove `system/oauth2-proxy`, its Kanidm client and Vault paths (D3). This is ours only: the
   oauth2-proxy in the `calypso` namespace is the calypso tenant's and follows decision A in the tenant
   section.
3. Remove `system/ingress-nginx`. Remove `system/ingress-nginx-external` **only after** calypso
   runners use HTTPRoutes only (calypso `exposure: gateway-api`; the bridge listener itself was
   replaced on 2026-11-10); until then it serves runners only (it also needs the `runners-subdomain` Certificate and the runner network policy
   selector, both tenant-owned, to stay). The replacement is the runner listener of recipe 14.
   The same change also removes the calypso runner verification listener on the internal
   Gateway (`https-runners-staging-forkline-dev` on gateway `internal`) and its Certificate
   `internal-app-staging-forkline-dev` (both added by the homelab commit "envoy-gateway: Add
   runner certificates and internal runner listener", `67badb6dc`, on master). Before that, the
   calypso tenant drops the `internal` parentRef from its runner values and sets
   `exposure: gateway-api`. Owner decision 2026-11-10: the internal runner
   listener is kept during the migration but must be gone when ingress-nginx is removed. Then
   clean what Argo does not prune: IngressClasses, admission webhook configs,
   leader-election Leases, ClusterRoles, leftover Secrets.
   **3a. Stale DNS records (do before the removal in step 3). Done 2026-11-10: 12 A + 26 TXT deleted
   via the API with external-dns's token; zone backup taken; no A record at `.1`/`.4` left (see G4).** external-dns runs `upsert-only`, so
   a record whose Ingress was removed or renamed stays in Cloudflare forever (example:
   `grafana.internal.grigri.cloud`, Grafana's name until a 2023 rename, whose TXT owner record still
   names `ingress/monitoring/monitoring-grafana`). List every Cloudflare A record pointing at `.1` or
   `.4`: collect hostnames from git history with
   `git log -p --all | grep -o -E '[a-z0-9.-]+\.grigri\.cloud' | sort -u`, `dig +short <name> @1.1.1.1`
   each, plus the Cloudflare dashboard or API listing for names that were never in git. The owner
   deletes by hand the ones with no route, together with their `a-<name>` TXT ownership records.
   Checked 2026-11-10: these 13 names still resolved to `192.168.193.1` and had no Ingress or route
   (none resolved to `.4`); all are `<name>.internal.grigri.cloud`: `blackbox-exporter`, `freshrss`,
   `grafana`, `home`, `jackett`, `plex`, `rook-ceph`, `stump`, `sunshine`, `tdarr`, `tdarr-ui`,
   `transcorder`, `unpackerr`. The `grafana` record was being deleted the same day; re-run the check
   instead of trusting this list.
   Re-checked 2026-11-10 (later): 12 names (the 13 minus `grafana`, already deleted) still at `.1`,
   none at `.4`, none with a route or Ingress. When counting pf states to these VIPs anchor the
   match (`grep -E '192\.168\.193\.1[: ]'`): a substring grep for `192.168.193.1` also counts
   `.13`/`.14`.
4. Drop nginx references from NetworkPolicies (ours and the tenants': Keycloak
   NetworkPolicies, runner policy), otel-collector rules, Loki/Tempo configs, dashboards and
   alerts (including the isidoro edge alerts and the calypso landing analytics queries).
5. Docs: `AGENTS.md` tech stack, `docs/conventions/helm.md`, `deploying-new-apps.md` decision
   tree, README network section, `docs/network/pfsense.md`; an ADR for the Gateway API choice.
6. pfSense P6.1-P6.3.

**Gate 6:** zero Ingress objects (or only runner ones while calypso is on `exposure: both`), no
`nginx_ingress_controller_*` series once both are gone, no `.1`/`.4` in Cilium LB IPAM, all Argo
apps Synced/Healthy, no listener `https-runners-staging-forkline-dev` remains on the internal
Gateway, no Cloudflare A record points at `192.168.193.1` or `.4` (step 3a; met 2026-11-10).

**Executed 2026-11-10** (an agent, owner-approved, group by group with a check after each push):

- Baseline before group A: 94 hosts (every HTTPRoute host plus every Ingress host) probed over HTTPS and
  resolved at the public resolver; Gateways Programmed; no Argo app out of sync; 18 OIDC SecurityPolicies Accepted;
  LDAPS serial recorded. After every group the probe set was identical (same code and same address per
  host), Gateways Programmed, external-dns 0 errors, no Argo app out of sync.
- A (Ingress removal): `58adf599a` (kanidm, vault, mcp-gateway, mintpsicologia, tanque, argocd external,
  loki, monitoring, 4 `apps:` batches). The 65 ingress-shim Certificates went with their Ingresses, all remaining
  Certificates Ready; kanidm pods untouched, LDAPS serial unchanged. Lesson: removing `spec.ingress` from the
  Kanidm CR never reached the cluster (server-side apply keeps no last-applied annotation, so Argo sees no
  diff for a removed field). `a6f5952bc` (metadata annotation) forced one apply that pruned the fields
  Argo owned; the rest of `spec.ingress` belongs to older field managers and stays until the owner patches it
  out, so the operator's `kanidm/kanidm` Ingress is the one leftover. `198106c2b` corrects the comment.
- B: `84575f110` (oauth2-proxy). Application gone, its KanidmGroup and KanidmOAuth2Client gone, 18/18
  OIDC SecurityPolicies Accepted, OIDC hosts still 302 to the identity provider.
- C: `3d9e70f29`. Listener `https-runners-staging-forkline-dev` and Certificate
  `internal-app-staging-forkline-dev` gone from the internal Gateway (the external listener stays), all
  listeners Programmed, runner HTTPRoutes Accepted.
- D: `9a2d92a9a` (internal controller), `c0bb20e09` (external controller). Both Applications, the
  Services on `.1` and `.4`, IngressClasses, admission webhooks and ClusterRoles pruned; pfSense BGP no longer
  lists `.1/32` or `.4/32`; no `nginx_ingress_controller_*` series about 5 min after the pods went (they had
  0 req/s for 15 min before). Namespaces stay until the owner deletes them.
- E (references): `3569a30e4` through `198106c2b` (otel-collector rules, Loki and Tempo comments, scripts
  `eg-host-diff` removed and `gateway-check` compare dropped, mcp-gateway NetworkPolicy rules, stale comments).
  otel-collector rolled with no config errors, Loki answers, mcp-gateway Synced/Healthy with its NetworkPolicies.
  Envoy 5xx stayed at noise level (the only 5xx source was 30 s Loki query timeouts behind Grafana, which
  started before the push).
- Docs: `9f2b19e62` through `11a379314`.
- No rollback was needed.
- **Gate 6 result:** met except one Ingress: no `nginx_ingress_controller_*` series; no `.1`/`.4`
  Service or pfSense route; all Argo apps Synced/Healthy; no internal runner listener; no Cloudflare A record
  at `.1`/`.4` (public resolver spot checks of `idm`, `bazarr` and `antdroid` answer the public address).
  Ingresses left: `vault/vault` (orphan) and `kanidm/kanidm` (operator-owned, see A).
- **Owner-authorized cleanup done 2026-11-10** (an agent):
  - Kanidm CR `spec.ingress` removed by a one-time JSON patch. Cause: a stale `argocd-controller` `Update`
    managedFields entry from before the CR switched to server-side apply still owned the field, so SSA did
    not prune it; Argo CD's `ClientSideApplyMigration` only migrates `kubectl-client-side-apply`. The operator
    then deleted Ingress `kanidm/kanidm`. See `docs/troubleshooting/argocd-ssa-stale-field-manager.md`.
  - Orphaned operator-generated Ingress `vault/vault` deleted.
  - Namespaces `ingress-nginx`, `ingress-nginx-external` and `oauth2-proxy` deleted (leftovers only: Leases,
    admission Secrets, the nginx dashboard ConfigMap, default ServiceAccount, `kube-root-ca.crt`; no pods, PVCs
    or Argo Applications). No namespace stuck in Terminating.
  - Vault `secret/oauth2-proxy/cookie` metadata deleted (the path had no other keys; no repo reference left
    but this plan).
  - Cloudflare `auth.grigri.cloud`: the CNAME and its three external-dns TXT records (`auth`, `a-auth`,
    `cname-auth`, all owned by `ingress/oauth2-proxy/oauth2-proxy`) deleted through external-dns's scoped
    token, with a JSON backup first; `auth-kanidm` records untouched; the name no longer resolves at the
    public resolver, other names still do.
  - **Gate 6 fully met: 0 Ingress objects cluster-wide.**
- **Owner leftovers (all done, listed for the record):** `kubectl --context=grigri -n vault delete ingress vault`; remove the rest of
  `spec.ingress` from the Kanidm CR (`kubectl --context=grigri -n kanidm patch kanidm kanidm --type=json
  -p '[{"op":"remove","path":"/spec/ingress"}]'`, the operator then deletes its Ingress and the
  `idm-external-tls-certificate` Certificate follows); `kubectl --context=grigri delete ns ingress-nginx
  ingress-nginx-external oauth2-proxy`; `vault kv metadata delete secret/oauth2-proxy/cookie`; the public
  `auth.grigri.cloud` record (external-dns only upserts, it still resolves).

**Precondition check 2026-11-10** (read-only, before the owner's yes):

- Soak: Gate 4 ~1 day, Gate 5 ~3.5 h of 7 days. Envoy 5xx 24h: external 11/75.9k, internal 6/132k;
  no switch-attributable alerts; 0 certs not Ready, min expiry 30 days; probes clean except an IoT
  device. nginx: 0 requests in the last hour on both controllers (a burst of 3 requests on 36 hosts
  around 09:30 UTC, attributed to a `gateway-check.sh` run, not confirmed). Proxy restart on
  2026-11-09 ~20:50 UTC: no clean Envoy history before it.
- Cluster: Gateways Programmed (6 listeners internal, 8 external); all 108 route parent statuses
  Accepted/ResolvedRefs; all SecurityPolicy/BTP/CTP/BackendTLSPolicy Accepted; 92/92 Argo apps
  Synced/Healthy. Still present (Phase 6 removes them): 91 Ingresses (56 nginx-external, 35
  nginx-internal), `.1`/`.4` LB Services, internal listener `https-runners-staging-forkline-dev` and
  Certificate `internal-app-staging-forkline-dev`, ReferenceGrant `envoy-gateway-runners-bridge` in
  `ingress-nginx-external`.
- Step 1 blocker (plan: G1): of 94 Ingress-owned Certificates only `kanidm/idm-external-tls-certificate` is
  mounted by a pod (kanidm, also the LDAPS SAN; see `system/kanidm/templates/kanidm.yaml:77-83`):
  explicit `Certificate` first. Scan covered pod volumes/env and Gateway certificateRefs only (no
  Gateway certificateRef points at an Ingress-owned secret).
- Step 1 inputs (plan: G2): 7 raw Ingress templates (`apps/mcp-gateway/templates/ingress.yaml`,
  `apps/mintpsicologia/templates/external-ingress.yaml` (2), `apps/tanque/templates/ingress.yaml`,
  `apps/tanque/templates/stream-ingress.yaml`, `bootstrap/argocd/resources/ingress-external.yaml`,
  `system/loki/resources/ingress.yaml`,
  `system/monitoring/resources/long-term-metrics/ingress.yaml`); ~42 app-template `ingress:` blocks
  (no chart default, safe); upstream/operator blocks that need a `helm template` check for chart
  defaults: `apps/nextcloud/nextcloud.yaml`, `apps/rsshub/rsshub.yaml`, `apps/searxng/searxng.yaml`,
  `platform/minio/values.yaml`, `platform/git/values.yaml`, `system/monitoring/values.yaml`
  (grafana, prometheus, alertmanager), `bootstrap/argocd/values.yaml`,
  `system/kube-system/cilium-values.yaml` (hubble), `system/kanidm/templates/kanidm.yaml` and
  `platform/vault/templates/vault.yaml` (operator `spec.ingress`).
- Step 2 blocker (plan: G3): the Envoy `SecurityPolicy`s (bazarr, esphome, home-assistant, http-echo, lidarr,
  prowlarr, qbittorrent, ...) still authorize the Kanidm group `k8s-oauth2-proxy-users`, defined in
  `system/oauth2-proxy/templates/kanidm-groups.yaml`. Keep the group (move it out of
  `system/oauth2-proxy`, or rename it with the policies) before removing the chart. 17 Ingresses
  still carry the `auth.grigri.cloud` auth-url; every host has an OIDC SecurityPolicy (host-level
  check, not per path).
- Step 3: the only runner Ingress `calypso-runners/autonomous-runner-issue-603-09` predates the
  exposure switch and has no HTTPRoute: recycle it after `exposure: gateway-api`. Argo-unpruned
  leftovers found: IngressClasses `nginx-external`/`nginx-internal`; ValidatingWebhookConfigurations
  `ingress-nginx-admission`, `ingress-nginx-external-admission`; Leases
  `ingress-nginx-external/ingress-nginx-external-leader`, `ingress-nginx/ingress-controller-leader`,
  `ingress-nginx/ingress-nginx-leader`; ClusterRoles/Bindings `ingress-nginx`,
  `ingress-nginx-admission`, `ingress-nginx-external`; 2 Secrets; namespaces `ingress-nginx`,
  `ingress-nginx-external`, `oauth2-proxy`.
- Step 4 additions: `test/mcp-gateway/chart-checks.py` drift guards require the nginx CNP rules
  until Phase 6 (update with the CNPs), plus `test/mcp-gateway/route-checks.py`,
  `foundation-checks.py`, `jobs/verify-*.yaml`; `scripts/eg-host-diff.sh` and
  `scripts/gateway-check.sh` (compare against `.1`/`.4`, retire or repoint);
  `test/step_by_step_tests.sh:35` deploys `system/ingress-nginx`.
- Step 5 additions: `README.md:46`; `docs/network/ingress.md`; `docs/adr/index.md` has no Gateway
  API ADR yet.
- pfSense P6.2 inputs (plan: G5; read-only, 2026-11-10): 36 overrides, none at `.1`/`.4`. Dead (no route):
  `accounts`, `auth-kanidm`, `gitea`, `jackett` (`.grigri.cloud`) and `auth.staging.forkline.dev`
  (new). Keep `turn.grigri.cloud` (coturn, own VIP). `gitlab` and `isidoro` still have routes.
  External route names with no override (LAN clients go through NAT reflection): `cross-backups`,
  `http-echo`, `idm.isidoro`, `kroki`, `lidarr`, `mc-cross-backups`, `mcp`, `mc-s3`, `open-webui`,
  `photos`, `prowlarr`, `regalo`, `requests`, `s3`, `tanque`, `tanque-stream`, `telegram`
  (`.grigri.cloud`) and `staging.forkline.dev`. `mcp.grigri.cloud` resolves to the public address
  via pfSense today, so the P6.2 verify (`drill mcp.grigri.cloud` = .14) fails until the override is
  added. P1.1 aliases do not exist (P6.1: rename instead). pf states: 0 to `.1` and 0 to `.4`
  (exact-match count; a substring grep for `192.168.193.1` also counts `.13`/`.14`, so anchor it,
  e.g. `grep -E '192\.168\.193\.1[: ]'`). Watch pf for new `.1` states around the removal: clients
  of the stale `*.internal` records would show there.

**Tenant cleanup (2026-11-10 inventory)** Base files in the calypso environment are promoted to
production (`*/custom/*` is excluded from promotion), so all disables go in `custom/patches` or
`custom/resources`. Each item is tagged with its Phase 6 step. The step-1 gate grep (`grep -rn
'nginx\|192.168.193.[14]'`) is noisy on both environments (vendored charts, comments in the new
gateway files): review the hits instead of requiring zero.

The calypso tenant's `grigri.cloud` environment (all Ingresses have Accepted routes; 14 live
Ingresses, 13 HTTPRoutes):

1. [1] `apps/calypso`: disable `ingress` and `ingress.api` (`values.yaml:423`, `:460`) and
   `landingPage.ingress` (`:546`) in `custom/patches/values.yaml` (~:226-249, also drops the alpha
   keys and staging nginx annotations).
2. [1] `mcpFixture.ingress` (`custom/patches/values.yaml` ~:410): the Ingress is what carries
   `external-dns.kubernetes.io/enabled` for the `mcp-fixture` record (its HTTPRoute has no
   annotation): add the annotation to `httproute-mcp-fixture.yaml` or a `DNSEndpoint` first, then
   disable.
3. [1] `apps/calypso/oauth2-proxy-values.yaml:2-6` ingress: disable in
   `custom/patches/oauth2-proxy-values.yaml`; route `httproute-oauth2.yaml` is live.
4. [1] `apps/keycloak`: CR `spec.ingress` off in `custom/patches/keycloak.yaml` (base
   `resources/keycloak.yaml:48` is shared with prod); delete `custom/resources/admin-ingress.yaml`
   and its `kustomization.yaml` entry (route `httproute-keycloak-admin.yaml` live). Open: whether
   the Keycloak operator deletes its Ingress when `spec.ingress` is off.
5. [1] Vault `apps/calypso/resources/vault/server.yaml:112` `spec.ingress`, patched in
   `custom/patches/vault-server.yaml`: turn off; the operator does not delete its Ingress, so the
   live `calypso/vault` Ingress becomes the orphan the owner deletes with a yes.
6. [1] `apps/gitlab`: `global.ingress` (`values.yaml:18-26`) and webservice nginx annotations
   (`:152-159`) off in `custom/patches/values.yaml`; route `gitlab-gitlab` live. `nginx-ingress:
   enabled: false` (`:114`) and the vendored chart are gate-grep false positives.
7. [3] Runners: `exposure: both` and the `internal` parentRef (`custom/patches/values.yaml` ~:47-66)
   to `exposure: gateway-api`, no internal parentRef; recycle `autonomous-runner-issue-603-09` and
   verify HTTPRoute + `calypso-runner-auth` SecurityPolicy; then drop `runner.ingressClass`
   (`values.yaml:44`), `runner.ingressAnnotations` (`:50-59`, patch ~:31),
   `custom/resources/certificates-runners-wildcard.yaml` (`runners-subdomain`).
8. [4] Runner CNP: `networkPolicy.ingressNamespaceSelector: ingress-nginx-external`
   (`values.yaml:484`) and `allowIngressControllerEgress`;
   `ciliumnetworkpolicy-runner-egress-envoy.yaml` comments. After item 7.
9. [4] mcp gateway/broker egress in `custom/patches/values.yaml` ~:337-380: the `.4` toCIDR and
   nginx toEndpoints, and the nginx-external entry in the fixture `additionalIngress` (`.4` parts
   wait for item 7).
10. [4] Keycloak `networkPolicy.https`: drop `ingress-nginx`, `ingress-nginx-external`
    (`custom/patches/keycloak.yaml:16-28`, base `resources/keycloak.yaml:41-42`), keep the Envoy
    entry.
11. [4] `dashboards/landing-analytics.json`: 9 nginx queries without Envoy equivalents; promoted to
    production, so add Envoy series (`or`) rather than dropping nginx.

The isidoro tenant's `grigri.cloud` environment (3 live Ingresses `isidoro`, `keycloak-ingress`,
`keycloak-admin-ingress`, all with Accepted routes; local checkouts must be pulled first, the routes
live only on `origin/main` there at the time of the check):

1. [1] `apps/isidoro/custom/patches/values.yaml:20`: `ingress.enabled: false` (drops ~15 nginx
   annotations; the `/metrics` deny is already in `custom/resources/httproute.yaml`). Check the
   vendored chart renders nothing with it off.
2. [1] `apps/isidoro-keycloak/resources/keycloak.yaml` ~:53 `spec.ingress` off (route and
   `BackendTLSPolicy` in `custom/resources/httproutes.yaml`; the `DNSEndpoint` for
   `idm.isidoro.grigri.cloud` stays).
3. [1] Delete `apps/isidoro-keycloak/custom/resources/admin-ingress.yaml` and its
   `kustomization.yaml` entry (route annotation already publishes `idm-internal`, at `.13`).
4. [4] Keycloak NP namespaces: drop `ingress-nginx`, `ingress-nginx-external`
   (`resources/keycloak.yaml:46-47`, `custom/patches/keycloak.yaml:30-31`); README rewrite.
5. [4] `apps/isidoro/resources/prometheusrule-ingress-edge.yaml`: drop the nginx terms (already `or` with
   Envoy series) after Gate 6.

**Gap closure plan (2026-11-10)**

Blockers found by the precondition check, each with its procedure. Close G1-G5 before step 1 of
Phase 6 (G3 and G5 before the matching step).

**G1. Kanidm TLS secret (blocks step 1).** Status 2026-11-10: step a done (`7fc4ae90d`, Certificate
`kanidm-tls` Ready, Let's Encrypt, expires 2027-02-08); step b released (`986dbcce1`); step c stays
for Phase 6 step 1.

- Facts: the kanidm pods mount only `idm-external-tls-certificate` at `/etc/kanidm/tls`, for HTTPS
  8443 and LDAPS 3636 (LB `.8`). SANs `idm.grigri.cloud`, `ldaps.idm.internal.grigri.cloud`; issuer
  `letsencrypt-prod-dns`. Ownership chain: Secret -> Certificate -> Ingress `kanidm` -> Kanidm CR,
  so removing `spec.ingress` (Kaniop 0.21.1 deletes unexpected labelled Ingresses) cascades to the
  Secret. Kaniop resolves the TLS secret as `spec.tlsSecretName` > `spec.ingress.tlsSecretName` >
  `<name>-tls`, never creates a Certificate, and hashes the secret into the pod annotation
  `kanidm.kaniop.rs/tls-secret-hash` (it rolls the StatefulSet on change and keeps the old hash if
  the secret is missing). Reusing the same secret name is rejected: ingress-shim fights the
  explicit Certificate and the garbage collection still deletes it.
- Procedure, one commit each:
  1. `system/kanidm/templates/certificate-tls.yaml`: Certificate `kanidm-tls`,
     `secretName: kanidm-tls`, ClusterIssuer `letsencrypt-prod-dns`, dnsNames `idm.grigri.cloud`,
     `ldaps.idm.internal.grigri.cloud`. Verify Ready and the SANs
     (`openssl x509 -noout -ext subjectAltName` on the secret's `tls.crt`). Rollback: revert.
  2. `system/kanidm/templates/kanidm.yaml`: `spec.tlsSecretName: kanidm-tls` (keep
     `spec.ingress`). Kaniop rolls the pods one by one; wait for 2/2 Ready. Verify
     `openssl s_client -connect 192.168.193.8:636 -servername ldaps.idm.internal.grigri.cloud`
     shows the new serial, `idm.grigri.cloud` through Envoy, BackendTLSPolicy `kanidm` (hostname
     `idm.grigri.cloud`, system CAs) Accepted, one OIDC login. Rollback: revert (the old secret
     still exists).
  3. Phase 6 step 1: drop `spec.ingress` (`kanidm.yaml:66-79`) and the comment at `:77-83`. Verify
     no Ingress is left, `kanidm-tls` is still mounted, and external-dns left `idm.grigri.cloud` on
     the Envoy target.
- Note: one new Let's Encrypt cert for the same name set (duplicate-cert limit 5/week, fine).
  Unverified: how Kaniop itself validates kanidm's TLS.

**G2. Chart defaults (step 1 input).** Status 2026-11-10: done. Values `69a38e77f` (git `DOMAIN`) and
`280bca0c8` (Prometheus `externalUrl`) landed first with zero render diff and no restarts. Removals
`f1fc3acdd`..`d9f70577f` (nextcloud, rsshub, searxng, minio, git, monitoring, argocd internal, hubble,
cross-backups): 15 Ingresses gone, every host kept the same status, VIP and DNS. Remaining raw
Ingresses: `argocd-external` and `prometheus-long-term`, plus the kanidm and vault CRs and the
app-template apps, all for Phase 6 step 1. Checked 2026-11-10 by rendering before/after
(`helm template`, `kustomize --enable-helm`). Every upstream chart default is
`ingress.enabled: false`, so deleting the block is enough; removal drops only Ingress objects,
except two charts that derive config from the block.

| Target                                                                                   | Change                                                  | Ingress before -> after | Extra                                                                                                                                                                                                              |
| ---------------------------------------------------------------------------------------- | ------------------------------------------------------- | ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `apps/nextcloud/nextcloud.yaml:9-65`                                                     | delete                                                  | 1 -> 0                  | -                                                                                                                                                                                                                  |
| `apps/rsshub/rsshub.yaml:67-85`                                                          | delete                                                  | 1 -> 0                  | -                                                                                                                                                                                                                  |
| `apps/searxng/searxng.yaml:61-102`                                                       | delete (`searxng`, `searxng-external`)                  | 2 -> 0                  | -                                                                                                                                                                                                                  |
| `platform/minio/values.yaml:26-48`, `:50-63`                                             | delete `ingress` and `consoleIngress`                   | 2 -> 0                  | -                                                                                                                                                                                                                  |
| `platform/git/values.yaml:15-37`                                                         | delete                                                  | 1 -> 0                  | add `gitea.config.server.DOMAIN: git.grigri.cloud` (else it falls back to the chart's `git.example.com`; config Secret and pod checksum change)                                                                    |
| `system/monitoring/values.yaml:42-55` (alertmanager), `:82-94` (grafana), `:319-332` (prometheus) | delete                                         | 4 -> 1                  | add `prometheus.prometheusSpec.externalUrl: https://prometheus.internal.grigri.cloud/` (else `externalUrl` turns `http://`); grafana `root_url` explicit, alertmanager unchanged                                    |
| `bootstrap/argocd/values.yaml:107-114`                                                   | delete                                                  | 2 -> 1                  | `configs.cm.url` unchanged                                                                                                                                                                                         |
| `system/kube-system/cilium-values.yaml:136-147`                                          | delete `hubble.ui.ingress`                              | 1 -> 0                  | -                                                                                                                                                                                                                  |
| `system/kanidm/templates/kanidm.yaml:66-79`                                              | CR `spec.ingress`                                       | -                       | after G1                                                                                                                                                                                                           |
| `platform/vault/templates/vault.yaml:97-118`                                             | CR `spec.ingress`                                       | -                       | its `vault-tls-certificate` is not referenced elsewhere; check that the operator deletes the Ingress (see the tenant open point)                                                                                   |
| app-template apps (sampled atuin, immich, kroki)                                         | delete `ingress:`                                       | 2 -> 0 each             | -                                                                                                                                                                                                                  |

- Not yet rendered: `apps/cross-backups/values.yaml` (minio-style `ingress` + `consoleIngress`,
  ~:15-57).
- Raw Ingress manifests stay until deleted explicitly:
  `bootstrap/argocd/resources/ingress-external.yaml` and
  `system/monitoring/resources/long-term-metrics/ingress.yaml` (they are the remaining 1 in
  monitoring and argocd), plus the other raw templates listed in the precondition check.
- Procedure: render the directory before and after, diff by kind/name. Only an Ingress (and its
  ingress-shim Certificate) may disappear; any other diff needs an explicit value. One commit per
  app or small batch. Each Ingress deletion also deletes its ingress-shim Certificate and Secret,
  so check that no Gateway or pod uses it (precondition check: only kanidm).

**G3. oauth2-proxy group (blocks step 2).** Status 2026-11-10: done, decision taken: per-app groups
only. `8bbf3b3fc` (KanidmGroup `http-echo-users`, owner account added by hand), `d0f770ae0` (http-echo
scope map and policy), `c856f4cc2` (dropped the second group claim from 11 policies; checked that no
member gained access), `cbc808b9f` (docs). No SecurityPolicy references `k8s-oauth2-proxy-users`; it
remains only in the `k8s-oauth2-proxy` client scope map and is deleted with `system/oauth2-proxy` in
step 2. Untested: 403 for a logged-in non-member.

Interactive login (2026-11-10): found broken in every browser. The `groups` scope put every group
of the person in the ID token, the encrypted `oidc-id-token` cookie was 5680 B and the browser
dropped it (> 4096 B): Envoy refreshed on every request, parallel asset requests reused the
refresh token, Kanidm ended the session and assets failed with CORS errors. Fixed by dropping the
`groups` scope everywhere and authorizing on a per-app claim map (`access: [<client name>]` for
`<app>-users`): `87d36c4cf` (http-echo pilot), `3056771f7` (the other 17 OIDC policies, 15
clients). Verified in Chromium with a passkey login: `oidc-id-token` 993 to 1014 B, cookies set
once at the callback, no refresh per request; bazarr, navidrome (external), esphome (internal) and
http-echo answer 200 on every app request across reloads (only the web app manifest, fetched
without cookies, still gets the 302). Details:
`docs/troubleshooting/envoy-oidc-id-token-cookie-size.md`.

- Facts (live 2026-11-10): 18 OIDC SecurityPolicies (`oidc` + `jwt`, `defaultAction: Deny`,
  `refreshToken: true`, no `cookieDomain`, no `forwardAccessToken`). Every app has its own Kanidm
  OAuth2 client whose scope map holds only `<app>-users`, so Kanidm already decides who can log in,
  and Envoy re-checks `<app>-users`. bazarr, esphome, appdaemon, lidarr, prowlarr, qbittorrent,
  radarr, searxng, sonarr and tanque (x2) also require one of `k8s-oauth2-proxy-users`,
  `navidrome-users`, `hermes-users` (claims are ANDed; parity with nginx, where the oauth2-proxy
  login required one of the three and `allowed_groups` the app group). hermes 1-4 and navidrome
  check only their own group. http-echo checks only the three groups, and its client scope map is
  the three groups (`apps/http-echo/templates/kanidm-oauth2-client.yaml:18`). Identity headers are
  still provided where used (navidrome `X-Auth-Request-Preferred-Username`, searxng user/email).
- Kaniop 0.21.1: every KanidmGroup carries the finalizer `kanidmgroups.kaniop.rs/finalizer`, and
  deleting the CR deletes the group in Kanidm with its manual memberships. The webhook rejects a
  second CR for the same group, so moving the CR is delete-then-create (members lost): do not move
  it. Deleting `system/oauth2-proxy` (Argo `resources-finalizer`, `prune: true`) deletes the group
  and the `k8s-oauth2-proxy` client.
- Recommended (pending the owner's decision): per-app groups only, no global tier. Commits:
  1. http-echo: KanidmGroup `http-echo-users`; the owner adds members by hand.
  2. http-echo: scope map and policy to `http-echo-users`. Verify the client
     `ScopeMapUpdated=True`, policy Accepted, the curl checks from
     `docs/conventions/gateway-api-routes.md` (302 to `/ui/oauth2`, forged cookie still 302), and
     an owner login.
  3. Owner check first: for each of the 10 apps, the `<app>-users` members are all in one of the
     three groups (otherwise dropping the second claim widens access). Then drop the second claim
     from those 11 policies in one commit (listener drain, 60 s; not during long transfers). Verify
     no SecurityPolicy mentions `k8s-oauth2-proxy-users`, all are Accepted, one owner login per
     app.
  4. Docs: `docs/conventions/gateway-api-routes.md` (~:433 auth recipe), `docs/user-guide/kanidm.md`
     (the Kaniop finalizer deletes the group and its members).
  5. Phase 6 step 2: delete `system/oauth2-proxy`; verify the group and client are gone and no
     client shows `ScopeMapUpdated=False`.
- Alternative: keep a global tier as a new `homelab-users` KanidmGroup in `system/kanidm` (the owner
  adds members), policies require `[homelab-users, navidrome-users, hermes-users]`, then step 2.
- Rollback: commits 1-4 revert; after 5 a revert recreates an empty group (the owner re-adds
  members; `kanidm recycle-bin revive` unverified).
- Unknowns: the 403 for a logged-in non-member is still unproven live (needs a non-member
  account); session length now follows Kanidm, not oauth2-proxy's 168h; logout clears only the
  Envoy cookies.

**G4. Stale Cloudflare records (step 3a; owner, before step 3).** Status 2026-11-10: done (12 A + 26 TXT
deleted via the API with external-dns's token; zone backup taken; no A record at `.1`/`.4` left;
`dig` for all 13 names empty for A and both TXT; `grafana.grigri.cloud` and `s3.internal` still resolve).

- external-dns has no `txtPrefix`/`txtOwnerId` (`system/external-dns/values.yaml`), so each name has
  two TXT records: `<fqdn>` and `a-<fqdn>` (content
  `heritage=external-dns,external-dns/owner=default,external-dns/resource=ingress/<ns>/<name>`).
- Delete, for each of the 12 names (`blackbox-exporter`, `freshrss`, `home`, `jackett`, `plex`,
  `rook-ceph`, `stump`, `sunshine`, `tdarr`, `tdarr-ui`, `transcorder`, `unpackerr`, all
  `.internal.grigri.cloud`), the A record and both TXT, plus the orphan TXT pair of
  `grafana.internal.grigri.cloud` (A already gone): 12 A + 26 TXT. Keep `transcoder-rabbit`,
  `mosquitto*`, `ldaps.idm`, `turn`. No AAAA/CNAME/wildcard leftovers.
- Cloudflare UI: export a backup first; search by name (not by content `192.168.193.1`, which also
  matches `.13`/`.14`); delete the A and both TXT. Verify `dig +short A <name> @1.1.1.1` and
  `dig +short TXT <name>`, `a-<name>` are empty.

**G5. pfSense P6.1/P6.2 (owner, any time; P6.2 before removing the hermes hostAliases).** Status
2026-11-10: P6.1 done by the owner (alias `k8s_external_gateway` = `.14`, 21 rdr and 3 pass rules, old
alias deleted; an orphan kernel table `k8s_external_ingress` remains until a filter reload,
unreferenced). P6.2 done except the `auth` alias under `app.staging.forkline.dev`, still present.
Added overrides `mcp`, `photos`, `s3`, `mc-s3`, `cross-backups`, `mc-cross-backups`, `open-webui`
(resolve to `.14` from LAN and pods); removed `accounts`, `auth-kanidm`, `gitea`, `jackett`; no
optional names added. Next: remove the hermes `hostAliases` (waits for unrelated in-flight hermes
work).

- Facts: overrides are a parent host with aliases: `freshrss.grigri.cloud` -> `.14` (28 aliases),
  `app.staging.forkline.dev` -> `.14` (4), `mintpsicologia.es` -> `.14` (`www`),
  `turn.grigri.cloud` -> `.5` (keep). NAT reflection is on (pure NAT, 3 rdr rules x 7 interfaces =
  21) and there is no SNAT on the LAN interfaces, so LAN clients keep their source IP through
  reflection (this corrects the earlier assumption that the source becomes pfSense); the cost is
  the extra hop. Reflection does not work for pods (hermes HTTPS timeouts via the public address);
  CoreDNS and nodelocaldns forward to `/etc/resolv.conf` (pfSense), so an override reaches pods
  within the cache TTL.
- P6.2 UI steps (Services > DNS Resolver > Host Overrides):
  1. Edit `freshrss.grigri.cloud`: delete the aliases `accounts`, `auth-kanidm`, `gitea`,
     `jackett`; add `mcp` (required: pods use it), `photos`, `s3`, `mc-s3`, `cross-backups`,
     `mc-cross-backups`, `open-webui` (recommended, bulk or LAN-heavy), domain `grigri.cloud`,
     description "K8s external gateway". Optional (reflection covers LAN): `kroki`, `lidarr`,
     `prowlarr`, `requests`, `tanque`, `tanque-stream`, `regalo`, `telegram`, `http-echo`,
     `staging.forkline.dev`. Not needed: `idm.isidoro.grigri.cloud` (the public record is already
     `.14`).
  2. Edit `app.staging.forkline.dev`: delete the alias `auth`.
  3. Save, Apply. Verify `dig +short mcp.grigri.cloud @192.168.192.1` = `192.168.193.14` for each
     added name, and from a pod. Rollback: re-add or remove the aliases.
  4. Then (git) remove the hermes `hostAliases` (`apps/hermes/values.yaml:158`) and update
     `apps/hermes/tests/test_hostaliases_mcp_dns.py` and the `.14` asserts in
     `test_render_enable.py`.
- P6.1 (no traffic impact, IP unchanged): create the alias `k8s_external_gateway` = `.14` (P1.1),
  edit the port forward to redirect to it (regenerates the linked pass rule), verify
  `pfctl -sn | grep -c k8s_external_gateway` = 21 and `pfctl -sr | grep -c k8s_external_gateway`
  = 3, then delete `k8s_external_ingress` (pfSense refuses while it is in use). Rollback:
  re-select the old alias before deleting it.

**G6. Calypso runners (step 3).** Status 2026-11-10: done. The tenants removed their Ingresses (calypso
dropped the Ingress dependency, `exposure: gateway-api`, no `internal` parentRef; isidoro removed its own),
so step 3 and the internal runner listener removal ran.

## Verification Checklist (per route)

- [ ] status and redirects match nginx; `http://` redirects to `https://`
- [ ] valid cert for the host, h2 negotiated (also on a second host after any listener change)
- [ ] HSTS, security headers present; `Server` absent
- [ ] auth: 302 to login unauthenticated, 403 wrong group, 200 right group, skip paths open
- [ ] the app's special case recipe, if any
- [ ] large upload, long request (timeouts), websocket/SSE where the app uses them
- [ ] paths with `%2F`, trailing slashes, prefix boundaries (`/api` vs `/apifoo`)
- [ ] real client IP in the app log
- [ ] Envoy access log `response_flags` empty

## Troubleshooting (expected failure modes)

| Symptom                                 | Likely cause                                                                                             |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| new VIP unreachable from LAN            | not advertised: `Local` with no ready endpoint (proxies Pending, e.g. placement too strict)              |
| 504 after 15s, or a stream cut at 60s   | gateway-wide BTP missing, or a route BTP without `StrategicMerge` (reverts `requestTimeout` to 15s and the idle timeout to the default) |
| S3/MinIO 403 `SignatureDoesNotMatch`    | compression enabled on an S3 host                                                                        |
| `%2F` paths return 3xx/404              | `escapedSlashesAction` not `KeepUnchanged`                                                               |
| 426 for old clients                     | `http1.http10` not enabled                                                                               |
| h2 lost on all hosts                    | hostname-scoped TLS listener without pinned ALPN                                                         |
| intermittent 503 `UF`                   | backend expects TLS (missing `BackendTLSPolicy`) or a NetworkPolicy still admits only nginx              |
| VIP unreachable during roll             | `maxSurge 0` with `Local`; BGP withdraws before the new pod is ready                                     |
| OIDC 500 on a route                     | policy not `Accepted`: endpoints not set explicitly and discovery failed; set them (no restart needed)   |
| internal record not moved after Phase 4 | Ingress has a `target` annotation or is not `nginx-internal`; or the name is a Service record (expected) |
| app lost TLS secret                     | Ingress deleted with owner-ref'd Certificate still mounted elsewhere                                     |
| LAN works, outside fails (or reverse)   | P5.1 and P5.2 out of step: LAN uses the override, outside uses the alias                                 |

## Files to Modify

New: `system/envoy-gateway/**`, `docs/conventions/` gateway procedure, `docs/network/pfsense.md`,
ADR. Changed: `system/external-dns/values.yaml`, `system/cert-manager` (ZeroSSL issuer),
`system/ingress-nginx/values.yaml` (Phase 4 publish address), `platform/git` (TCPRoute), every
app in the inventory, `apps/hermes/values.yaml` + tests, mcp-gateway(-admin) network policies,
`system/otel-collector/values.yaml`, `system/loki/...`, `system/tempo/...`, monitoring alerts,
docs. Removed (Phase 6): `system/ingress-nginx/`, `system/oauth2-proxy/`, later
`system/ingress-nginx-external/`. Tenant environments (under the 2026-11-09 rule): calypso routes, Keycloak NetworkPolicy and runner egress fixes, `DNSEndpoint`s for new names; isidoro
routes and Keycloak NetworkPolicy; owner only: calypso runner HTTPRoute support (landed in the tenant's chart release). Ours for tenants:
runner HTTPS listener (replaced the bridge `TLSRoute` on 2026-11-10), internal `*.isidoro.grigri.cloud` listener and Certificate. Manual: pfSense table above.

## Execution Order

Phase 0 -> 1 -> 2 -> 3 (all apps, both gateways, no traffic) -> 4 (internal switch) -> 5
(external switch at pfSense) -> 6 (decommission both). The Forkline Remote DNS/ZeroSSL/Keycloak items run in
parallel from Phase 1; Forkline Remote staging works from Phase 5 on.

## Open Items

- Calypso HTTPRoute support for runners (tenant work): landed in
  the tenant's chart release and the bridge was replaced on 2026-11-10 (Phase 5 record). Still open: switch
  calypso to `exposure: gateway-api` after the soak, which gates the removal of
  ingress-nginx-external, the runner ReferenceGrant and the internal runner listener (Phase 6 step 3).
  Also open (2026-11-10 check): the `mcp-fixture` DNS record depends on its Ingress for the
  `external-dns.kubernetes.io/enabled` annotation (move it to the route or a `DNSEndpoint` before
  the Ingress is disabled), and the runner Ingress `autonomous-runner-issue-603-09` predates the
  exposure switch and has no HTTPRoute (recycle it after `exposure: gateway-api`).
- Kanidm group `k8s-oauth2-proxy-users` (defined in `system/oauth2-proxy`, still authorizes the
  Envoy `SecurityPolicy`s): plan in G3; decision taken 2026-11-10: per-app groups only (G3
  done); the group is deleted with `system/oauth2-proxy` in Phase 6 step 2.
- Phase 1 leftovers: step 6 (ZeroSSL ClusterIssuer, waits for the owner's EAB credentials in
  Vault) and P1.1 (optional pfSense).
- Tenant open points (details in the tenant section): runner auth and RBAC for HTTPRoutes (design
  in recipe 14), whether the Keycloak operators delete their Ingress when `spec.ingress` is turned
  off (Vault's does not), and the unmerged calypso network policies that hard-code `.4`. Decided
  since: web auth (ext auth), Keycloak backend TLS.
- isidoro `/metrics` is publicly reachable (tenant owner's call).
- ~~Envoy logs the raw cookie value when it cannot decrypt an OIDC cookie (`failed to decrypt token`)~~
  **Resolved (`920be726e`):** `oauth2` logger at `critical` (EnvoyProxy `spec.logging.level`), access
  log path without the query string (`%PATH(NQ:ORIG_OR_PATH)%`); the existing 97 lines were synthetic
  test values.
- Operating rule from Phase 4 on: any listener-modifying change (a new SecurityPolicy, a listener,
  a certificate on a listener) makes Envoy drain long-lived connections after 60 s (the drain
  time; see "Phase 2 progress: timeouts and headers" and the roll test notes), and real traffic now
  runs on Envoy. Merge such changes outside large transfers and streams, one at a time, and
  expect websocket reconnects.
- P4.1 (pfSense `k8s.grigri` local-data) done, owner (`.13`); the weekly `rclone-sync` CronJobs to
  `s3.internal` (Thu/Fri 02:30 UTC) are the first unexercised consumer of the internal switch.
- ~~kroki: caching sidecar image and config (recipe 6).~~ **Done (`d352cc56c`):** nginx-unprivileged sidecar, see the Phase 3 tracking list.
- Underscore headers: Envoy rejects any request with an underscore in a header name (h2 stream
  reset, HTTP/1.1 400; default `withUnderscoresAction`), nginx answered 200 (it dropped the header,
  and passes it on the S3 hosts with `ignore_invalid_headers off`). Checked on `.13` against `.1`.
  Not set per route: `ClientTrafficPolicy` is per Gateway or listener, so the MinIO recipe
  (`Allow`) would apply to every host of the listener. Decide at the platform level (gateway-wide
  `DropHeader` matches nginx everywhere except S3 user metadata with underscores; `Allow` is the
  loosest). No known S3 client here (kanidm backups, velero, sccache, rclone) sends one.
- ~~Envoy Gateway issue #10075~~ **Resolved (2026-11-09):** the crash (SIGSEGV when an OIDC
  `SecurityPolicy` is deleted and recreated: SDS secret provider destroyed on a worker thread) is
  fixed by Envoy PR 47631, backported to `release/v1.39` as #47784 (`cb66a76524`, between v1.39.3
  and v1.39.4), so `distroless-v1.39.6` has it. Live: no proxy restart across 6 OIDC policy
  creations and updates; secrets delivered (bogus-code check). One transient `initial fetch timed
  out` for two SDS secrets when a policy became valid together with its Secret; it recovered.
  Not exercised: deliberate delete/recreate churn (needs `kubectl delete`).
- ~~Interactive OIDC login~~ **Done (2026-11-10):** broken by the ID token cookie size, fixed and
  verified (G3, `87d36c4cf`, `3056771f7`). Still open: Envoy 403 for a logged-in non-member and
  the Lua `#/login` rewrite (owner test, Gate 2).
- Websockets silent for more than 60 s (esphome logs, Home Assistant) are expected to be cut by
  `streamIdleTimeout` like nginx; unproven on a silent websocket (the pilots only have SignalR,
  which pings every 15 s).
- Envoy streams request bodies (nginx buffers): slow uploads reach the app as slow uploads; test
  immich, nextcloud, forgejo with a throttled large upload.
- Kanidm: startupProbe or longer probe timeouts against reindex restarts (Phase 2 auth findings).
- Helm hooks (the `gateway-helm` certgen Job, RBAC) under kustomize `helmCharts` become Argo
  hooks; they need the namespace first. Verify in the Phase 1 step 1 sync.
- Gateway `status.addresses` confirmed live (`.13` / `.14`, step 2). Still untested: the tracing
  `ReferenceGrant`.
- ~~external-dns `target` is per Gateway~~ **Resolved (2026-11-09, step 2):** the external
  Gateway carries `external-dns.kubernetes.io/target: grigri.cloud` (every homelab-owned external
  Ingress targets it today); the internal Gateway has no target (records default to `.13`).
  `mintpsicologia.es` routes carry no external-dns annotation (records already exist and
  external-dns runs upsert-only); the calypso tenant's forkline hosts are their concern. Inert until the
  `gateway-httproute` source is added (step 5).
- bitnami wordpress: `charts.bitnami.com` pull fails (pre-existing); use OCI
  `registry-1.docker.io/bitnamicharts/wordpress`; run `helm dependency build` on the real chart
  before the mintpsicologia step.
- forgejo chart `httpRoute.matches.timeouts` renders invalid: timeouts only via Envoy policies.
