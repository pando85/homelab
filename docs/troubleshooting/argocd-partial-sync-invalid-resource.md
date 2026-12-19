# ArgoCD partial sync: one invalid resource applies the rest and masks itself

## Problem

An app stays `OutOfSync` with `operationState.phase: Running` for many minutes after what looks like a
ConfigMap-only change. Confusingly, the ConfigMap change **does** apply and the pod restarts carrying the
new config — yet the app never reaches `Synced`, and a workload change that is present in git (e.g. a new
init container) never appears on the live object. "The pod has the new config" is mistaken for "the sync
worked".

## Root Cause

Two independent behaviors combine:

1. **A latent invalid workload spec.** app-template `persistence.*.advancedMounts` mounted the same path
   on the same container from two different persistence items (e.g. `/forkline-routing` from both the
   `data` PVC and the `forkline-files` ConfigMap). Kubernetes rejects duplicate
   `volumeMounts[].mountPath` (`must be unique`), so that StatefulSet can never be applied. The bug can
   sit unnoticed for a while because the live object predates the commit that introduced it.
2. **ArgoCD applies resources independently.** The valid ConfigMap syncs fine while the StatefulSet patch
   fails. The single failed resource keeps the whole app `OutOfSync` and the operation retrying, but it
   does **not** roll back the resources that already succeeded.

Reloader then masks the gap: it sees the ConfigMap change and triggers a rolling restart of the **live**
(old, valid) StatefulSet. The new pod picks up the new ConfigMap content while still lacking the new init
container. A reloader-restarted pod is therefore **not** evidence that the workload spec synced.

## How to Diagnose

Read the per-resource sync result — the app-level status alone hides which resource failed:

```bash
kubectl --context=grigri -n argocd get application <app> \
  -o jsonpath='{range .status.operationState.syncResult.resources[*]}{.kind}/{.name}: {.status}{" | "}{.message}{"\n"}{end}'
```

Look for `SyncFailed` and the API validation message (e.g. `spec.template.spec.initContainers[1].volumeMounts[2].mountPath: Invalid value: "/forkline-routing": must be unique`).

Compare the live workload against the rendered one:

```bash
kubectl --context=grigri -n <ns> get statefulset <name> \
  -o jsonpath='{range .spec.template.spec.initContainers[*]}{.name}{"\n"}{end}'
helm template --include-crds --namespace <ns> <release> apps/<name>/   # inspect volumeMounts per container
```

For app-template charts, assert `mountPath` uniqueness per container after any `advancedMounts` edit.

## Fix / Workaround

Mount a path from exactly one persistence item. For hermes-5, `install-foreman-routing` gets
`/forkline-routing` from the `forkline-files` ConfigMap (the plugin source) and only `/opt/data` from the
`data` PVC; the redundant `data`-PVC `/forkline-routing` mount was removed (`d9e03754b`). The StatefulSet
then synced, the init container appeared, and the app reached `Synced` + `Healthy`.

**Lesson:** when an app is stuck `OutOfSync`/`Progressing` but "the change seems applied", check
`operationState.syncResult.resources[].message` for a single failed resource before assuming the whole
sync failed — and don't trust a reloader-restarted pod as proof the workload spec synced.
