# Restore a volume from a ZFS snapshot

`pvc-restore` restores an approved volume from one of its daily snapshots. It stops the app, restores,
and starts the app again. It runs inside the Hermes pod.

| Mode | What it does |
|---|---|
| `files` | A Job mounts a clone of the snapshot and the live volume, checks the files and replaces them. A `pre-restore-*` snapshot is taken first |
| `rollback` | `prusik` swaps the whole dataset with a clone of the snapshot. The previous state is kept in `datasets/restore-saved` |
| `undo` | Swaps the last rollback back |

```bash
pvc-restore snapshots NS PVC
pvc-restore inspect   NS PVC SNAPSHOT config.xml
pvc-restore files     NS PVC SNAPSHOT config.xml
pvc-restore rollback  --owner-ok NS PVC SNAPSHOT
pvc-restore undo      --owner-ok NS PVC
pvc-restore status    NS PVC
pvc-restore recover   NS PVC        # after the tool was killed
pvc-restore backup-check NS PVC     # what the next Velero run will do
pvc-restore cleanup   NS PVC        # print the commands that delete the leftovers
```

## Where it lives

| Part | Path |
|---|---|
| Tool, Job script, approved volumes, skill | `apps/hermes/files/restore/` |
| Permissions and admission policies | `apps/hermes/templates/restore-rbac.yaml` |
| Node script, SSH gate, key | `metal/roles/setup/files/pvc-rollback/`, tag `pvc-rollback` |
| Private key | Vault `secret/hermes/pvc-rollback`, property `id_ed25519` |

The app is held with the ResourceQuota `restore-hold` (`pods: 0` for pods without a deadline), so ArgoCD
sees no difference. While it exists, no pod of that namespace can start.

After the hold is removed the app can take up to 17 minutes to come back: the controller retries with
growing pauses (at most 1000 seconds), and each failed start during the hold makes the pause longer. This
is normal, the tool waits for it. Restoring takes about a minute by itself.

## Full volumes

The ZFS quota of a volume is the PVC size and also counts its snapshots. When it is full, apps leave empty or
cut-off files and report `not writable` or `disk I/O error`, although owner and mode are right. `status`
prints a `SPACE` line. `files` refuses on a full volume before it stops the app, because the app could not
start anyway. Raise the PVC size in Git first, then restore the files. A rollback also makes room, but only
what was written since the snapshot.

## What Kubernetes and ArgoCD see

| Object | `files` | `rollback` |
|---|---|---|
| PVC, PV, `ZFSVolume` | unchanged | unchanged: the new dataset takes the old name, so they point to it |
| Deployment, Git | unchanged | unchanged |
| Pod | deleted, its controller creates a new one | same |
| `restore-hold` quota, Jobs, clone PVC | exist during the restore, not in Git, not tracked by ArgoCD | same, without a copy Job |
| `VolumeSnapshot` | a new `pre-restore-*` | newer ones stay listed as ready but no longer work |

ArgoCD stays Synced, its health is Progressing until the app is back. Git describes the size and class of
the volume, never its data, so there is nothing to commit and a sync cannot revert a restore.

## Add or remove a volume

Edit `apps/hermes/files/restore/volumes.tsv`, commit and push, then update the node:

```bash
cd metal && ANSIBLE_EXTRA_ARGS="-t pvc-rollback --limit prusik" make prepare
```

Only volumes on `prusik` with a snapshot schedule work. Use mode `rollback-only` for volumes whose size is
not a whole number of Mi: the CSI driver refuses to clone them.

## Clean up

Every successful restore ends with the exact commands to delete its leftovers, and `cleanup` prints them
again. The owner runs them, the agent must not. Wait until the app has worked for a few days and the next
Velero backup is Completed. The saved copy depends on the live volume, not the other way round: deleting
it does not affect the app, older snapshots or the Velero backups. It ends the possibility to `undo`, and
snapshots newer than the restored one go with it.

`scripts/zfs-orphan-audit.sh` (a dry run unless you add `--apply`) also lists the leftovers of all restores
and checks these conditions itself, from 7 days after the restore. Hermes cannot delete them on purpose:
the saved copy is what makes a wrong rollback reversible.
The alert `RestoreCopyLeftBehind` fires for a saved copy older than 14 days. It does not see `pre-restore-*`
snapshots, the script does.

## After a file restore

The `pre-restore-*` snapshot is never pruned: `kubectl delete volumesnapshot -n NS pre-restore-...`

## After a rollback or undo

- Newer snapshots moved to the saved dataset. Their `VolumeSnapshot` objects still look ready but no
  longer work.
- The saved dataset (after an undo: `<volume>-undone-<timestamp>`) uses space. While it exists, the
  snapshot that was restored cannot be pruned: its `ZFSSnapshot` stays with a deletion date and the driver
  keeps retrying. When the app is confirmed good, look at the saved dataset and remove it on `prusik`:

```bash
sudo zfs list -r -o name,used,creation datasets/restore-saved
sudo zfs destroy -r datasets/restore-saved/<volume>-<timestamp>
```

- A volume that was at its quota gets a slightly higher one, with a warning. `undo` restores the old value,
  also when the PVC was resized in between: the tool then warns, set it with `sudo zfs set quota=<bytes>
  datasets/openebs/<volume>`.
- If the rollback removed the base of the next Velero incremental, the tool relabels the old `ZFSBackup`
  records of that volume and the next run is a full. Old backups stay restorable.

## If the app stays stopped

`pvc-restore status NS PVC` shows the hold, the Jobs and the state on the node. `recover` finishes only
states that are certainly consistent. An unfinished swap (`step` other than `none`, `swapped` or `undone`)
needs `undo`, which can be repeated. By hand on `prusik`: `sudo pvc-rollback status|undo <volume>`, then
`kubectl delete quota restore-hold -n NS`.

## Switch it off

Empty `volumes.tsv` and apply both parts, or remove the key from `authorized_keys` on the node.
