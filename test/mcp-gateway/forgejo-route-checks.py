#!/usr/bin/env python3
"""Live unauthenticated checks for the Forgejo MCP route (Option C).

These checks run against the public endpoint https://mcp.grigri.cloud and verify
the Option C contract without any tokens or secrets:

  1. POST /forgejo/mcp with a JSON-RPC initialize body and NO Authorization → 401
     (the backend requires Authorization on every request; measured 2026-12-17).
  2. GET /.well-known/oauth-protected-resource/forgejo/mcp → 200 JSON advertising
     Forgejo as the authorization server and the six preferred grant scopes.
  3. GET https://git.grigri.cloud/.well-known/openid-configuration → 200 with
     authorization_endpoint, token_endpoint, and code_challenge_methods_supported
     containing S256 (PKCE support for public clients).
  4. POST /forgejo/mcp with a garbage Bearer token → 401 (Forgejo rejects invalid
     tokens; may surface as HTTP 401 or a JSON-RPC -32004 error body with HTTP 401).

No tokens, secrets or credentials appear in this file. Exit 0 all passed, 1 on
any failure. Print PASS/FAIL lines like the other test scripts.

Run from the repository root:
    python3 test/mcp-gateway/forgejo-route-checks.py

NOTE: This script makes live HTTP requests to mcp.grigri.cloud and
git.grigri.cloud. It should NOT be run until the route is deployed.
"""
import json
import sys
import urllib.error
import urllib.request

BASE = "https://mcp.grigri.cloud"
FORGEJO = "https://git.grigri.cloud"
RESULTS = []


def check(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label}" + (f"\n      {detail}" if detail else ""))
    RESULTS.append(bool(ok))


def http_request(url, method="GET", headers=None, data=None, timeout=15):
    """Make an HTTP request and return (status, headers, body_text)."""
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, dict(resp.headers), body
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return e.code, dict(e.headers), body


def main():
    # Check 1: POST /forgejo/mcp with no Authorization → 401
    init_body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "forgejo-route-check", "version": "1"},
        },
    }).encode()
    status, hdrs, body = http_request(
        f"{BASE}/forgejo/mcp",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        data=init_body,
    )
    check("POST /forgejo/mcp with no Authorization → 401",
          status == 401,
          f"got {status}, body={body[:200]}")

    # Check 2: GET /.well-known/oauth-protected-resource/forgejo/mcp → 200 JSON
    status, hdrs, body = http_request(
        f"{BASE}/.well-known/oauth-protected-resource/forgejo/mcp",
    )
    check("GET /.well-known/oauth-protected-resource/forgejo/mcp → 200",
          status == 200,
          f"got {status}")
    if status == 200:
        try:
            doc = json.loads(body)
            check("authorization_servers == ['https://git.grigri.cloud']",
                  doc.get("authorization_servers") == [FORGEJO],
                  str(doc.get("authorization_servers")))
            expected_scopes = ["openid", "read:repository", "write:repository",
                               "read:issue", "write:issue", "read:user"]
            check("scopes_supported == the six preferred Forgejo grant scopes",
                  doc.get("scopes_supported") == expected_scopes,
                  str(doc.get("scopes_supported")))
            check("resource == 'https://mcp.grigri.cloud/forgejo/mcp'",
                  doc.get("resource") == f"{BASE}/forgejo/mcp",
                  str(doc.get("resource")))
        except json.JSONDecodeError as e:
            check("metadata body is valid JSON", False, str(e))

    # Check 3: GET https://git.grigri.cloud/.well-known/openid-configuration → 200
    status, hdrs, body = http_request(
        f"{FORGEJO}/.well-known/openid-configuration",
    )
    check("GET https://git.grigri.cloud/.well-known/openid-configuration → 200",
          status == 200,
          f"got {status}")
    if status == 200:
        try:
            oidc = json.loads(body)
            check("OIDC discovery has authorization_endpoint",
                  "authorization_endpoint" in oidc,
                  str(list(oidc.keys())[:8]))
            check("OIDC discovery has token_endpoint",
                  "token_endpoint" in oidc,
                  str(list(oidc.keys())[:8]))
            cc_methods = oidc.get("code_challenge_methods_supported", [])
            check("OIDC discovery code_challenge_methods_supported contains S256",
                  "S256" in cc_methods,
                  str(cc_methods))
        except json.JSONDecodeError as e:
            check("OIDC discovery body is valid JSON", False, str(e))

    # Check 4: POST /forgejo/mcp with garbage Bearer → 401 (or -32004 with HTTP 401)
    status, hdrs, body = http_request(
        f"{BASE}/forgejo/mcp",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer garbage-token-that-is-not-valid",
        },
        data=init_body,
    )
    # Accept either a plain 401 or a JSON-RPC error body with -32004 code
    # (Forgejo may wrap the rejection in a JSON-RPC error response).
    is_401 = status == 401
    is_jsonrpc_error = False
    if status == 401 and body:
        try:
            rpc = json.loads(body)
            if rpc.get("error", {}).get("code") == -32004:
                is_jsonrpc_error = True
        except (json.JSONDecodeError, AttributeError):
            pass
    check("POST /forgejo/mcp with garbage Bearer → 401 (Forgejo rejects invalid tokens)",
          is_401,
          f"got {status}, body={body[:200]}")
    if is_jsonrpc_error:
        print("      (note: response included JSON-RPC error code -32004)")

    print()
    print(f"=== {sum(RESULTS)} passed, {RESULTS.count(False)} failed ===")
    return 1 if RESULTS.count(False) else 0


if __name__ == "__main__":
    sys.exit(main())
