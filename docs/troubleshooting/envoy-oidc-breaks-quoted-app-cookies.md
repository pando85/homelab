# Envoy OIDC breaks quoted app cookies (Hermes: `Unknown provider in cookie`)

## Problem

The Hermes dashboard login (OIDC against Kanidm) fails at `/auth/callback` with a 400:

```text
Unknown provider in cookie: 'self-hosted\\073state=<...>\\073verifier=<...>\\073next=%2F'
```

The route had two logins: an Envoy Gateway OIDC `SecurityPolicy` and, behind it, the dashboard's own.

## Root Cause

1. Hermes keeps its login state in one cookie, `provider=...;state=...;verifier=...`. Python's
   `http.cookies` cannot send `;` as is: it wraps the value in double quotes and writes `;` as `\073`.
2. Envoy's OAuth2 filter decrypts its own token cookies before it forwards a request. For that it
   parses **all** cookies and rebuilds the `Cookie` header (`decryptAndUpdateOAuthTokenCookies`), and
   its cookie parser removes the double quotes around every value (`forEachCookie`). Read in the
   Envoy v1.40.2 source.
3. Python only decodes `\073` inside a quoted value. Without the quotes Hermes finds no `;` to split
   on and takes the whole string as the provider name.

Any app behind an Envoy OIDC policy is affected when it puts `;`, `,`, spaces or quotes in a cookie
value. Apps with plain token cookies are not.

## How to Diagnose

- `\073` (or another `\ooo` octal escape) in a cookie value that the app logs or shows.
- `kubectl --context=grigri get securitypolicy -n <namespace>` lists a policy with `spec.oidc` on the
  route of an app that has its own login.
- Python side, the last line shows the mangled value:

  ```python
  from http.cookies import SimpleCookie
  from starlette.requests import cookie_parser
  c = SimpleCookie(); c["p"] = "provider=x;state=y"
  wire = c["p"].OutputString()               # p="provider=x\073state=y"
  print(cookie_parser(wire))                 # {'p': 'provider=x;state=y'}
  print(cookie_parser(wire.replace('"', "")))  # {'p': 'provider=x\\073state=y'}
  ```

The cookie holds the login state and the PKCE verifier: do not paste it in issues or docs.

## Fix / Workaround

One login per route. For an app with its own OIDC login, remove the `SecurityPolicy` and its Kanidm
client and keep the app's login; the scope map group of the app's client limits who gets in. Done for
`hermes` to `hermes-5` on 2026-12-17. Before removing a policy, check that the app's login is really
on (`/` redirects to the login, an API path answers 401) and which paths it serves without one; for
Hermes see [the deployment guide](../deployment/hermes-agent.md#3-create-valuesyaml).

`oidc.disableTokenEncryption: true` is not a fix: it avoids this rewrite in the common case, but the
filter rebuilds the header in other code paths too, and the tokens would be stored in plain text.
