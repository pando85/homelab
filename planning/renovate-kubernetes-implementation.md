# Migrate Renovate from GitHub Actions to Kubernetes

**Status:** Proposed; planning only. No deployment, schedule, credential or dependency-policy changes in this PR.

## Overview

Run self-hosted Renovate as a GitOps-managed Kubernetes CronJob in the homelab. GitHub remains the SCM and PR/merge platform; ArgoCD continues to reconcile the resulting changes. Remove the dependency on GitHub Actions' scheduler for routine dependency scans, and make missed runs observable. Preserve the existing repository policies, bot identity, and manual recovery path.

## Context and current state

- [Current workflow](../.github/workflows/schedule-renovate.yaml): hourly at minute zero, on pushes to master, and on manual dispatch. The workflow uses a GitHub App installation token and a pinned Renovate GitHub Action.
- [Repository policy](../.github/renovate.json5): Europe/Madrid, Monday 04:00–10:00 local time, with an exception for monthly pre-commit updates; existing grouping, release-age constraints, and automerge rules.
- [Global config](../.github/renovate-config.json): explicit repository allowlist, bot identity, and tightly scoped allowedCommands/postUpgradeTasks for Firecrawl and Readest SQL regeneration.
- On 2026-12-07 the only scheduled run observed by 10:22 local time was at 02:37, outside the update window. [Run 47730217826](https://github.com/pando85/homelab/actions/runs/47730217826) completed successfully, extracting 285 dependencies from 176 files. [Dependency Dashboard #6](https://github.com/pando85/homelab/issues/6) listed 26 updates awaiting their schedule. The missing hourly runs are consistent with scheduler delays/dropped events; GitHub's internal reason is not established.
- The same run reported lookup failures for two private registry images and an invalid GHCR repository name. These are separate issues, not proof of a scheduler failure.

## Target architecture

```text
ArgoCD (master)
  └── platform/renovate
       ├── ExternalSecret ← Vault
       ├── CronJob (one writer, bounded runtime)
       │    ├── prepare trusted config + short-lived GitHub App token
       │    └── pinned Renovate container
       │         ├── public dependency registries / upstream sources
       │         ├── Forgejo registry (read-only credentials)
       │         └── GitHub API / Git → PRs / automerge
       └── PrometheusRule → Alertmanager
GitHub PRs → master → existing ArgoCD deployment flow
```

| Concern | Proposed decision |
| --- | --- |
| Deployment | Dedicated namespace/release under `platform/renovate/`; check the existing ArgoCD discovery mechanism. Prefer the maintained official Renovate Helm chart if it supports all requirements; follow chart conventions and obtain approval before falling back to a native wrapper. |
| Schedule | Every 30 minutes at :17 and :47, with explicit `spec.timeZone: Europe/Madrid`; retain the repository's existing update windows initially. Routine scans run throughout the week to maintain dashboards and existing PRs. |
| Concurrency | `concurrencyPolicy: Forbid`, starting deadline initially 10 minutes, bounded active deadline initially 45 minutes, limited retries (initially one). Tune using measured runtime and the token lifetime. Do not rely on Forbid to serialize manually created Jobs or external runners. |
| Runtime | Pin the upstream image version and digest, initially match the effective version used by the current Actions workflow. Verify image architecture, required tools and supported chart values. No Docker socket, DinD, privileged mode or new database. |
| Cache | Start with bounded ephemeral workspace/cache; add a small persistent repository cache only if measured API usage or runtime justifies it. Never persist credentials. |
| Configuration | Keep the current global and repository config files as source of truth; load the global config from the protected default branch at job start or render a deterministically generated copy with a drift check. Never load executable/global settings from a PR branch. |
| Authentication | Preserve existing GitHub App identity, installation scope and PR ownership; issue a fresh installation token per Job, not a long-lived PAT. Separate read-only registry credentials. |
| Observability | Reuse kube-state-metrics, Prometheus, Alertmanager and existing log collection. No new monitoring stack. |
| Recovery | GitHub Actions remains manual-only, disabled by default as a writer through operational interlock. Keep it until the new scheduler has passed acceptance. |

The migration does not change application update policies, expand Renovate to other repositories,
move the Git hosting platform, or introduce a webhook service to reproduce push-triggered scans.
The maximum normal delay for an on-demand change is the polling interval; immediate scans are
available through a controlled manual Job. Existing GitHub CI/checks remain unchanged.

## Implementation plan

### Phase 1 — Establish parity and credentials

- [ ] TODO-1.1: Record effective Renovate core/image version from the existing workflow logs and
  baseline the dependency dashboard, open PRs, branch naming and normal runtime. Review the
  official chart and its CronJob, init-container, volume and secret support.
- [ ] TODO-1.2: Create the Helm release, initially suspended. Use repository conventions for
  resource requests/limits, image pinning, namespace and GitOps discovery. Start with
  approximately 250m CPU/512Mi memory requests and 2 CPU/2Gi limits, then size against dry-run
  peaks; bound ephemeral storage. Use a schedulable architecture and avoid dependence on a busy
  CI runner or GPU node.
- [ ] TODO-1.3: Provision GitHub App material out of band in Vault using the existing secret
  management procedure. External Secrets Operator delivers it to the namespace. Use a
  small, pinned and reviewed token helper to request a short-lived installation token scoped
  to the existing repository and required permissions. Preserve the bot identity and verify
  the required contents, PR, issue, checks/status and workflow-file permissions against actual
  behavior; do not grant administration or organization-wide access. Keep the signing key
  accessible only to the token helper, not the Renovate process. Pass the ephemeral token via
  a restricted memory-backed volume or equivalent supported secret delivery, never log it,
  and expire/revoke it where practical. Bound job lifetime below token expiry.
- [ ] TODO-1.4: Load the current global configuration from a trusted master snapshot; record
  its revision in sanitized logs. Preserve all existing rules, including the two SQL
  post-upgrade tasks and command allowlist. Check how repository-local configuration is loaded
  and ensure the same repo, base branch and bot identity are used.
- [ ] TODO-1.5: Configure Renovate hostRules for the private Forgejo registry using a separate
  least-privilege read-only credential; keep TLS verification enabled. Check in-cluster
  reachability and CA trust, and fix the invalid GHCR name separately if confirmed. Do not
  add registry secrets to the repository or to generated PRs.

### Phase 2 — Security and read-only validation

- [ ] TODO-2.1: Run as non-root where supported; no privilege escalation, drop capabilities,
  use RuntimeDefault seccomp, disable service-account token automount, and use bounded
  writable scratch volumes with a read-only root filesystem where compatible. No workload
  Kubernetes API/RBAC access. Review Cilium egress restrictions for this third-party
  workload: allow DNS, required GitHub/GHCR/upstream registries and approved private
  registry endpoints, accounting for CDN redirects and existing Cilium caveats. No access
  to unrelated internal services, Vault API or cluster metadata from the Renovate container.
- [ ] TODO-2.2: Validate that postUpgradeTasks run with Bash, Python 3, Git, curl or equivalent,
  and required utilities. Retain the exact version-only command allowlist and file filters;
  do not use unrestricted execution or forward secrets to scripts unnecessarily.
  Explicitly test that scripts cannot read the GitHub App signing key and that environment
  and credential forwarding do not broaden the existing trust boundary. Run trusted
  scripts only from the protected base branch; if this cannot be enforced with the
  selected Renovate version, document the trust assumption and block cutover until reviewed.
- [ ] TODO-2.3: Perform a full dry-run while the old workflow remains active. Do not create
  branches, PRs, comments, dashboard changes or merges. Verify extracted dependencies,
  pending updates, grouping, release-age constraints, branch names and private registry
  lookups against the existing dashboard. Differences must be explained, not just counted.
  Test Firecrawl and Readest generation and provenance checks in disposable workspaces
  against real upstream tags, including failure paths. Dry-run tests are not a substitute
  for controlled write-mode acceptance.
- [ ] TODO-2.4: Validate Helm dependency build, lint, template, pre-commit, and manifest
  discovery; check secret references without printing secret contents. Confirm a missing
  secret, token failure, or required fetch failure is visible and fails the Job where
  appropriate rather than being reported as success.

### Phase 3 — Monitoring and operational controls

- [ ] TODO-3.1: Add a `PrometheusRule` with the existing short-term monitoring selector
  (`release: monitoring`), following the battery-optimizer CronJob precedent. Check live
  kube-state-metrics names and labels before committing PromQL. Alert on:
  - CronJob missing or unexpectedly suspended after activation.
  - No successful scheduled run for two hours, including absent metrics and never-run cases.
  - Failed Jobs and runtime exceeding the expected bound.
  - No successful scan starting within the Monday update window; use DST-aware local time
    or a tested equivalent, not a fixed UTC Monday window.
  - Persistent repository/registry lookup errors, using sanitized structured logs or
    existing log-based alerting. A zero exit status alone is not proof of full success.
- [ ] TODO-3.2: Retain enough completed Job history and log retention for investigation.
  Confirm the last-success metric survives expected Job cleanup or use an explicit
  durable success signal if it does not. Scope alerts to this namespace/CronJob; distinguish
  dry-runs and planned maintenance from scheduled production runs.
- [ ] TODO-3.3: Document safe manual execution. Suspend the CronJob through GitOps and wait for
  active Jobs to finish before launching a one-off writer; restore scheduling afterward.
  A manual Job created from a CronJob is not covered by its concurrencyPolicy. Use an
  operator checklist or a tested shared lock if manual executions must coexist.
  No direct cluster mutations that conflict with repository deployment rules.

### Phase 4 — Cutover and rollback

- [ ] TODO-4.1: After parity tests and owner approval, remove both schedule and push triggers
  from the GitHub workflow while retaining manual dispatch. Prefer dry-run by default
  and an explicit write-mode input. Verify the change is merged and no old writer is
  queued or running; cancel/drain any remaining old runs and verify. Keep the new
  CronJob suspended throughout this step.
- [ ] TODO-4.2: Merge the GitOps change enabling the CronJob. Observe a scheduled run,
  token issuance, logs, dashboard and existing PR updates. Run a controlled write-mode
  acceptance inside the existing policy window (or explicitly approve the dashboard
  override); confirm no duplicate branches or PRs, correct bot identity, and unchanged
  automerge behavior. Verify both SQL generation tasks and their CI gates before declaring
  feature parity.
- [ ] TODO-4.3: Observe at least one complete Monday window and the first-day-of-month
  pre-commit exception (the latter may be simulated with a deterministic test before
  cutover and confirmed on its next occurrence). Confirm normal ArgoCD reconciliation,
  alerts and routine dashboard updates. Do not require a fixed number of PRs when
  upstream releases have not changed.
- [ ] TODO-4.4: After acceptance, decide whether to retain the manual-only GitHub workflow
  as a documented break-glass path or remove it and retire its redundant secrets.
  Keep emergency access outside the homelab if justified; do not leave a second
  automated writer enabled.

**Rollback:** Suspend the CronJob via a Git commit, let ArgoCD reconcile, verify no active
or manually launched writer remains, then restore the previous GitHub workflow triggers
from Git history. Do not run both writers concurrently. Existing bot branches, PRs and
the dependency dashboard should remain reusable. Rollback restores the old execution
path but also its scheduler reliability limitation. If the cluster is unreachable, use
the manual workflow only after confirming/fencing the cluster writer; if fencing cannot
be established, use dry-run only. Do not revert already merged application updates as
part of scheduler rollback.

## Verification checklist

- [ ] CronJob is discovered by ArgoCD and all resources are Healthy/Synced.
- [ ] Official image/chart pins and Renovate hints are tracked without introducing a
  self-upgrade loop; keep Renovate runtime upgrades reviewable.
- [ ] GitHub App identity, existing PR ownership, dashboard, labels, grouping, allowed
  updates and automerge behavior remain equivalent.
- [ ] No credential leaks in logs, rendered manifests, generated files, or child processes;
  signing key unavailable to Renovate, private registry credential is read-only.
- [ ] Private registry lookups succeed or remaining exceptions are explicitly tracked.
- [ ] A normal scheduled run works outside and inside the update window, including DST
  and the monthly exception; no new PRs outside permitted policy except explicit overrides.
- [ ] Simulated missed run, failed Job, stale success, and persistent lookup warning trigger
  the expected alerts; maintenance suppression and recovery work.
- [ ] Firecrawl and Readest SQL generation and existing CI validation work.
- [ ] Only one write-capable executor operates at any time; rollback procedure tested or
  rehearsed before retiring the legacy path.

## Troubleshooting

| Symptom | First checks |
| --- | --- |
| No new PRs | Dashboard Awaiting Schedule, local timezone/window, CronJob last schedule/success, job logs. |
| No Job starts | Suspended flag, scheduling/deadline, pod events, resource availability and ESO readiness. |
| GitHub 401/403 | App installation scope, token expiry, clock, required permissions; never print token. |
| Registry lookup failures | hostRules, CA trust, DNS and egress, repository spelling, credential scope. |
| SQL generation failures | Allowed commands, required executables, upstream tag/provenance and CI logs. |
| Duplicate activity | Disable/fence one writer and inspect old workflow runs and manually created Jobs. |

Use read-only `kubectl --context=grigri -n renovate get cronjob,job,pod,externalsecret`,
`kubectl --context=grigri -n renovate logs job/<job-name>`, the existing Grafana/Loki views
and the Dependency Dashboard. Do not use direct apply/patch to bypass ArgoCD.

## Files to modify during implementation

| Path | Change |
| --- | --- |
| `platform/renovate/Chart.yaml`, `values.yaml`, `templates/` | New release, CronJob settings, ExternalSecret, configuration, policy and alert resources; chart lock if applicable. |
| ArgoCD bootstrap/discovery configuration (if needed) | Register the new platform release using existing conventions. |
| `.github/renovate-config.json`, `.github/renovate.json5` | Preserve policy; only adjust configuration wiring or fix confirmed lookup issues if necessary. |
| `.github/workflows/schedule-renovate.yaml` | Remove automatic triggers at cutover; retain explicit manual recovery. |
| `docs/deployment/renovate.md` | Deployment, credential lifecycle, runbook, monitoring, recovery. |

## Execution order and references

Phase 1 → Phase 2 → Phase 3 → Phase 4. Keep production inactive until security,
parity and monitoring gates pass. Split implementation into reviewable PRs; do not
combine initial deployment and writer cutover in one uncontrolled sync.

Repository references: [AGENTS.md](../AGENTS.md), [Helm conventions](../docs/conventions/helm.md),
[deployment conventions](../docs/conventions/deploying-new-apps.md),
[battery-optimizer CronJob and monitoring](../docs/deployment/battery-optimizer.md),
[Firecrawl SQL generation](../docs/troubleshooting/firecrawl-selfhost-deployment.md),
[Readest deployment](../docs/deployment/readest.md).

Upstream references for implementation: [Renovate self-hosted configuration](https://docs.renovatebot.com/self-hosted-configuration/),
[Renovate scheduling](https://docs.renovatebot.com/key-concepts/scheduling/),
[Kubernetes CronJobs](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/),
[GitHub App installation authentication](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/authenticating-as-a-github-app-installation).
