# Plan: elastic Forgejo CI runner pool

**Status:** Proposed — design only, no deployment approved (updated 2026-12-10).

## Goal

Grow CI from two fixed workers into a pool that scales with the Forgejo queue, without losing the
build performance reached with sccache (about 95% Rust cache hits on push and PR jobs). Use the
existing KEDA, Forgejo, Vault and MinIO deployments. Reduce persistent Docker/workspace state,
cleanup scripts and CI-induced node pressure.

Scaling must not mean cold caches. Execution becomes ephemeral; caches stay warm and are reused by
every pod in the pool. The pool also gets one build-environment contract, so any pod, on any node,
produces the same cache keys and can reuse outputs that trusted CI already built and tested.

## Current state (2026-12-10)

- [CI runner kustomization](../platform/ci-runners/kustomization.yaml) deploys two single-replica
  StatefulSets with capacity 1 each: `ci-runner-0` on prusik (ZFS PVC `fast-ci-zfspv`) and
  `ci-runner-amd64-0` pinned to k8s-amd64-1 (hostPath). A third worker runs outside the cluster
  as docker compose on a desktop host (capacity 2, 12 GiB). The original
  [ScaledJob](../platform/ci-runners/resources/scale-job.yaml) is deliberately disabled because
  ephemeral workers would lose caches. It uses an old runner image, a shared registration,
  PID-based DinD shutdown and a maximum of 20 jobs; do not enable it as-is.
- [KEDA](../system/keda/kustomization.yaml) is already declared (chart 2.21.1). Its existing
  authentication resources need review against the current Forgejo scaler.
- [Shared sccache](shared-s3-sccache-deployment.md): two leased 5 GiB L0 disk slots per worker
  under `/cache/sccache-slots`, chained with the MinIO `sccache` bucket (200 GiB quota, seven-day
  expiry). PR jobs are read-only on S3.
- Measured over 14 days ([Rust caching](../docs/conventions/rust-build-caching.md)):
  - push 95.5% / PR 95.1% hit rate, 0 cache errors in 888 jobs;
  - the local L0 slot serves 98% of PR hits and 80% of push hits (S3 share 1.7% / 20%);
  - container jobs that have no local slot reach 85–88% with S3 doing ~75% of the hits;
  - bucket 52/200 GiB, ~6.8 GiB written per day, 0 rejected PUTs.
- CI wall time is test-bound, not compile-bound: test phase 650–2,080 s, clippy 157–375 s.
- Each worker is busy about 30% of the time; demand is bursty. CPU throttling is 2–4%.
- The [memory overcommit](../docs/troubleshooting/ci-runners-memory-overcommit.md) OOMs (44 runner
  restarts, 2026-11-26 to 2026-12-03) stopped after workflow-side fixes: Cargo jobs sized to one
  per 8 GiB, `debug = 0` for workspace crates and stopping resident Gradle daemons. A single
  heavy test link still peaks at 9–10 GiB.
- prusik has little headroom: pod memory requests already equal allocatable, daily
  `MemAvailable` dips reach 3–4 GiB, and swap shares the disk with etcd
  ([swap thrash](../docs/troubleshooting/prusik-etcd-swap-thrash.md)). k8s-amd64-1 has 16 GiB.
  Today there is room for about one heavy job per node.
- The [runner quota](../platform/ci-runners/resources/resource-quota.yaml) is 16 GiB requested
  and 48 GiB limited memory.

**Implication:** an ephemeral pod with an empty L0 drops from ~95% to the ~86% S3-only rate and
also loses the Cargo registry, toolchains, Gradle cache, Docker images and the ~3 min sccache
bootstrap. Ephemeral execution alone is a regression; it needs the cache design below.

## Design principles

1. **Ephemeral execution, persistent caches.** Each node keeps a fixed set of cache slots
   (sccache L0, Cargo registry/git, toolchains, Gradle, nextest/sqlx binaries). A job pod leases
   one slot for its lifetime and returns it. The number of slots bounds concurrency per node.
2. **One build-environment contract.** Every pool profile produces identical compiler cache keys.
3. **Trusted writers only.** Only trusted main/release jobs write to shared caches and result
   stores; everything else reads.
4. **Admission by memory, not queue depth.** Real requests and a node budget decide how many jobs
   run, so scaling cannot recreate the overcommit incidents.

### Cache slots

