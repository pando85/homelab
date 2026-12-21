# Forgejo 17.0.4: quoted ini config values become literal (DB auth failure)

## Symptom

After Renovate bumped `code.forgejo.org/forgejo/forgejo` from `17.0.1` to `17.0.4`
(2026-12-21, commit `0397f85c0`), the new pod stuck in `Init:CrashLoopBackOff`.
All `git pull`/`push` over SSH failed with `Connection reset` — Forgejo was down.

The `configure-gitea` init container (`gitea migrate`) failed with:

```
Failed to initialize ORM engine: failed to connect to `user="gitea" database=gitea`:
... FATAL: password authentication failed for user ""gitea"" (SQLSTATE 28P01)
```

Note the doubled quotes: Postgres received the username `"gitea"` **including literal
quote characters**.

## Root cause

The ExternalSecret templates rendered the ini-style config sources with quoted values:

```yaml
database: |
  USER="{{ .username }}"
  PASSWD="{{ .password }}"
```

Pipeline: the chart's `config_environment.sh` captures everything after `=` verbatim
(quotes included) into `FORGEJO__DATABASE__USER`, then `environment-to-ini` writes it
into `app.ini` via go-ini.

- Forgejo ≤ 17.0.1 vendored `gopkg.in/ini.v1 v1.67.3`: the writer emitted `USER = "gitea"`
  as-is, and the reader stripped the surrounding quotes on load → `gitea`. Worked by accident.
- Forgejo 17.0.4 bumped to `ini.v1 v1.68.0`: the writer now *preserves* surrounded quotes
  by wrapping the value in backticks (``USER = `"gitea"` ``), so the reader returns the
  literal `"gitea"` → DB (and SMTP) auth fail.

## Fix

Remove the surrounding quotes from the block-scalar templates
(`platform/git/templates/external-secret-postgres.yaml`,
`external-secret-mailer.yaml`):

```yaml
database: |
  USER={{`{{ .username }}`}}
  PASSWD={{`{{ .password }}`}}
```

No quoting is needed: `config_environment.sh` takes the whole remainder of the line,
and go-ini ≥ 1.68.0 quotes/escapes special characters itself when saving `app.ini`.
The polluted `app.ini` on the PVC self-heals — `environment-to-ini` overwrites
USER/PASSWD from the env on every init run.

YAML-level quotes around a template expression (e.g. `key: "{{ .CLIENT_ID }}"` in
`oidc-secret.yaml`) are fine — YAML parsing strips them before ESO templating. Only
quotes *inside block scalars* (`|`) reach the application as literal characters.

## Lessons

- Never wrap values in literal quotes inside `additionalConfigSources` block scalars;
  the ini writer handles quoting.
- Patch-release image bumps can carry dependency changes (here `ini.v1`) that alter
  config parsing. When an init container fails right after a Renovate bump, diff the
  image's `go.mod` between tags before suspecting infra.
