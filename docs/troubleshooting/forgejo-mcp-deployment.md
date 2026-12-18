# Forgejo MCP deployment pitfalls

## Problem

Deploying `forgejo-mcp` as an MCP backend behind the gateway with per-user OIDC
authentication (Forgejo as the OAuth2 provider, Kanidm as the identity provider) hit
four non-obvious pitfalls during rollout. All four are commented inline in the chart;
this doc is the diagnostic reference.

## Architecture context

Option C was chosen (2026-12-17): Forgejo issues the OAuth2 tokens, Kanidm remains the
IdP behind Forgejo's sign-in page. Kanidm cannot emit custom claims in JWT access tokens
(closed struct `OAuth2RFC9068Token` in `proto/src/oauth2.rs`; claim maps feed only ID
tokens). Forgejo-issued access tokens are JWTs but carry only `gnt`/`tt`/`exp` — no
`iss`/`aud` — so the gateway cannot validate them at the edge; Forgejo validates every
API call. The route passes `Authorization` through untouched.

Preferred grant scopes: `openid read:repository write:repository read:issue write:issue
read:user`. One grant per user+app: all clients must request the same scope string, else
re-consent is required. An OIDC-only grant (no API scopes) falls back to **full access**.

Full design rationale: `planning/forgejo-mcp-deployment.md` §2 (Option C).

## Pitfall 1 — Egress ipBlock on a service VIP fails

### Symptom

A CiliumNetworkPolicy egress rule with `ipBlock` on the Envoy Gateway service VIP
(192.168.193.14/32, port 443) denies the traffic. The pod cannot reach
`git.grigri.cloud`.

### Root Cause

Cilium DNATs service traffic to the backend pod **before** policy evaluation. The service
port 443 maps to targetPort 10443 on the Envoy pod, so by the time the policy engine
evaluates the packet, the destination is the pod IP on port 10443 — not the VIP on 443.
An `ipBlock` on the VIP never matches.

### Fix

Select the Envoy pods directly and allow the pod port:

```yaml
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: envoy-gateway
      podSelector:
        matchLabels:
          app.kubernetes.io/name: envoy
          app.kubernetes.io/component: proxy
          gateway.envoyproxy.io/owning-gateway-name: external
  ports:
    - protocol: TCP
      port: 10443
```

This is the same pattern used by `grafana-mcp` and other backends that egress through
the external Envoy Gateway.

## Pitfall 2 — Minimal image resolves no binaries as non-root

### Symptom

Exec probes fail with `grep: command not found` or `head: command not found`. The pod
enters CrashLoopBackOff even though the server itself is healthy and listening.

### Root Cause

The `forgejo-mcp` image (distroless/minimal) runs as uid 65532 and resolves no external
binaries in that security context. `grep`, `head`, and other coreutils are absent. The
probe command must use **bash builtins only**.

### Fix

Replace external-binary probes with bash builtins:

```yaml
command:
  - /bin/bash
  - -c
  - |
    exec 3<>/dev/tcp/127.0.0.1/3000
    printf 'GET /mcp HTTP/1.1\r\nHost: mcp.grigri.cloud\r\nConnection: close\r\n\r\n' >&3
    IFS= read -r line <&3
    [[ "$line" == *401* ]]
```

Builtins that work: `printf`, `read`, `[[ ]]`, `exec`, `/dev/tcp`. Avoid: `grep`, `head`,
`cat`, `echo -e` (use `printf` instead).

## Pitfall 3 — Gateway MCP hop sends bare service Host

### Symptom

The backend logs `Rejected request with unacceptable Host header` and returns 403. The
gateway's target-level `requestHeaderModifier` Host rewrite does not take effect.

### Root Cause

agentgateway's MCP target hop re-originates the request to the backend service and sends
`Host` as the **bare service DNS name** (no port): `forgejo-mcp.forgejo-mcp.svc.cluster.local`.
A target-level `requestHeaderModifier` Host set with `:3000` or the public name
(`mcp.grigri.cloud`) does not override this; the gateway's autoHostname behavior wins.

