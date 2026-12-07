# Plan: migrate Forgejo CI to ephemeral runners

**Status:** Proposed — design only, no deployment approved (2026-12-07).

## Goal

Replace long-lived CI workers with on-demand, one-job Kubernetes pods where practical, while
preserving build throughput and cache reuse. Use the existing KEDA, Forgejo, Vault and MinIO
deployments. Reduce persistent Docker/workspace state, cleanup scripts and CI-induced node pressure.
Start with sccache; introduce other caching infrastructure only if measurements justify it.

## Current state

- [CI runner kustomization](../platform/ci-runners/kustomization.yaml) deploys two single-replica
  StatefulSets, each with runner capacity 1. The original
  [ScaledJob](../platform/ci-runners/resources/scale-job.yaml) is deliberately disabled because
  ephemeral workers would lose caches. It uses an old runner image, a shared registration,
  PID-based DinD shutdown and a maximum of 20 jobs; do not enable it as-is.
- Both workers are amd64. One uses a ZFS PVC; the other is pinned to k8s-amd64-1 and uses hostPath
  storage. Host-mode and Docker-mode workflows are supported.
- [KEDA](../system/keda/kustomization.yaml) is already declared (chart 2.21.1). Its existing
  authentication resources need review against the current Forgejo scaler.
- [Shared sccache](shared-s3-sccache-deployment.md) has been deployed since November 6:
  local disk L0 + MinIO S3 L1, 200 GiB hard quota, seven-day object expiry.
- [Rust caching measurements](../docs/conventions/rust-build-caching.md) from November 19:
  push/PR hit rates 94.5%/64.7%, S3 hit latency 14–37 ms versus local 4–12 ms, bucket usage
  ~40 GiB (85 GiB peak). These were combined local/remote hit rates, not a remote-only benchmark.
  PR cache-key mismatches and test execution dominate some workloads. A historical median of
  six seconds for short jobs means startup overhead may outweigh scale-to-zero savings.
- The [runner quota](../platform/ci-runners/resources/resource-quota.yaml) is 16 GiB requested
  and 48 GiB limited memory; adding a heavy worker alongside both current workers may exceed it.
  See [memory incident](../docs/troubleshooting/ci-runners-memory-overcommit.md) and
  [disk incident](../docs/troubleshooting/ci-runner-amd64-disk-full.md).

This is a static GitOps review, not a live capacity assessment. Refresh metrics and effective
versions before implementation.

## Target architecture

```text
Forgejo Actions queue
        |
        v
KEDA Forgejo scaler -> ScaledJob(s) -> one runner pod per job
                                          |
                         +----------------+----------------+
                         |                |                |
                    MinIO sccache    OCI registry     dependency cache
                    (existing)       (if needed)      (if needed)
```

KEDA observes demand; the runner uses a unique, short-lived registration and exits after one job.
Use supported Forgejo ephemeral registration APIs and the current runner's lifecycle interface.
If provisioning requires a privileged API credential, use a small trusted registrar outside the
job execution environment rather than passing that credential to workflow code. Reuse Vault and
External Secrets; keep runner identity, scaler authentication and cache permissions separate.
Verify scaler/API version compatibility, label matching, queued versus running job accounting,
registration/revocation, concurrent claims and orphan reconciliation before rollout. Do not assume
that KEDA itself manages runner identities or that each pod is bound to an exact queued job.

Start with the existing supported runner image and execution model (runc). Use disk-backed
emptyDir for workspace, Docker state and local cache; share mounts only within a single pod.
Use a Kubernetes native sidecar for DinD where required, not fixed-PID polling. Host-mode jobs run
inside the runner container, Docker-mode jobs consume the daemon cgroup; size both accordingly.
Avoid introducing Kata, a new operator, a new storage system or an execution engine migration
in the first pilot. Reconsider isolation separately; ephemeral pods alone are not a security sandbox.

### Cache strategy