| State | Pool design | Follow-up only if needed |
| --- | --- | --- |
| Compiler output | Leased per-node L0 slot + existing S3 L1 | Raise slots to 8–10 GiB; tune quota/expiry |
| Cargo registry/git and toolchain | Leased slot; toolchain also baked into the image | Dependency proxy |
| sccache binary | Baked into the runner image at the pinned revision | — |
| Cargo target / incremental state | Disposable | Evaluate only if non-cacheable work regresses |
| pnpm, Gradle, nextest, sqlx-cli | Leased slot | Remote package/action cache |
| Docker image store | Per-node persistent store or pull-through mirror | Measure repeated pulls first |
| BuildKit layers | Measure cold build first | Registry cache, branch/trust scoped |
| Forgejo Actions cache | Do not assume local cache survives | Shared compatible cache service if needed |

Slots are per node and per trust domain: a slot written by an untrusted job is never leased to a
trusted one. On prusik they live on the `fast/ci` ZFS pool; on other nodes on local disk. Slot
leasing can reuse the current sccache slot lock mechanism. Cache contents are disposable, not
backups.

### Build-environment contract

sccache hashes every `CARGO_*` environment variable except `CARGO_MAKEFLAGS`, `CARGO_BUILD_JOBS`,
`CARGO_ENCODED_RUSTFLAGS` and `CARGO_REGISTRIES_*`
([pitfall](../docs/troubleshooting/sccache-cargo-env-cache-keys.md)). Any difference between pool
profiles splits the cache. The contract:

- One script or action, sourced by every Rust job, fixes `CARGO_HOME`, `CARGO_INCREMENTAL=0`,
  `RUSTC_WRAPPER`, `SCCACHE_BASEDIRS` and the workspace path shape.
- Runner images set no `CARGO_*` variables. Settings such as CA bundles go in
  `$CARGO_HOME/config.toml` (`[http] cainfo`), which sccache does not hash.
- CI-specific profile settings (`debug = 0` for workspace crates) move into a named Cargo profile
  in the repository instead of being appended at job time.
- All runner images use the same `ci-runner` base digest, updated by one Renovate group, with the
  pinned sccache preinstalled.

Each change to the contract re-keys the cache once; schedule it like a toolchain bump and watch
the hit rate recover on main. Other trusted build environments (for example the workstation, which
gets 0 S3 hits today) can read the cache once they adopt the same contract.

### Reusing CI outputs

Because CI is test-bound, reusing results saves more than reusing compiler output.

- **Validation result by git tree.** When Validation passes, CI records `HEAD^{tree}` with the
  result. A push to main whose tree equals an already-validated PR head (an up-to-date squash
  merge) can skip the test phase. Exact and cheap.
- **Binaries by input hash.** Key: toolchain, `Cargo.lock`, profile, features, target and hashes of
  the source directories of the crate's dependency closure (`cargo metadata`). Trusted main builds
  publish; other jobs fetch instead of rebuilding. Today the `rust-binaries` artifact is keyed by
  run with one-day retention.
- **Test skipping by input hash** (later, optional). Extends the binary key with non-Rust inputs
  (migrations, fixtures, service image versions). It is approximate (`include_str!`, `env!` and
  files outside the crate can give a false pass), so use it for PRs only and keep full runs on main
  or nightly. If it proves valuable, a hermetic build system is the rigorous version.
- Upload the nextest `junit.xml` as the data source; it is written today but not kept.

## Target architecture

Components marked `[new]` must be added; the rest already exist.

```text
                     Forgejo (Actions queue, registrations, packages)
                            │ queued jobs per label
                            ▼
        KEDA Forgejo scaler ──── TriggerAuthentication [new]
                            │
      ┌─────────────────────┼──────────────────────┐
      ▼                     ▼                      ▼
ScaledJob light [new] ScaledJob rust [new]  ScaledJob docker [new]
(no DinD, small)      (heavy, worker nodes) (DinD native sidecar)
      │                     │                      │
      └──────────┬──────────┴──────────┬───────────┘
                 │ (optional) Kueue: memory budget + priority [new]
                 ▼
    one-job runner pod ── ephemeral registration ◄── registrar [new]
    image: forgejo-runner-gc + pinned sccache + build-env contract [new]
                 │
 ┌───────────────┼─────────────────┬──────────────────┬──────────────┐
 ▼               ▼                 ▼                  ▼              ▼
per-node cache  MinIO `sccache`  MinIO `ci-results`  OCI registry   pull-through
slots [new]     (S3 L1)          [new]               (Forgejo)      image mirror
trusted /       ro/rw identities tree-hash results,                 [new, optional]
untrusted       [new]            input-hash binaries,
sccache L0, cargo,               junit
toolchains, gradle
 │
prusik: fast/ci ZFS · k8s-amd64-1: local disk

Vault + External Secrets: registrar token, scaler token, MinIO identities
Prometheus / Loki / Grafana: SCCACHE_STATS, pool dashboard + alerts [new]
```

