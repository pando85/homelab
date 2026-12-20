# ChatGPT connector "Access Denied" on the MCP gateway (OIDC scope mismatch)

## Problem

Adding the Firecrawl MCP (`https://mcp.grigri.cloud/firecrawl/mcp`) as a ChatGPT connector fails
with "Access Denied" right after the Kanidm login, even though the account is a member of
`mcp-firecrawl-users` and the ChatGPT callback URL is registered on the OAuth2 client.

## Root Cause

ChatGPT's connector is a standard OIDC client: its authorize request always asks for
`scope=openid email mcp_firecrawl` (plus the RFC 8707 `resource` parameter, which is harmless).
The human scope grants deliberately mapped **only** the MCP scopes, and Kanidm refuses the WHOLE
authorization when any requested scope is not in the granted set. `openid` and `email` were
ungranted, so the consent step denied the request.

Measured evidence (Loki, `{namespace="kanidm"}`, 2026-12-17 ~13:17 UTC, kopid
`8dd17cc2-7a86-4bf9-8426-7c56c2444359`):

```
WARN Identity does not have access to the requested scopes
  ident: User(agil@idm.grigri.cloud, ...)
  requested_scopes: {"email", "mcp_firecrawl", "openid"}
  available_scopes: {"mcp_context7", "mcp_firecrawl", "mcp_grafana", "mcp_playwright"}
```

Ruled out along the way: group membership (`mcp_firecrawl` was in the available set), the
`idm_admin` CLI identity (the browser flow authenticates the person, not the CLI account), and
the RFC 8707 `resource` parameter (present in the request, but the denial is explicitly
scope-based).

## How to Diagnose

- Container logs rotate fast (Envoy access logs retain only minutes; Kanidm's own stdout is
  flooded by ExternalSecrets polling). Query **Loki**, not `kubectl logs`:
  `{namespace="kanidm"} |= "chatgpt"` finds the authorize requests; pull the full trace by kopid.
- `kanidm system oauth2 get mcp-gateway -D idm_admin` shows the live `oauth2_rs_scope_map`.
- The denial appears as `Identity does not have access to the requested scopes` with the
  `requested_scopes` / `available_scopes` sets — compare them directly.

## Fix (implemented 2026-12-17)

Two coupled changes in `apps/mcp-gateway/values.yaml`:

1. `kanidm.oauth2Client.humanScopeMap`: `mcp-firecrawl-users` also grants `openid` and `email`.
   Native MCP clients (opencode, Hermes) only request the advertised `scopes_supported` values,
   so their tokens stay identity-free; only OIDC clients like ChatGPT ask for the extra scopes.
2. The firecrawl route's authorization rules drop `!has(jwt.email)` and
   `!has(jwt.preferred_username)` (the `mcp_firecrawl` scope requirement stays). Without this,
   Kanidm would issue identity-bearing tokens that the gateway itself would then refuse.
   Firecrawl has no per-caller upstream identity, so identity claims change nothing there.
   The context7, grafana and playwright routes keep their no-identity-claims rules.

The ChatGPT callback `https://chatgpt.com/connector/oauth/z_bkM_wpXXJl` must also be in
`kanidm.oauth2Client.redirectUrls` (`strictRedirectUrl: true` matches exactly).

## Verification

- `kanidm system oauth2 get mcp-gateway -D idm_admin` shows
  `mcp-firecrawl-users: {"email", "mcp_firecrawl", "openid"}` in `oauth2_rs_scope_map`.
- The rendered gateway config's firecrawl route has only the scope rule
  (`test/mcp-gateway/route-checks.py`, `chart-checks.py` assert both changes).
- End-to-end: retry the ChatGPT connector; the Kanidm consent ("Proceed") page appears instead
  of "Access Denied". A Loki trace of the authorize request shows no scope warning.
- Existing opencode/Hermes flows are unaffected: they request only `mcp_*` scopes, so Kanidm
  issues the same identity-free tokens as before.