### Fix

Allowlist the bare service name in the backend's `--allowed-hosts`:

```yaml
- --allowed-hosts
- mcp.grigri.cloud,forgejo-mcp.forgejo-mcp.svc.cluster.local
```

The public name (`mcp.grigri.cloud`) is kept for exec probes, which connect directly with
that Host. The gateway route's `requestHeaderModifier` should also set Host to the bare
service name (matching what the gateway actually sends), though this is defensive — the
backend allowlist is what matters.

**Diagnosis:** the backend logs the rejected Host value:

```bash
kubectl -n forgejo-mcp logs -l app.kubernetes.io/name=forgejo-mcp | grep "unacceptable Host"
```

## Pitfall 4 — Lazy token validation

### Symptom

Acceptance tests that probe `POST /mcp` with `initialize` and a garbage Bearer token get
HTTP 200 and conclude the server accepts any token. But a real `tools/call` to Forgejo
fails with 401 / JSON-RPC `-32004`.

### Root Cause

forgejo-mcp in passthrough mode validates tokens **lazily**: `initialize`, `tools/list`,
and other metadata operations never reach Forgejo and answer 200 with any Bearer shape
(even garbage). Only Forgejo-bound calls (`tools/call` that invokes an API method) trigger
token validation, and Forgejo rejects invalid tokens with HTTP 401 and JSON-RPC error
`-32004` ("Forgejo rejected the access token").

### Fix

Acceptance tests must probe with a Forgejo-bound call, not `initialize`:

1. `POST /mcp` with `initialize` + garbage Bearer → expect 200 + `Mcp-Session-Id` (proves
   the server is up and session handling works; does NOT prove token validation).
2. `POST /mcp` with `tools/call get_my_user_info` + the same session + garbage Bearer →
   expect 401 or JSON-RPC `-32004` (proves Forgejo rejects invalid tokens).

See `test/mcp-gateway/forgejo-route-checks.py` for the canonical probe sequence.

## How to Diagnose

- **Egress denied:** `kubectl -n <ns> exec <pod> -- curl -v https://git.grigri.cloud` times
  out; `cilium policy trace` shows the packet denied; the egress rule targets the service
  VIP. Check if the rule uses `ipBlock` on a service IP — it should select pods instead.
- **Probe crash loop:** `kubectl describe pod` shows `Startup probe errored ... container
  is in CONTAINER_EXITED state`; `kubectl logs` shows the probe command's stderr (`grep:
  command not found`). Test the probe command locally with `docker run --user 65532
  --read-only --cap-drop ALL`.
- **Host rejection:** backend logs show `Rejected request with unacceptable Host header`
  with the actual Host value. Allowlist that exact string.
- **Lazy validation:** `curl -X POST /mcp -H 'Authorization: Bearer garbage' -d
  '{"jsonrpc":"2.0","id":1,"method":"initialize",...}'` returns 200. Follow up with a
  `tools/call` using the session from the `Mcp-Session-Id` response header.

## Prevention

- When writing egress policies for traffic that goes through a service (not a pod IP),
  always select the backend pods and use the pod port, not the service VIP and service
  port. Cilium DNATs before policy eval.
- When writing exec probes for minimal/distroless images, test the probe command under
  the pod's exact security context (`--user`, `--read-only`, `--cap-drop ALL`) before
  deploying. Assume no external binaries are available.
- When allowlisting Host headers in a backend that sits behind agentgateway's MCP hop,
  measure the actual Host the gateway sends (from the backend's refusal log) rather than
  assuming it matches the target's DNS name with port.
- When writing acceptance tests for MCP servers that forward tokens to an upstream API,
  probe with a backend-bound `tools/call`, not `initialize`. Metadata operations do not
  validate tokens.
