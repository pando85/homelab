# Velero Backup Integrity Checks

Two read-only CronJobs in namespace `velero` verify the ZFS backups. They exist because Velero
reports `Completed` for backups that cannot be restored: a truncated stream
([`velero-truncated-zfs-backups.md`](velero-truncated-zfs-backups.md)), or an increment whose full
expired.

| CronJob | When (UTC) | What |
|---|---|---|
| `velero-backup-check-records` | daily 10:00 | Every labelled volume is in the latest run, every record is final, every file of every chain exists and is not empty, no full or increment expires while newer backups need it, a due full really happened |
| `velero-backup-check-contents` | Wed 12:00 | Every link of every current chain starts where the previous one ends (header and end record), and one full `zstream dump` of each stream made since the last good check |

Code: `platform/velero/files/backup-check/`, settings: `backupCheck` in `platform/velero/values.yaml`.

**What a green check does not prove:** that the application data was good when it was backed up, that a
complete restore works, or anything about volumes without the `backup/retain` label. Those volumes
are listed in the log of the daily check (`no Velero backup at all`).

## Start Condition

The clock only decides when a check starts looking. It reads nothing before all of this holds:

- No backup is in a non-final phase. Unknown phases count as not finished.
- The latest scheduled run of each schedule exists and has a completion time. One-off backups of a
  single namespace do not count as that run, but they have to be finished too.
- Every `ZFSBackup` of that run is final (`Done`, `Failed` or `Invalid`).

It polls every minute until 20:00 UTC (up to 10 hours for records, 8 for contents), then fails. If a backup starts during the check, the check
starts over. A run that ended `PartiallyFailed` or `Failed` is a failed check, not a skipped one.

## Alerts

| Alert | Meaning |
|---|---|
| `KubeJobFailed` with `job_name` `velero-backup-check-*` | A check found a problem or could not finish. Generic rule for all namespaces, there is no second alert for it |
| `VeleroBackupCheckStale` | No success in 36 hours (records) or 7.5 days (contents) and no failed Job explains it: it hangs, did not start or is suspended |
| `VeleroBackupCheckMissing` | A CronJob is gone |
| `VeleroNoSuccessfulBackup` | A schedule has no `Completed` backup in 8 days |

A failed Job is kept until the next run had its turn, so the alert can last a few hours longer than
the problem.

## How to Diagnose

```bash
kubectl --context=grigri -n velero get jobs | grep backup-check
kubectl --context=grigri -n velero logs job/<job-name> | grep -E 'PROBLEM|waiting|FAILED'
```

If the pod is gone, use Loki: `{namespace="velero", pod=~"velero-backup-check-.*"} |= "PROBLEM"`.

| Message | What to do |
|---|---|
| `FULL … expires … but N newer backups need it` | Before that date, extend `status.expiration` of **every** backup in the chain, or get a new full. Expiry deletes the files in the bucket (Velero removes all of `backups/<name>/`), and the offsite copy follows on its next sync |
| `a new full was due but … is an increment` | The plugin counts `ZFSBackup` records and makes a full when the count is a multiple of 12. Records that disappeared shifted it. The old full must outlive the next one |
| `chain is broken`, `does not continue …` | Nothing after that point can be restored. Force a new full: [step (e)](velero-truncated-zfs-backups.md#recovery-procedure) |
| `checksum mismatch`, `truncated`, `file missing`, `file too small` | That backup and all later increments of its chain cannot be restored. Check the offsite copy before its next sync, then force a new full |
| `not in the latest run` | The volume is labelled but was not backed up: check the Velero log of that run |
| `record … is Failed` / `Init` | [`velero-backup-failures.md`](velero-backup-failures.md) |
| `backups not finished after …` | A backup hangs: [`velero-zfs-stream-pipeline-deadlock.md`](velero-zfs-stream-pipeline-deadlock.md) |
| `HTTP 403`, `request failed` | The check could not read the bucket or the API, the backups are not verified |

Never delete `Done` `ZFSBackup` records to clear a finding: that destroys the ZFS snapshots and shifts
the next full.

## Test Changes

```bash
python3 -m unittest discover -s platform/velero/tests/backup-check   # needs zstream (zfsutils)
docker run --rm -v "$PWD/platform/velero:/v:ro" --entrypoint promtool prom/prometheus \
  test rules /v/tests/rules/rules-test.yaml
```

`zstream dump` exits 0 on checksum errors and on truncated streams, so the check reads its output.
Do not replace that with a test of the exit code.
