# Kaniop Kanidm storage resize (PVC expansion)

## Problem

Changing `Kanidm.spec.storage.volumeClaimTemplate.spec.resources.requests.storage` in git
(e.g. 2Gi → 10Gi) never reaches the cluster on kaniop < 0.27.2. The ArgoCD `kanidm` application
shows `Synced`/`Healthy` only because git was reverted to the live value; the failed operation
remains visible in `status.operationState`:

```
Kanidm/kanidm: SyncFailed - Kanidm.kaniop.rs "kanidm" is invalid:
spec: Invalid value: spec.storage is immutable after creation.
...
Operation terminated, triggered by controller sync timeout (retried 3 times).
```

History: `0569b236b` (2026-12-25) tried 2Gi → 10Gi, the sync failed as above, and `1632ca3e5`
reverted git to stop the retries. The PVCs were expanded to 10Gi out of band in the meantime,
leaving git/CR/StatefulSet at 2Gi and the PVCs at 10Gi — drift the old operator never reconciles.

## Root Cause

Two layers of immutability:

1. **CRD CEL validation** (kaniop ≤ 0.27.1): `spec.storage` and `replicaGroups[].storage` carry
   `x-kubernetes-validations` rules rejecting any change after creation. This is an API-server
   rejection, not the webhook — the error format is `spec: Invalid value: ...`.
2. **StatefulSet `volumeClaimTemplates`** are immutable in Kubernetes itself; even with the CRD
   rule gone, the operator must recreate the StatefulSet to change the template.

## How to Diagnose

Cluster access: `kubectl --context=grigri ...` (the context lives in `~/.kube/config.d/grigri.yaml`
if it is not in the default kubeconfig; then also pass `--kubeconfig ~/.kube/config.d/grigri.yaml`).

```bash
# The failed sync and its exact resource error
kubectl --context=grigri get application -n argocd kanidm \
  -o jsonpath='{.status.operationState.phase} {.status.operationState.message}'

# Reproduce the rejection without persisting anything (server-side dry-run)
kubectl --context=grigri patch kanidm -n kanidm kanidm --type=merge --dry-run=server \
  -p '{"spec":{"storage":{"volumeClaimTemplate":{"spec":{"resources":{"requests":{"storage":"10Gi"}}}}}}}'

# Is the CEL rule still present? (empty list = kaniop >= 0.27.2 CRDs applied)
kubectl --context=grigri get crd kanidms.kaniop.rs -o json | python3 -c "import json,sys; print(json.load(sys.stdin)['spec']['versions'][0]['schema']['openAPIV3Schema']['properties']['spec'].get('x-kubernetes-validations',[]))"

# Sizes at each layer: CR vs StatefulSet template vs live PVCs
kubectl --context=grigri get kanidm -n kanidm kanidm \
  -o jsonpath='{.spec.storage.volumeClaimTemplate.spec.resources.requests.storage}'
kubectl --context=grigri get sts -n kanidm kanidm-default \
  -o jsonpath='{.spec.volumeClaimTemplates[0].spec.resources.requests.storage}'
kubectl --context=grigri get pvc -n kanidm
```

## Fix

**kaniop 0.27.2** (2026-12-28, PR [#1330](https://github.com/pando85/kaniop/pull/1330), issue
[#1329](https://github.com/pando85/kaniop/issues/1329)) removes the CEL immutability rules and adds
storage expansion. Applied here in `972e9cee3` (chart bump) + `2bd71cff7` (re-apply 10Gi):

1. Bump the chart in `system/kaniop/kustomization.yaml` (Renovate normally does this).
2. The chart's `crd-apply` Job (`helm.sh/hook: pre-install,pre-upgrade`, rendered by kustomize and
   mapped to an ArgoCD PreSync hook) applies the new CRDs with the new operator image **before** the
   operator Deployment rolls out. No manual CRD apply needed.
3. Re-apply the desired size in `system/kanidm/templates/kanidm.yaml` and push. If the `kanidm` app
   syncs before the kaniop CRD update lands, it fails once and the ArgoCD retry backoff (1m → 16m)
   covers the race — it converges on the next attempt.
4. The operator logs
   `native StatefulSet volumeClaimTemplate update not supported, using orphan-recreate recovery for storage expansion`,
   then: patches the PVCs to the desired size → validates the replacement StatefulSet with a dry-run
   CREATE → deletes the old StatefulSet with **orphan** propagation (pods and PVCs survive) →
   recreates it with the new template, adopting the existing pods (labels) and PVCs (names).

Constraints:

- **Increases only** — decreases are rejected (PVCs cannot shrink). If the PVCs were already expanded
  out of band, set git to the live PVC size, not below it.
- The StorageClass must have `allowVolumeExpansion: true` (`openebs-zfspv` does). Otherwise the
  operator sets `StorageExpansion=False` / `VolumeExpansionNotSupported` and waits for a spec change.
- Other storage fields (type, storageClassName, accessModes) stay immutable.
- Expect a rolling pod restart anyway when the operator bump itself changes the pod template; the
  orphan-recreate itself adopts running pods.

## Caveat: stale CR status after the orphan-recreate (v0.27.2 bug)

After the expansion, the Kanidm CR status can stay stale for **up to 24 h**:
`Progressing=True (ReplicaCreation)`, `availableReplicas`/`updatedReplicas` frozen at the old
StatefulSet's last numbers, while the pods are Ready, replication succeeds and the service is
healthy. Observed here: status frozen at the 04:19:43 reconcile, no `reconciling Kanidm` log entry
afterwards despite the recreated StatefulSet reaching `readyReplicas=2`.

Source analysis (v0.27.2):

- Status is computed from the **reflector cache**, not live API reads
  (`libs/operator/src/kanidm/reconcile/status.rs`, `update_status` reads `stateful_set_store`).
  The final status update of the orphan-recreate reconcile runs before the new StatefulSet's status
  has propagated into the cache.
- The reconciler always requeues after `DEFAULT_RECONCILE_INTERVAL = 24 h`
  (`libs/operator/src/kanidm/reconcile/mod.rs:86,1717`); the controller has **no periodic resync**.
- The recreated StatefulSet carries the right watch label (`app.kubernetes.io/managed-by=kaniop-kanidm`)
  and ownerReference, so its status events *should* trigger a reconcile via `owns_shared_stream`
  (no generation predicate) — they apparently don't reach the controller (suspected subscriber
  event drop/dedup). Unreported upstream as of v0.27.2.

Impact is cosmetic: `Available=True (ReplicaReady)`, ArgoCD stays `Synced` (CR spec matches git).
It self-heals on the 24 h requeue or on the next Kanidm CR change applied by ArgoCD. Do **not**
"fix" it with `kubectl annotate/patch` — that is GitOps drift and `selfHeal` reverts it.

## Verification

```bash
kubectl --context=grigri get application -n argocd kaniop kanidm  # Synced/Healthy, op Succeeded
kubectl --context=grigri get sts -n kanidm kanidm-default \
  -o jsonpath='{.status.readyReplicas}'                           # 2
kubectl --context=grigri get pvc -n kanidm                        # request == capacity == desired
kubectl --context=grigri logs -n kanidm kanidm-default-1 --tail=20 | grep 'Replication Success'
curl -s -o /dev/null -w '%{http_code}' https://idm.grigri.cloud/status  # 200
```