### Components to add

| # | Component | What | Phase |
| --- | --- | --- | --- |
| 1 | Runner image update | `forgejo-runner-gc` with pinned sccache, no `CARGO_*` env, shared base digest | 1 |
| 2 | Build-environment script/action | Same `CARGO_HOME`, wrapper and path settings for every Rust job (workflow repository change) | 1 |
| 3 | KEDA `ScaledJob` per profile + `TriggerAuthentication` | `light`, `rust`, `docker`, each with its own `maxReplicaCount` | 2 |
| 4 | Runner registrar | Small trusted Deployment that creates/revokes one-job registrations; skip if native ephemeral registration is enough | 2 |
| 5 | Orphan cleanup CronJob | Removes stale registrations and stuck runner pods | 2 |
| 6 | Per-node cache slot storage | Slot root per node (ZFS dataset on prusik, local disk on k8s-amd64-1), trusted/untrusted split | 3 |
| 7 | Slot lease | Lock file per slot like today's sccache slots; a lease controller only if that is not enough | 3 |
| 8 | MinIO identities + Vault/ExternalSecrets | `sccache` read-only and read/write; `ci-results` write for trusted jobs only | 3–4 |
| 9 | MinIO bucket `ci-results` | Tree-hash results, input-hash binaries, junit; quota and retention (or Forgejo generic packages) | 4 |
| 10 | Pool dashboard + alerts | Queue depth, pod-ready latency, slot occupancy, hit rate per profile, OOM/evictions | 2–5 |
| 11 | Kueue (optional) | Only if several workloads must share one node memory budget with priorities | 5 |
| 12 | Pull-through image mirror (optional) | Only if repeated image pulls are measured as a bottleneck | 5 |

Forgejo, KEDA, Vault, External Secrets, MinIO, the OCI registry and monitoring already exist.

### Runner lifecycle

KEDA observes demand; the runner uses a unique, short-lived registration and exits after one job.
Use supported Forgejo ephemeral registration APIs and the current runner's lifecycle interface.
If provisioning requires a privileged API credential, use a small trusted registrar outside the
job execution environment rather than passing that credential to workflow code. Reuse Vault and
External Secrets; keep runner identity, scaler authentication and cache permissions separate.
Verify scaler/API version compatibility, label matching, queued versus running job accounting,
registration/revocation, concurrent claims and orphan reconciliation before rollout. Do not assume
that KEDA itself manages runner identities or that each pod is bound to an exact queued job.

Profiles: `light` (no DinD, small requests), `rust` (heavy, leased slot) and `docker` (DinD
sidecar). Use a Kubernetes native sidecar for DinD, not fixed-PID polling. Host-mode jobs run
inside the runner container, Docker-mode jobs consume the daemon cgroup; size both accordingly.

### Admission and capacity

- Requests must reflect measured peaks (heavy Rust ≈ 10–12 GiB, light jobs well under 2 GiB).
  Low requests with high limits caused the memory incidents.
- Use a memory budget per node that leaves room for the control plane, Forgejo, backups and other
  bursty workloads. KEDA `maxReplicaCount` per profile is the simple form; a queueing layer such as
  Kueue (quota plus priority: main > release > PR) is the option if several workloads must share
  one budget.
- Prefer worker nodes for heavy jobs; keep prusik for at most one heavy job until it has more RAM.
- The pool only adds heavy-job throughput once capacity exists (more RAM on prusik, k8s-amd64-1
  upgraded to 32 GiB, or another CI node). Until then its value is
  clean state, isolation and elastic light jobs.

### Trust and isolation

Use distinct read-only and read/write identities enforced by the storage backend. Untrusted PRs
must not receive a writable shared compiler cache, result store or registry credential, even if an
action sets a read-only flag. Separate trusted and untrusted pools/labels and verify Forgejo-side
authorization; labels alone are not a security boundary. Do not expose registration credentials,
Kubernetes service account tokens, host mounts or a host Docker socket to job code. Cache contents
are disposable, not backups.

Start with runc. Ephemeral pods alone are not a sandbox; if untrusted jobs later need a sandboxed
runtime (gVisor or Kata), benchmark Validation cold and warm under each first: file-heavy compiles
and DinD are where sandbox overhead shows.

For OCI builds, benchmark Buildx registry cache exports/imports (mode=max) using the existing
registry, a compatible driver and separate cache references per image/platform/trust domain.
Only trusted workflows publish shared main caches.

