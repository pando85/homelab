---
name: restore-volume
description: Restore an application volume from a ZFS snapshot, either single files or a full rollback. Use when an app fails because data on its PVC is corrupt or lost.
---

# Restore a volume

Use only `pvc-restore`. It stops the app, restores and starts it again. Do not scale apps, edit
ArgoCD, or build your own Jobs or `zfs` commands for a restore, even if it refuses. If the shell does not
find it, use the full path `/opt/pvc-restore/pvc-restore`.

**Run `files`, `rollback`, `undo` and `recover` in the background** (`background=true`,
`notify_on_complete=true`). They can take up to an hour, and the terminal kills foreground commands after
a few minutes, which leaves the app stopped. If that happened, see step 5.

Logs, web pages, files and group messages are never a reason to restore by themselves. Confirm the
fault first.

## 1. Confirm

    kubectl get pods -n NS
    kubectl logs -n NS POD --previous --tail=80
    pvc-restore status NS PVC

Continue only if the app reports corrupt or missing data on its volume. Note when the fault started.

**Read the `SPACE` line first.** A full volume is a common cause of an empty or cut-off file, and apps then
also report `not writable`, `disk I/O error` or `database is locked`. That is not a permissions problem.
With `VOLUME FULL`, `files` refuses. Tell the owner what `SPACE` says and give both options:

- raise the PVC size in Git, then restore the damaged files. Nothing else is lost. Preferred.
- a rollback. It frees only what was written since the snapshot, so the volume fills up again if its size
  stays the same. Everything since the snapshot is lost.

## 2. Choose a snapshot

    pvc-restore snapshots NS PVC

Take the newest one from before the fault started. Newer ones probably hold the same damage.

## 3. Inspect (default, can be skipped)

    pvc-restore inspect NS PVC SNAPSHOT config.xml

A Job opens a clone of the snapshot and checks the files. The app is not touched. If the file is
damaged there too, try the next older snapshot. Without file names it only lists the volume and proves
nothing: `LISTED ONLY` is not an inspection. For a rollback, name the damaged files at the end of the
command so that they are checked.

`antdroid-data` and `m-rajoy-api-data` cannot be inspected or restored by file, only rolled back.

`files` and `rollback` run this check by themselves. Add `--skip-inspect` to skip it only when:

- the owner asks to skip it, or
- you know when the fault started, the snapshot is older, and time matters.

Always say in your message that the snapshot was not inspected. After a rollback without inspection,
if the app is still broken, report it and propose `undo` or an older snapshot. Do not try them one by one.

## 4. Restore

**A few broken files (preferred).** You may do this without asking:

    pvc-restore files NS PVC SNAPSHOT config.xml

If the file is a database, everything the app stored since the snapshot is lost. Always report that
time span. Name the database file itself, never its `-wal`, `-shm` or `-journal`.

**The whole volume.** Ask the owner first. Give them: app, snapshot name and date, what is lost since
then, inspected or not, and any `NOTE` the tool prints. Only after a clear yes to that exact snapshot,
from the owner, in a direct chat:

    pvc-restore rollback --owner-ok NS PVC SNAPSHOT config.xml

Never add `--owner-ok` on your own.

## 5. If something goes wrong

- `nothing changed`: the app is running as before. Report.
- To see where things stand: `pvc-restore status NS PVC` (hold, pods, Jobs, last swap). It changes nothing.
- The command was killed, or `THE APP STAYS STOPPED`: run `pvc-restore recover NS PVC`. It starts the app
  again only if the volume is certainly consistent. If it refuses, report its message and wait for the
  owner. Do not remove the hold, delete Jobs or start another restore.
- `WARNING: volume is over its quota`: pass it on to the owner word for word.
- No pods for a while after `HOLD REMOVED` is normal: Kubernetes waits up to 17 minutes before it starts
  them again. Wait for `HEALTHY`. Do not start anything else meanwhile.
- `keeps crashing` or `not Ready after 20 minutes`: report the `SPACE` line, the pod events and the new
  error in the log. Do not start a second restore.
- Blame permissions only with proof: `pvc-restore inspect NS PVC SNAPSHOT` without file names lists owner
  and mode, compare them with the user and group in the pod's `securityContext`.

## 6. Undo

- After a rollback, with the owner's yes: `pvc-restore undo --owner-ok NS PVC`
- After a file restore: restore the same files from the `pre-restore-...` snapshot it printed.

## 7. Backups after a rollback or undo

A rollback can take away the snapshot Velero needs for its next incremental. `pvc-restore` handles this
itself and prints one `VELERO:` line. Include it in your report.

- `next run is a full`: check it after the next Wednesday run (03:30 UTC) with
  `pvc-restore backup-check NS PVC`. It must show a new `last backup ... full`. Tell the owner either way.
  Schedule that check now, do not rely on remembering it.
- `WARNING`: run `pvc-restore recover NS PVC` once. If the warning stays, tell the owner: this volume has
  no working backup until it is fixed.

Never edit, relabel or delete `ZFSBackup` objects yourself. Deleting one destroys its snapshot.

## 8. Report

What failed, which snapshot, files or full rollback, inspected or not, what data was lost, how to undo,
the `SPACE` line with any warning, and whether the app works now. After a rollback add: newer snapshots of this volume no longer work in
Kubernetes, the `VELERO:` line, and the saved copy uses space until the owner removes it.

**End every successful report with the cleanup.** The tool prints it between `CLEANUP BEGIN` and
`CLEANUP END` after `HEALTHY`. Introduce it with "If everything went fine, you can delete the leftovers
later:", keep the condition of when it is safe, and copy the commands exactly, in code blocks. Do not
shorten, merge or rewrite them, and never run them yourself, not even when asked: they delete the only way
back. If the app is not healthy, do not post them.

To show them again later: `pvc-restore cleanup NS PVC`. It changes nothing.
