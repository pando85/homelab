"""Read-only integrity checks for the Velero ZFS backups.

  records   chain of every volume: records final, files present and not empty, nothing expiring
            while newer backups still need it
  contents  links of every current chain, plus one full read of each new stream (zstream dump)

Both start only once every backup is 100% finished, and start over if a backup begins meanwhile.
Exit code 0 = everything checked and good, anything else = look at the log.
Runbook: docs/troubleshooting/velero-backup-integrity-check.md
"""
import datetime as dt
import hashlib
import hmac
import http.client
import json
import os
import re
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

UTC = dt.timezone.utc
SCHEDULE_LABEL = "velero.io/schedule-name"
VOLUME_LABEL = "velero.io/volname"
RETAIN_LABEL = "backup/retain"
# Anything not listed here (including phases added by a future Velero) counts as "not finished".
# Deleting is only reachable once a backup has finished.
FINAL_PHASES = {"Completed", "PartiallyFailed", "Failed", "FailedValidation", "Deleting"}
FINAL_RECORDS = {"Done", "Failed", "Invalid"}
RECORD_SIZE = 312  # sizeof(dmu_replay_record_t)
BEGIN_MAGIC = 0x2F5BACBAC
DRR_BEGIN, DRR_END = 0, 5
MAX_ATTEMPTS = 5


def log(message):
    print(f"{dt.datetime.now(UTC):%H:%M:%S} {message}", flush=True)