| State | Initial pilot | Follow-up only if needed |
| --- | --- | --- |
| Compiler output | Per-job disk L0 + existing S3 L1 | Tune retention and quota from measurements |
| Cargo registry/git and toolchain | Stable paths; pinned runner image where appropriate | Dependency proxy or scoped remote Actions cache |
| Cargo target / incremental state | Disposable | Evaluate only if non-cacheable work regresses |
| pnpm store and other dependencies | Disposable initially | Remote package/action cache |
| Docker image store | Disposable DinD; pinned job/base images | Pull-through mirror for measured repeated pulls |
| BuildKit layers | Measure cold build first | Registry cache, branch/trust scoped |
| BuildKit cache mounts | Disposable | Targeted Dockerfile changes or independent builder if justified |
| Forgejo Actions cache | Do not assume local cache survives | Shared compatible cache service if needed |

Keep the existing sccache version, toolchain, profiles, flags, CARGO_HOME, CARGO_TARGET_DIR,
path normalization and stable workspace shape for the first comparison. Do not change compiler
cache keys inadvertently; see [Cargo environment pitfalls](../docs/troubleshooting/sccache-cargo-env-cache-keys.md).
Preinstall the pinned sccache binary if the per-job bootstrap is measurable. Preserve the existing
action contract, but ensure each job owns its daemon. Check that secondary S3 uploads complete
before pod termination (the current L0-first policy can publish asynchronously); test graceful
shutdown and remote unavailability, without treating background uploads as guaranteed durable.
If needed, evaluate a synchronous write policy and measure its wall-time cost.

Use distinct read-only and read/write identities enforced by the storage backend. Untrusted PRs
must not receive a writable shared compiler cache or registry credential, even if an action sets
a read-only flag. Separate trusted and untrusted execution pools/labels and verify Forgejo-side
authorization; labels alone are not a security boundary. Do not expose registration credentials,
Kubernetes service account tokens, host mounts or a host Docker socket to job code. Retain the
existing trust restrictions until these checks pass. Cache contents are disposable, not backups.

For OCI builds, benchmark Buildx registry cache exports/imports (mode=max) using the existing
registry, a compatible driver and separate cache references per image/platform/trust domain.
Only trusted workflows publish shared main caches. Cache mounts are not automatically exported
with registry layers. Avoid adding a persistent remote builder unless evidence warrants it.

## Migration phases

| Phase | Deliverable | Exit gate |
| --- | --- | --- |
| 0. Baseline | Read-only inventory of effective Forgejo/runner/KEDA versions, queued labels, workflows, node capacity, disk and MinIO metrics | Representative warm and cold baseline; safe scheduling budget and trust model agreed |
| 1. Pilot | Separate ScaledJob with exclusive pilot label, maxReplicaCount 1, minReplicaCount 0, capacity 1; retain both existing StatefulSets | One-job identity and sidecar lifecycle, cancellations, failure/timeout/orphan cleanup and scale-to-zero verified |
| 2. Cache benchmark | Same commit and runner shape on persistent versus ephemeral workers; sccache S3 only as shared cache | Wall-time, cache publication, resource and backend gates met, or bottleneck identified |
| 3. Targeted cache fixes | Registry BuildKit cache or dependency/image caching only for proven bottlenecks | Relevant workload meets gates without weakening trust boundaries |
| 4. Progressive migration | Move eligible heavy Rust and OCI jobs by label, then consider short jobs and releases | Stable queue times and capacity through representative busy periods; release credentials verified |
| 5. Retire legacy state | Remove unused StatefulSets and GC scripts in separate approved changes | No jobs depend on legacy labels or cache paths; rollback window completed |

### Scheduling and lifecycle

- Determine live allocatable CPU, RAM and ephemeral storage, non-CI peaks, eviction thresholds
  and current namespace quota before admitting the pilot. Preserve the control plane and backup
  workloads. Prefer a suitable worker, not the control-plane node, for heavy jobs.
- A pilot can replace one drained legacy worker if coexistence exceeds safe capacity; do not
  automatically increase quota or overcommit memory. Keep the other worker available.
- Define CPU/memory/ephemeral-storage requests and limits for each container and emptyDir size
  limits. Keep low-priority scheduling; avoid RAM-backed workspaces. Cap Cargo parallelism and
  set per-profile maxReplicaCount based on actual node capacity, not queue depth alone.