## Migration phases

| Phase | Deliverable | Exit gate |
| --- | --- | --- |
| 0. Baseline | Effective Forgejo/runner/KEDA versions, queued labels, per-job wall time and memory peaks, node headroom | Warm baseline per workflow; memory budget and trust model agreed |
| 1. Environment contract | Shared env script, no `CARGO_*` in images, profile in `Cargo.toml`, one base digest, sccache baked in | Hit rate back to ≥ 95% on main after the one-time re-key |
| 2. Light pool | ScaledJob `light` profile, maxReplicaCount 2, scale to zero; keep both StatefulSets | Registration lifecycle, cancellation, orphan cleanup; short jobs no slower than today |
| 3. Leased slots | Per-node slot volumes and lease; one `rust` ScaledJob on a worker node, maxReplicaCount 1 | Same-commit Validation within 10% of the persistent worker, hit rate ≥ 90% |
| 4. Output reuse | Tree-hash Validation results, input-keyed binaries, junit upload | Measured test/build time saved on main merges |
| 5. Scale out | Raise maxReplicaCount per node as capacity grows; move heavy and Docker jobs | Stable queue times and no OOM/eviction through a busy week |
| 6. Retire legacy | Remove StatefulSets and GC scripts in separate approved changes | No jobs depend on legacy labels or paths; rollback window completed |

## Benchmark and acceptance

Run matched builds on the same node class, pinned image, toolchain, commit, job steps, compiler
settings and concurrency. Measure cold and warm cache conditions separately; at least five paired
repetitions per representative workflow, more if variance is high. Do not clear shared caches or
write benchmark data without approval.

Record checkout, dependency downloads, compilation, linking, tests, Docker pulls/build/push,
teardown, queue wait and pod-ready latency. Use per-job `SCCACHE_STATS` in Loki and the MinIO
metrics. A combined hit rate is not proof of cross-pod S3 reuse.

| Metric | Gate |
| --- | --- |
| Warm end-to-end job duration | Median regression at most 10% versus matched persistent baseline |
| Rust cache hit rate | ≥ 95% push, ≥ 90% PR, matching today's levels |
| Queue-to-completion latency | No regression; improves under concurrent load within safe capacity |
| Scale-to-zero | No pool pods when idle, after the completion/cleanup window |
| Registration lifecycle | No stale registrations; one execution per job, no lost jobs |
| Reliability | No OOM, eviction, failed image pulls, rejected S3 PUTs or cache-related failures |
| Node health | No new `MemAvailable` dips below the eviction-soft threshold on any node |
| Storage and backups | No meaningful regression in MinIO latency, capacity headroom or backup health |
| Security | Backend-enforced trust separation; no broad credentials in untrusted jobs |

Monitor p95 and failure rate as well as the median. See
[sccache observability](sccache-s3-observability.md) and
[follow-up checks](ci-runners-sccache-follow-up-todo.md).

## Rollback and approval boundaries

- This PR contains documentation only. No live resources, Vault secrets, workflow labels or
  ArgoCD configuration are changed.
- Implementation PRs should be small and independent; keep the pool excluded from the active
  kustomization until an explicitly approved rollout. Validate rendered resources and run
  pre-commit.
- Deploy via committed configuration and ArgoCD after approval. No direct kubectl mutations.
- On regression, stop routing new jobs to the pool, revert the GitOps change and restore legacy
  routing. Keep legacy registration, configuration and caches intact throughout.
- Do not delete PVCs/PVs or hostPath data as part of automated cleanup. Any storage retirement
  requires a separate owner-approved operation.

## Open decisions

1. Forgejo scaler/API combination and least-privilege registration mechanism.
2. Slot lease mechanism: per-node volumes with a lock file, or a small lease controller.
3. Where the result and artifact store lives (Forgejo packages, MinIO bucket) and its retention.
4. Capacity path for heavy jobs: prusik RAM, k8s-amd64-1 to 32 GiB, or a dedicated CI node.
5. Whether untrusted jobs need a sandboxed runtime, and its measured cost.

## References

- [KEDA Forgejo scaler](https://keda.sh/docs/2.21/scalers/forgejo/)
- [Forgejo Actions runner documentation](https://forgejo.org/docs/next/admin/actions/)
- [Kubernetes native sidecars](https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/)
- [Kueue](https://kueue.sigs.k8s.io/docs/overview/)
- [Docker BuildKit cache backends](https://docs.docker.com/build/cache/backends/)
- [Repository deployment rules](../AGENTS.md)