def parse_time(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


class Problems(list):
    def add(self, message):
        if message not in self:
            self.append(message)
            log(f"PROBLEM {message}")


class CheckError(Exception):
    """The check itself could not be done."""


# --- schedules -----------------------------------------------------------------------------------


def fire_times(cron, now):
    """(last, next) run of a `M H * * D` schedule. Velero runs in UTC."""
    match = re.fullmatch(r"(\d+) (\d+) \* \* ([0-6])", cron.strip())
    if not match:
        raise CheckError(f"unsupported schedule {cron!r}: only weekly 'M H * * D' is understood")
    minute, hour, weekday = map(int, match.groups())
    last = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    last -= dt.timedelta(days=(last.isoweekday() % 7 - weekday) % 7)
    if last > now:
        last -= dt.timedelta(days=7)
    return last, last + dt.timedelta(days=7)


# --- model ---------------------------------------------------------------------------------------


def name(obj):
    return obj["metadata"]["name"]


def labels(obj):
    return obj["metadata"].get("labels") or {}


def created(obj):
    return parse_time(obj["metadata"]["creationTimestamp"])


def phase(backup):
    return (backup.get("status") or {}).get("phase") or "New"


def backups_of(schedule, backups):
    found = [b for b in backups if labels(b).get(SCHEDULE_LABEL) == schedule]
    return sorted(found, key=lambda b: (created(b), name(b)))


def full_runs(schedule, backups):
    """Backups with the scope of the schedule. One-off backups may carry its label for one namespace."""
    def scope(spec):
        return sorted((spec or {}).get("includedNamespaces") or ["*"])

    wanted = scope(schedule["spec"].get("template"))
    return [b for b in backups_of(name(schedule), backups) if scope(b.get("spec")) == wanted]


class Record:
    """One ZFSBackup: one volume in one backup run."""

    def __init__(self, obj):
        spec = obj["spec"]
        self.schedule = labels(obj).get(SCHEDULE_LABEL, "")
        self.volume = labels(obj).get(VOLUME_LABEL) or spec["volumeName"]
        self.backup = spec["snapName"]
        self.previous = spec.get("prevSnapName") or ""
        self.state = obj.get("status") or "Init"

    def key(self, prefix):
        return f"backups/{self.backup}/{prefix}-{self.schedule}-{self.volume}-{self.backup}"

    def __str__(self):
        return f"{self.volume} in {self.backup}"


def current_chain(records):
    """Newest record back to its full, oldest first. Second value: name of a missing link."""
    by_backup = {r.backup: r for r in records}
    link = max(records, key=lambda r: r.backup)
    chain = [link]
    while link.previous:
        if link.previous not in by_backup or len(chain) > len(records):
            return chain[::-1], link.previous
        link = by_backup[link.previous]
        chain.append(link)
    return chain[::-1], None


# --- gate ----------------------------------------------------------------------------------------


def gate(state, now):
    """Is every backup 100% done? Returns (reasons to wait, problems, latest run per schedule)."""
    waiting, problems, runs = [], [], {}
    for backup in state["backups"]:
        if phase(backup) not in FINAL_PHASES:
            waiting.append(f"backup {name(backup)} is {phase(backup)}")
    if not state["schedules"]:
        problems.append("no Velero schedule found")
    for schedule in state["schedules"]:
        title = name(schedule)
        if schedule["spec"].get("paused"):
            problems.append(f"schedule {title} is paused")
        expected, _ = fire_times(schedule["spec"]["schedule"], now)
        candidates = full_runs(schedule, state["backups"])
        run = candidates[-1] if candidates else None
        if created(schedule) <= expected and (run is None or created(run) < expected):
            waiting.append(f"schedule {title}: the run of {expected:%Y-%m-%d %H:%M} UTC does not exist")
            continue
        if run is None or phase(run) not in FINAL_PHASES:
            continue
        status = run.get("status") or {}
        if phase(run) == "Completed" and not status.get("completionTimestamp"):
            waiting.append(f"backup {name(run)} has no completion time")
            continue
        runs[title] = run
        if phase(run) != "Completed":
            problems.append(f"backup {name(run)} ended {phase(run)}")
        attempted = status.get("volumeSnapshotsAttempted", 0)
        completed = status.get("volumeSnapshotsCompleted", 0)
        if attempted != completed:
            problems.append(f"backup {name(run)}: {completed} of {attempted} volume snapshots completed")
        records = [r for r in state["records"] if r.backup == name(run)]
        if not records:
            problems.append(f"backup {name(run)} has no volume records")
        for record in records:
            if record.state not in FINAL_RECORDS:
                waiting.append(f"record {record} is {record.state}")
    return waiting, problems, runs


def wait_for_backups(read_state, timeout, poll, clock=time.monotonic, sleep=time.sleep):
    """Poll until gate() has nothing to wait for. Bounded: raises when the time is up."""
    deadline = clock() + timeout
    shown = None
    while True:
        state = read_state()
        waiting, problems, runs = gate(state, dt.datetime.now(UTC))
        if not waiting:
            return state, problems, runs
        if waiting != shown:
            for reason in waiting[:10]:
                log(f"waiting: {reason}")
            shown = waiting
        if clock() >= deadline:
            raise CheckError(f"backups not finished after {timeout}s: " + "; ".join(waiting[:10]))
        sleep(poll)


def disturbed(before, after):
    """Names of backups that began, or are running again, since the gate opened."""
    known = {name(b) for b in before["backups"]}
    return sorted(
        name(b) for b in after["backups"] if name(b) not in known or phase(b) not in FINAL_PHASES
    )


# --- records check -------------------------------------------------------------------------------


def chain_loss(chain, records, expirations, incrementals, next_run, horizon):
    """First link lost before the volume gets a new full: (link, when, date of the new full).

    The plugin takes a full when the number of records is a multiple of incrementals + 1, and
    expiry removes records, so an expiry also moves the next full. Expiry deletes the stream file.
    """
    alive = [expirations.get(r.backup) for r in records]
    run, future = next_run, 0
    while run <= horizon:
        count = sum(1 for e in alive if e is None or e > run) + future
        if count % (incrementals + 1) == 0:
            break
        future += 1
        run += dt.timedelta(days=7)
    lost = [(expirations[r.backup], r) for r in chain if expirations.get(r.backup)]
    lost = [(when, r) for when, r in lost if when <= min(run, horizon)]
    if not lost:
        return None
    when, link = min(lost, key=lambda item: item[0])
    return link, when, run if run <= horizon else None


def check_records(state, runs, objects, config, now, problems):
    prefix, incrementals = config["prefix"], config["incrementals"]
    phases = {name(b): phase(b) for b in state["backups"]}
    expirations = {
        name(b): parse_time((b.get("status") or {}).get("expiration")) for b in state["backups"]
    }
    schedules = {name(s): s for s in state["schedules"]}
    regular = {name(b) for s in state["schedules"] for b in full_runs(s, state["backups"])}
    volumes, retired = {}, {}
    for record in state["records"]:
        target = volumes if record.schedule in schedules else retired
        target.setdefault((record.schedule, record.volume), []).append(record)
    for (schedule, volume), records in sorted(retired.items()):
        log(f"info: {volume}: {len(records)} records under {schedule or 'no schedule'!r}, not in a live chain")

    expected, unprotected = {}, []
    for claim in state["claims"]:
        title = f"{claim['metadata']['namespace']}/{name(claim)}"
        retain = labels(claim).get(RETAIN_LABEL)
        if not retain:
            unprotected.append(title)
        elif f"retain-{retain}" not in schedules:
            problems.add(f"{title}: label {RETAIN_LABEL}={retain} matches no schedule")
        else:
            expected[f"retain-{retain}", claim["spec"].get("volumeName")] = (title, claim)

    for (schedule, volume), (title, claim) in sorted(expected.items(), key=lambda i: i[1][0]):
        run = runs.get(schedule)
        records = volumes.get((schedule, volume), [])
        if run is None or any(r.backup == name(run) for r in records):
            continue
        fields = claim["metadata"].get("managedFields") or []
        changed = max([created(claim)] + [parse_time(f["time"]) for f in fields if f.get("time")])
        rolled_back = any(s.startswith(schedule + ".") and v == volume for s, v in retired)
        if created(claim) > created(run) or not records and (changed > created(run) or rolled_back):
            log(f"info: {title}: not in {name(run)} yet, due in the next run")
        else:
            problems.add(f"{title} ({volume}): not in the latest run {name(run)}")

    checked = 0
    for (schedule, volume), records in sorted(volumes.items()):
        title = expected.get((schedule, volume), (volume,))[0]
        chain, missing = current_chain(records)
        for record in records:
            in_chain = record in chain
            if record.state != "Done":
                problems.add(f"{title}: record {record} is {record.state}")
            if not in_chain and phases.get(record.backup) in (None, "Deleting"):
                log(f"info: {title}: {record.backup} is gone, no current backup needs it")
                continue
            checked += 1
            for key, minimum in ((record.key(prefix), 2 * RECORD_SIZE), (record.key(prefix) + ".zfsvol", 1)):
                if key not in objects:
                    problems.add(f"{title}: file missing: {key}")
                elif objects[key] < minimum:
                    problems.add(f"{title}: file too small ({objects[key]} bytes): {key}")
        if missing:
            problems.add(f"{title}: chain is broken, {missing} is missing: newer backups cannot be restored")
        if (schedule, volume) not in expected:
            log(f"info: {volume}: {len(records)} backups of a volume that is no longer labelled")
            continue
        if schedule not in incrementals:
            raise CheckError(f"no incremental count configured for schedule {schedule}")
        newest = chain[-1].backup
        if newest in phases and newest not in regular:
            log(f"info: {title}: newest backup {newest} is a one-off, expiry not checked")
            continue
        limit = incrementals[schedule] + 1
        if len(chain) > limit:
            problems.add(
                f"{title}: a new full was due but {chain[limit].backup} is an increment: the chain has "
                f"{len(chain)} links instead of at most {limit} and its full {chain[0].backup} must not expire"
            )
        _, next_run = fire_times(schedules[schedule]["spec"]["schedule"], now)
        horizon = now + dt.timedelta(days=config["expiry_days"])
        loss = chain_loss(chain, records, expirations, incrementals[schedule], next_run, horizon)
        if loss:
            link, when, full = loss
            kind = "increment" if link.previous else "FULL"
            until = f"the next full is {full:%Y-%m-%d}" if full else "no new full before that"
            problems.add(
                f"{title}: {kind} {link.backup} expires {when:%Y-%m-%d %H:%M} UTC but "
                f"{len(chain) - 1 - chain.index(link)} newer backups need it ({until})"
            )
    for run in runs.values():
        kinds = [bool(r.previous) for r in state["records"] if r.backup == name(run)]
        log(f"info: {name(run)}: {kinds.count(False)} fulls, {kinds.count(True)} increments")
    log(f"info: {len(unprotected)} volumes have no Velero backup at all: {', '.join(sorted(unprotected))}")
    log(f"{len(volumes)} volumes, {checked} backups checked against {len(objects)} files")


# --- contents check ------------------------------------------------------------------------------


def parse_begin(data):
    kind, _, magic = struct.unpack_from("<IIQ", data)
    if len(data) < RECORD_SIZE or kind != DRR_BEGIN or magic != BEGIN_MAGIC:
        raise ValueError("does not start with a ZFS stream header")
    toguid, fromguid = struct.unpack_from("<QQ", data, 40)
    return toguid, fromguid, data[56:312].split(b"\0")[0].decode(errors="replace")


def parse_end(data):
    if len(data) != RECORD_SIZE or struct.unpack_from("<I", data)[0] != DRR_END:
        raise ValueError("no end record, the stream is truncated")
    return struct.unpack_from("<Q", data, 40)[0]


def check_links(chain, store, prefix, problems):
    """Every link starts where the previous one ends. Reads only the first and last 312 bytes."""
    previous = None
    for record in chain:
        key = record.key(prefix)
        try:
            toguid, fromguid, snapshot = parse_begin(store.read(key, f"bytes=0-{RECORD_SIZE - 1}"))
            if parse_end(store.read(key, f"bytes=-{RECORD_SIZE}")) != toguid:
                raise ValueError("start and end belong to different snapshots")
            if not snapshot.endswith(f"/{record.volume}@{record.backup}"):
                raise ValueError(f"contains another snapshot: {snapshot}")
            if not record.previous and fromguid:
                raise ValueError("recorded as a full but it is an increment")
            if record.previous and not fromguid:
                raise ValueError("recorded as an increment but it is a full")
            if previous is not None and fromguid != previous:
                raise ValueError(f"does not continue {record.previous}, the chain is broken here")
            previous = toguid
        except (ValueError, struct.error, FileNotFoundError) as error:
            problems.add(f"{key}: {error}")
            previous = None


def verify_dump(output, code, size):
    """zstream exits 0 on bad checksums and on truncated input, so read what it says."""
    text = output.lower()
    if "incorrect checksum" in text or "checksum differs" in text or "invalid checksum" in text:
        return "checksum mismatch, the data is damaged"

    def total(pattern):
        found = re.search(pattern, output)
        return int(found.group(1)) if found else None

    if total(r"Total DRR_BEGIN records = (\d+)") != 1:
        return "expected exactly one start record"
    if total(r"Total DRR_END records = (\d+)") != 1:
        return "no end record, the stream is truncated"
    if code != 0:
        return f"zstream failed with exit code {code}: {output.strip()[-200:]}"
    if total(r"Total stream length = (\d+)") != size:
        return "stream length and file size differ"
    return None


def close(pipe):
    try:
        pipe.close()
    except BrokenPipeError:
        pass


def read_stream(store, key, size, zstream):
    """Feed one file to zstream dump. Returns a problem or None. Never touches the disk."""
    process = subprocess.Popen(
        [zstream, "dump"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    output = [b""]

    def keep_tail():  # damaged input can make zstream print without end, the totals come last
        while data := process.stdout.read(1 << 16):
            output[0] = (output[0] + data)[-(1 << 16):]

    reader = threading.Thread(target=keep_tail)
    reader.start()
    sent = 0
    try:
        with store.open(key) as response:
            while chunk := response.read(1 << 20):
                sent += len(chunk)
                try:
                    process.stdin.write(chunk)
                except BrokenPipeError:  # zstream stops at the first bad record
                    break
            else:
                if sent != size:
                    raise ConnectionError(f"got {sent} of {size} bytes")
        close(process.stdin)
        code = process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        close(process.stdin)
        reader.join()
        process.stdout.close()
    return verify_dump(output[0].decode(errors="replace"), code, size)


def new_runs(state, runs, last_success, now, lookback_days):
    """Runs finished since the last good check (bounded), and always the latest one."""
    since = now - dt.timedelta(days=lookback_days)
    since = max(since, last_success) if last_success else None
    names = {name(run) for run in runs.values()}
    if since:
        for schedule in state["schedules"]:
            for backup in backups_of(name(schedule), state["backups"]):
                done = parse_time((backup.get("status") or {}).get("completionTimestamp"))
                if done and done > since and phase(backup) != "Deleting":
                    names.add(name(backup))
    return names


def check_contents(state, runs, objects, store, config, now, problems, done):
    prefix = config["prefix"]
    schedules = {name(s) for s in state["schedules"]}
    volumes = {}
    for record in state["records"]:
        if record.schedule in schedules:
            volumes.setdefault((record.schedule, record.volume), []).append(record)
    links = 0
    for _, records in sorted(volumes.items()):
        chain, missing = current_chain(records)
        if missing:
            problems.add(f"{chain[-1].volume}: chain is broken, {missing} is missing")
        check_links(chain, store, prefix, problems)
        links += len(chain)
    log(f"start and end of {links} files in {len(volumes)} chains checked")

    wanted = new_runs(state, runs, state["last_success"], now, config["lookback_days"])
    todo = [r for rs in volumes.values() for r in rs if r.backup in wanted and r.key(prefix) not in done]
    if not todo and not done:
        problems.add("no new stream to read")
    total = sum(objects.get(r.key(prefix), 0) for r in todo)
    log(f"reading {len(todo)} streams, {total / 1e9:.1f} GB, from {', '.join(sorted(wanted))}")
    for record in sorted(todo, key=lambda r: (r.backup, r.volume)):
        key = record.key(prefix)
        if key not in objects:
            problems.add(f"file missing: {key}")
            continue
        started = time.monotonic()
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                problem = read_stream(store, key, objects[key], config["zstream"])
                break
            except (OSError, http.client.HTTPException) as error:
                if attempt == MAX_ATTEMPTS:
                    raise CheckError(f"cannot read {key}: {error}") from error
                log(f"retrying {key}: {error}")
                time.sleep(5 * attempt)
        if problem:
            problems.add(f"{key}: {problem}")
        else:
            seconds = time.monotonic() - started
            log(f"ok {key} {objects[key] / 1e6:.1f} MB in {seconds:.0f}s")
        done.add(key)


# --- clients -------------------------------------------------------------------------------------


def request(build, context=None):
    """GET with retries. 4xx is final."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return urllib.request.urlopen(build(), timeout=120, context=context)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                raise FileNotFoundError("file missing") from None
            if error.code < 500 and error.code != 429 or attempt == MAX_ATTEMPTS:
                raise CheckError(f"HTTP {error.code} for {urllib.parse.urlsplit(error.url).path}") from None
        except (OSError, http.client.HTTPException) as error:
            if attempt == MAX_ATTEMPTS:
                raise CheckError(f"request failed: {error}") from error
        time.sleep(2**attempt)


class Cluster:
    ACCOUNT = "/var/run/secrets/kubernetes.io/serviceaccount"

    def __init__(self, url, velero, zfs, cronjob):
        self.url, self.velero, self.zfs, self.cronjob = url, velero, zfs, cronjob
        ca = f"{self.ACCOUNT}/ca.crt"
        self.context = ssl.create_default_context(cafile=ca) if url.startswith("https") else None

    def get(self, path):
        def build():
            headers = {"Accept": "application/json"}
            if self.context:  # the token is rotated, read it every time
                with open(f"{self.ACCOUNT}/token", encoding="utf-8") as token:
                    headers["Authorization"] = f"Bearer {token.read().strip()}"
            return urllib.request.Request(self.url + path, headers=headers)

        with request(build, self.context) as response:
            return json.load(response)

    def state(self):
        velero = f"/apis/velero.io/v1/namespaces/{self.velero}"
        cronjob = self.get(f"/apis/batch/v1/namespaces/{self.velero}/cronjobs/{self.cronjob}")
        # Backups first: once a backup reads as finished, the records read after it are complete.
        # One that starts later is caught by the second look at the end of the check.
        backups = self.get(f"{velero}/backups")["items"]
        records = self.get(f"/apis/zfs.openebs.io/v1/namespaces/{self.zfs}/zfsbackups")["items"]
        return {
            "last_success": parse_time((cronjob.get("status") or {}).get("lastSuccessfulTime")),
            "claims": self.get("/api/v1/persistentvolumeclaims")["items"],
            "schedules": self.get(f"{velero}/schedules")["items"],
            "records": [Record(r) for r in records],
            "backups": backups,
        }


class Store:
    """Minimal read-only S3 client (path style, signature v4)."""

    def __init__(self, endpoint, region, bucket, access_key, secret_key):
        self.endpoint, self.region, self.bucket = endpoint.rstrip("/"), region, bucket
        self.access_key, self.secret_key = access_key, secret_key

    def build(self, key, query=None, byte_range=None):
        path = urllib.parse.quote(f"/{self.bucket}" + (f"/{key}" if key else ""), safe="/-_.~")
        pairs = sorted((query or {}).items())
        encoded = "&".join(f"{k}={urllib.parse.quote(v, safe='-_.~')}" for k, v in pairs)
        now = dt.datetime.now(UTC)
        stamp, day = f"{now:%Y%m%dT%H%M%SZ}", f"{now:%Y%m%d}"
        headers = {
            "host": urllib.parse.urlsplit(self.endpoint).netloc,
            "x-amz-content-sha256": hashlib.sha256(b"").hexdigest(),
            "x-amz-date": stamp,
        }
        signed = ";".join(headers)
        canonical = "\n".join(
            ["GET", path, encoded, *(f"{k}:{v}" for k, v in headers.items()), "", signed, headers["x-amz-content-sha256"]]
        )
        scope = f"{day}/{self.region}/s3/aws4_request"
        text = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()])
        secret = f"AWS4{self.secret_key}".encode()
        for part in (day, self.region, "s3", "aws4_request"):
            secret = hmac.new(secret, part.encode(), hashlib.sha256).digest()
        signature = hmac.new(secret, text.encode(), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"
        )
        if byte_range:
            headers["Range"] = byte_range
        return urllib.request.Request(self.endpoint + path + (f"?{encoded}" if encoded else ""), headers=headers)

    def open(self, key, byte_range=None):
        return request(lambda: self.build(key, byte_range=byte_range))

    def read(self, key, byte_range):
        with self.open(key, byte_range) as response:
            return response.read(RECORD_SIZE + 1)

    def list(self, prefix):
        objects, token = {}, None
        while True:
            query = {"list-type": "2", "prefix": prefix}
            if token:
                query["continuation-token"] = token
            with request(lambda: self.build("", query)) as response:
                root = ET.fromstring(response.read())
            for item in root.iterfind("{*}Contents"):
                objects[item.findtext("{*}Key")] = int(item.findtext("{*}Size"))
            token = root.findtext("{*}NextContinuationToken")
            if root.findtext("{*}IsTruncated") != "true":
                return objects


# --- main ----------------------------------------------------------------------------------------


def run(mode, cluster, store, config):
    problems, done = Problems(), set()
    for _ in range(config["max_restarts"] + 1):
        # Findings about the state are recomputed; damaged streams already read stay reported.
        problems[:] = [p for p in problems if any(p.startswith(key) for key in done)]
        state, found, runs = wait_for_backups(cluster.state, config["gate_timeout"], config["gate_poll"])
        now = dt.datetime.now(UTC)
        log("all backups are finished: " + ", ".join(sorted(name(r) for r in runs.values())))
        for problem in found:
            problems.add(problem)
        objects = store.list("backups/")
        if mode == "records":
            check_records(state, runs, objects, config, now, problems)
        else:
            check_contents(state, runs, objects, store, config, now, problems, done)
        started = disturbed(state, cluster.state())
        if not started:
            return problems
        log(f"backup {', '.join(started)} began during the check, starting over")
    raise CheckError("backups kept starting during the check")


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("records", "contents"):
        sys.exit("usage: backup_check.py records|contents")
    env = os.environ
    cluster = Cluster(
        env.get("KUBE_URL", "https://kubernetes.default.svc"), env["VELERO_NAMESPACE"], env["ZFS_NAMESPACE"], env["CRONJOB"]
    )
    store = Store(env["S3_ENDPOINT"], env["S3_REGION"], env["S3_BUCKET"], env["S3_ACCESS_KEY"], env["S3_SECRET_KEY"])
    config = {
        "prefix": env["S3_PREFIX"],
        "incrementals": json.loads(env["INCREMENTALS"]),
        "gate_timeout": int(env["GATE_TIMEOUT_SECONDS"]),
        "gate_poll": int(env.get("GATE_POLL_SECONDS", "60")),
        "expiry_days": int(env.get("EXPIRY_WARNING_DAYS", "14")),
        "lookback_days": int(env.get("LOOKBACK_DAYS", "15")),
        "max_restarts": 2,
        "zstream": env.get("ZSTREAM", "zstream"),
    }
    try:
        problems = run(sys.argv[1], cluster, store, config)
    except CheckError as error:
        log(f"PROBLEM the check could not be completed: {error}")
        problems = [str(error)]
    if problems:
        log(f"FAILED with {len(problems)} problems, see docs/troubleshooting/velero-backup-integrity-check.md")
        sys.exit(1)
    log("OK")


if __name__ == "__main__":
    main()