- Use bounded startup/registration retries, explicit active deadlines, completed Job TTL,
  graceful termination and conservative retry/backoff semantics. Verify cancellation and
  duplicate-job behavior before enabling retries; clean stale registrations after failures.
- Start with one pilot profile. Split into light (no DinD where possible), Rust and Docker
  profiles only where workflow requirements differ. If very short jobs regress, keep a small
  warm worker or evaluate a supported warm-pool mechanism rather than forcing scale-to-zero.

## Benchmark and acceptance

Run matched builds on the same node class, pinned image, toolchain, commit, job steps, compiler
settings and concurrency. Measure cold and warm cache conditions separately; run at least five
paired repetitions per representative workflow initially, more if variance is high. Do not clear
shared caches or write benchmark data without deployment/benchmark approval.

Compare a warm persistent worker against an ephemeral worker with a cold L0 and warm S3; also
measure an ephemeral cold-S3 run using a separately scoped cache if needed. Record checkout,
dependency downloads, compilation, linking, tests, Docker pulls/build/push, teardown, queue wait
and pod-ready latency. Include host-mode Rust validation, release builds, Docker builds and short
jobs. Use per-job SCCACHE_STATS and existing Grafana/Prometheus/Loki dashboards; fill observability
gaps for container jobs. A combined hit rate is not proof of cross-pod S3 reuse.

Proposed acceptance thresholds (confirm after baseline; not measured guarantees):

| Metric | Gate |
| --- | --- |
| Warm end-to-end job duration | Median regression at most 10% versus matched persistent baseline |
| Rust cacheable hit rate | Target >=90% for matched warm workflows; investigate key mismatches |
| Queue-to-completion latency | No regression for migrated workload; improve under concurrent load within safe capacity |
| Scale-to-zero | No heavy worker pods when idle, after the configured completion/cleanup window |
| Registration lifecycle | No stale registrations after cleanup window; one execution per job, no lost jobs |
| Reliability | No unexpected OOM, eviction, failed image pulls, S3 rejected PUTs or cache-related job failures |
| Storage and backups | No meaningful regression in MinIO latency, capacity headroom or backup health |
| Security | Backend-enforced trust separation; no broad credentials in untrusted jobs |

Monitor p95 latency and failure rate as well as median, and observe a representative busy week
before retirement. Revisit quota and expiry only with measured demand, protecting the shared
MinIO backup consumers. See [sccache observability](sccache-s3-observability.md) and
[follow-up checks](ci-runners-sccache-follow-up-todo.md).

## Rollback and approval boundaries

- This PR contains documentation only. No live resources, Vault secrets, workflow labels or
  ArgoCD configuration are changed.
- Implementation PRs should be small and independent; keep the pilot excluded from active
  kustomization until an explicitly approved rollout. Validate rendered resources with
  kustomize/Helm where applicable, pre-commit and a disposable integration environment.
- Deploy via committed configuration and ArgoCD after approval. No direct kubectl mutations.
- On regression, stop routing new jobs to the pilot, drain or cancel explicitly as appropriate,
  revert the pilot GitOps change and restore legacy routing. Keep legacy registration,
  configuration and caches intact throughout the pilot and rollback window.
- Do not delete PVCs/PVs or hostPath data as part of automated cleanup. Any storage retirement
  requires a separate owner-approved operation; retained ZFS volumes need explicit accounting.
- Do not retire the custom runner image until upstream feature parity, compatibility and release
  workflows are verified.

## Open decisions for implementation

1. Current Forgejo scaler/API combination and least-privilege registration mechanism.
2. Live worker headroom, safe pilot placement and whether one existing worker must be drained.
3. Whether existing Calypso actions need changes to reliably publish S3 artifacts at exit.
4. Whether short jobs justify a warm worker and whether any remote dependency cache is necessary.
5. Registry cache compatibility and measured value; evaluate only after the sccache-first pilot.

## References

- [KEDA Forgejo scaler](https://keda.sh/docs/2.21/scalers/forgejo/)
- [Forgejo Actions runner documentation](https://forgejo.org/docs/next/admin/actions/)
- [Kubernetes native sidecars](https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/)
- [Docker BuildKit cache backends](https://docs.docker.com/build/cache/backends/)
- [Repository deployment rules](../AGENTS.md)
