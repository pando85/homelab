"""Run with: python3 -m unittest discover -s platform/velero/tests/backup-check

Stream tests need `zstream` (zfsutils) in PATH and are skipped without it.
"""
import datetime as dt
import http.server
import importlib.util
import pathlib
import shutil
import struct
import sys
import threading
import unittest
import urllib.parse

sys.dont_write_bytecode = True
SCRIPT = pathlib.Path(__file__).parents[2] / "files/backup-check/backup_check.py"
spec = importlib.util.spec_from_file_location("backup_check", SCRIPT)
bc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bc)

ZSTREAM = shutil.which("zstream")
NOW = dt.datetime(2026, 12, 24, 10, 0, tzinfo=dt.timezone.utc)
FULLS = "retain-weekly"
INCR = "retain-quaterly"
CONFIG = {
    "prefix": "zfs", "incrementals": {INCR: 11, FULLS: 0}, "expiry_days": 14, "lookback_days": 15,
    "zstream": ZSTREAM, "gate_timeout": 0, "gate_poll": 0, "max_restarts": 2,
}
ALL_PHASES = [  # Backup CRD of Velero v1.18.2
    "New", "Queued", "ReadyToStart", "FailedValidation", "InProgress", "WaitingForPluginOperations",
    "WaitingForPluginOperationsPartiallyFailed", "Finalizing", "FinalizingPartiallyFailed",
    "Completed", "PartiallyFailed", "Failed", "Deleting",
]


def stamp(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def backup(schedule, when, phase="Completed", ttl=90, hours=4, **status):
    done = stamp(when + dt.timedelta(hours=hours)) if phase in bc.FINAL_PHASES else None
    return {
        "metadata": {"name": f"{schedule}-{when:%Y%m%d%H%M%S}", "creationTimestamp": stamp(when),
                     "labels": {bc.SCHEDULE_LABEL: schedule}},
        "status": {"phase": phase, "completionTimestamp": done,
                   "expiration": stamp(when + dt.timedelta(days=ttl)), **status},
    }


def record(volume, name, previous="", state="Done", schedule=INCR):
    return bc.Record({
        "metadata": {"labels": {bc.SCHEDULE_LABEL: schedule, bc.VOLUME_LABEL: volume}},
        "spec": {"volumeName": volume, "snapName": name, "prevSnapName": previous}, "status": state,
    })


def schedule(name, cron, when=dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc), **extra):
    return {"metadata": {"name": name, "creationTimestamp": stamp(when)}, "spec": {"schedule": cron, **extra}}


def claim(volume, retain, when=dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)):
    return {
        "metadata": {"name": f"pvc-{volume}", "namespace": "apps", "creationTimestamp": stamp(when),
                     "labels": {bc.RETAIN_LABEL: retain} if retain else {}},
        "spec": {"volumeName": volume},
    }


def one_off(when):
    return {**backup(INCR, when, ttl=1, hours=0), "spec": {"includedNamespaces": ["scratch"]}}


def world(weeks=4, now=NOW, **kwargs):
    """Healthy cluster: volume `a` with a full and increments, volume `w` with weekly fulls."""
    last, _ = bc.fire_times("30 3 * * 3", now)
    runs = [backup(INCR, last - dt.timedelta(days=7 * i), **kwargs) for i in reversed(range(weeks))]
    names = [bc.name(r) for r in runs]
    weekly = backup(FULLS, bc.fire_times("30 2 * * 2", now)[0], ttl=10, hours=1)
    state = {
        "schedules": [schedule(INCR, "30 3 * * 3"), schedule(FULLS, "30 2 * * 2")],
        "backups": [*runs, weekly],
        "records": [record("a", n, p) for n, p in zip(names, ["", *names])]
        + [record("w", bc.name(weekly), schedule=FULLS)],
        "claims": [claim("a", "quaterly"), claim("w", "weekly"), claim("n", None)],
        "last_success": None,
    }
    objects = {}
    for r in state["records"]:
        objects[r.key("zfs")] = 624
        objects[r.key("zfs") + ".zfsvol"] = 1700
    return state, objects


def check(state, objects, now=NOW):
    waiting, found, runs = bc.gate(state, now)
    assert not waiting, waiting
    problems = bc.Problems(found)
    bc.check_records(state, runs, objects, CONFIG, now, problems)
    return problems


class Quiet(unittest.TestCase):
    def setUp(self):
        self.lines = []
        bc.log, self.original = self.lines.append, bc.log

    def tearDown(self):
        bc.log = self.original

    def one(self, problems, text):
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(text, problems[0])


class Gate(Quiet):
    def test_every_phase(self):
        for phase in [*ALL_PHASES, "", "SomethingNew"]:
            with self.subTest(phase):
                state, _ = world()
                state["backups"][-2]["status"]["phase"] = phase
                waiting, problems, _ = bc.gate(state, NOW)
                self.assertEqual(bool(waiting), phase not in bc.FINAL_PHASES)
                if phase in ("PartiallyFailed", "Failed", "FailedValidation"):
                    self.one(problems, f"ended {phase}")
                if phase == "Completed":
                    self.assertEqual(problems, [])

    def test_any_running_backup_blocks_even_without_schedule(self):
        state, _ = world()
        manual = backup("x", NOW, phase="Queued")
        manual["metadata"]["labels"] = {}
        state["backups"].append(manual)
        self.one(bc.gate(state, NOW)[0], "is Queued")

    def test_no_status_yet(self):
        state, _ = world()
        del state["backups"][-1]["status"]
        self.one(bc.gate(state, NOW)[0], "is New")

    def test_completed_without_time(self):
        state, _ = world()
        state["backups"][-2]["status"]["completionTimestamp"] = None
        self.one(bc.gate(state, NOW)[0], "no completion time")

    def test_run_of_this_week_not_started(self):
        state, _ = world()
        self.assertEqual(bc.gate(state, NOW + dt.timedelta(days=4))[0], [])
        waiting = bc.gate(state, dt.datetime(2026, 12, 30, 3, 31, tzinfo=dt.timezone.utc))[0]
        self.assertEqual(len(waiting), 2, waiting)
        self.assertIn("the run of 2026-12-30 03:30 UTC does not exist", waiting[0])

    def test_new_schedule_is_not_expected_yet(self):
        state, _ = world()
        state["schedules"].append(schedule("retain-new", "0 5 * * 1", when=NOW))
        self.assertEqual(bc.gate(state, NOW)[:2], ([], []))

    def test_paused(self):
        state, _ = world()
        state["schedules"][0]["spec"]["paused"] = True
        self.one(bc.gate(state, NOW)[1], "paused")

    def test_records_must_be_final(self):
        for value, waits in (("Init", 1), ("Pending", 1), ("InProgress", 1), (None, 1), ("Done", 0), ("Failed", 0), ("Invalid", 0)):
            with self.subTest(value):
                state, _ = world()
                newest = bc.name(state["backups"][-2])
                state["records"][3] = record("a", newest, "x", state=value)
                self.assertEqual(len(bc.gate(state, NOW)[0]), waits)

    def test_run_without_records(self):
        state, _ = world()
        state["records"] = [r for r in state["records"] if r.schedule != FULLS]
        self.one(bc.gate(state, NOW)[1], "no volume records")

    def test_incomplete_snapshots(self):
        state, _ = world(volumeSnapshotsAttempted=5, volumeSnapshotsCompleted=4)
        self.one(bc.gate(state, NOW)[1], "4 of 5")

    def test_waits_until_done(self):
        busy, _ = world(now=dt.datetime.now(dt.timezone.utc))
        done, _ = world(now=dt.datetime.now(dt.timezone.utc))
        busy["backups"][-1]["status"]["phase"] = "Finalizing"
        answers, slept = [busy, busy, done], []
        state, _, runs = bc.wait_for_backups(lambda: answers.pop(0), 600, 60, clock=lambda: 0, sleep=slept.append)
        self.assertIs(state, done)
        self.assertEqual((slept, len(runs)), ([60, 60], 2))

    def test_gives_up(self):
        busy, _ = world(now=dt.datetime.now(dt.timezone.utc))
        busy["backups"][-1]["status"]["phase"] = "InProgress"
        clock = iter(range(0, 10000, 60))
        with self.assertRaisesRegex(bc.CheckError, "not finished after 300s.*InProgress"):
            bc.wait_for_backups(lambda: busy, 300, 60, clock=lambda: next(clock), sleep=lambda _: None)

    def test_disturbed(self):
        state, _ = world()
        self.assertEqual(bc.disturbed(state, state), [])
        after = {"backups": [*state["backups"], backup(INCR, NOW, phase="Completed")]}
        self.assertEqual(bc.disturbed(state, after), [f"{INCR}-20261224100000"])
        self.assertEqual(bc.disturbed(state, {"backups": state["backups"][:-1]}), [])  # expired

    def test_one_off_backup_is_not_the_run(self):
        state, _ = world()
        expected = bc.gate(state, NOW)[2]
        state["backups"].append(one_off(NOW))
        self.assertEqual(bc.gate(state, NOW), ([], [], expected))
        state["backups"][-1]["status"]["phase"] = "InProgress"  # but it still has to finish
        self.one(bc.gate(state, NOW)[0], "is InProgress")

    def test_unsupported_cron(self):
        with self.assertRaises(bc.CheckError):
            bc.fire_times("*/5 * * * *", NOW)


class Records(Quiet):
    def test_healthy(self):
        self.assertEqual(check(*world()), [])
        self.assertTrue(any("1 volumes have no Velero backup at all: apps/pvc-n" in line for line in self.lines))

    def test_missing_and_empty_files(self):
        for suffix in ("", ".zfsvol"):
            state, objects = world()
            key = state["records"][1].key("zfs") + suffix
            size = objects.pop(key)
            self.one(check(state, objects), f"file missing: {key}")
            objects[key] = 0
            self.one(check(state, objects), "file too small (0 bytes)")
            objects[key] = size
            self.assertEqual(check(state, objects), [])

    def test_failed_and_stuck_records(self):
        for value in ("Failed", "Invalid", "Init"):
            state, objects = world()
            state["records"][1].state = value
            self.one(check(state, objects), f"is {value}")

    def test_missing_link(self):
        state, objects = world()
        gone = state["records"].pop(1)
        self.one(check(state, objects), f"chain is broken, {gone.backup} is missing")

    def test_volume_left_out_of_latest_run(self):
        state, objects = world()
        state["records"].pop(3)
        state["records"].append(record("b", bc.name(state["backups"][-2])))
        objects[state["records"][-1].key("zfs")] = objects[state["records"][-1].key("zfs") + ".zfsvol"] = 700
        self.one(check(state, objects), "apps/pvc-a (a): not in the latest run")

    def test_labelled_but_never_backed_up(self):
        state, objects = world()
        state["claims"].append(claim("x", "quaterly"))
        self.one(check(state, objects), "not in the latest run")
        state["claims"][-1] = claim("x", "quaterly", when=NOW)
        self.assertEqual(check(state, objects), [])
        state["claims"][-1] = claim("x", "quaterly")
        state["claims"][-1]["metadata"]["managedFields"] = [{"time": stamp(NOW)}]
        self.assertEqual(check(state, objects), [])

    def test_unknown_label(self):
        state, objects = world()
        state["claims"].append(claim("x", "daily"))
        self.one(check(state, objects), "matches no schedule")

    def test_rolled_back_records_are_ignored(self):
        state, objects = world()
        for r in state["records"][:4]:
            r.schedule += ".rolled-back"
        state["records"][0].state = "Failed"
        state["records"].append(record("b", bc.name(state["backups"][-2])))
        objects[state["records"][-1].key("zfs")] = objects[state["records"][-1].key("zfs") + ".zfsvol"] = 700
        self.assertEqual(check(state, objects), [])

    def test_old_chain_may_go_away(self):
        """A full that expired after a newer full exists is normal."""
        state, objects = world()
        state["records"][2].previous = ""
        state["backups"].pop(0)
        for suffix in ("", ".zfsvol"):
            del objects[state["records"][0].key("zfs") + suffix]
        self.assertEqual(check(state, objects), [])

    def test_steady_state_never_warns(self):
        """90 days retention, a run every 7 days: the next full always arrives in time."""
        runs, when = [], dt.datetime(2026, 1, 7, 3, 30, tzinfo=dt.timezone.utc)
        for _ in range(60):
            alive = [r for r in runs if parse(r) > when]
            previous = "" if len(alive) % 12 == 0 else alive[-1][0]
            item = backup(INCR, when)
            runs = [*alive, (bc.name(item), previous, item)]
            state, objects = world(now=when + dt.timedelta(days=1))
            state["backups"] = [r[2] for r in runs] + state["backups"][-1:]
            state["records"] = [record("a", n, p) for n, p, _ in runs] + state["records"][-1:]
            for n, _, _ in runs:
                key = record("a", n).key("zfs")
                objects[key] = objects[key + ".zfsvol"] = 700
            for day in range(1, 6):
                now = when + dt.timedelta(days=day)
                if bc.fire_times("30 2 * * 2", now)[0] < when:
                    self.assertEqual(check(state, objects, now=now), [], f"{now}")
            when += dt.timedelta(days=7)

    def test_full_expires_too_early(self):
        """The situation of December 2026: extra manual runs expire and move the next full."""
        state, objects = world(weeks=12)
        soon = NOW + dt.timedelta(days=1)
        for item in state["backups"][:3]:
            item["status"]["expiration"] = stamp(soon)
        self.one(check(state, objects), "FULL retain-quaterly-20261007033000 expires 2026-12-25 10:00 UTC but 11 newer")
        # The same records without an early expiry: the next run is a full, nothing is lost.
        for item in state["backups"][:3]:
            item["status"]["expiration"] = stamp(NOW + dt.timedelta(days=7))
        self.assertEqual(check(state, objects), [])

    def test_one_off_backups_of_a_new_volume(self):
        state, objects = world()
        extra = [one_off(NOW - dt.timedelta(hours=h)) for h in (2, 1)]
        state["backups"] += extra
        state["claims"].append(claim("s", "quaterly", when=NOW - dt.timedelta(hours=3)))
        for item, previous in zip(extra, ["", bc.name(extra[0])]):
            state["records"].append(record("s", bc.name(item), previous))
            key = state["records"][-1].key("zfs")
            objects[key] = objects[key + ".zfsvol"] = 700
        self.assertEqual(check(state, objects), [])
        del objects[key]  # its files still have to be there
        self.one(check(state, objects), "file missing")

    def test_expected_full_did_not_happen(self):
        """Flagged on the day of the run, long before the old full expires."""
        state, objects = world(weeks=13, ttl=365)
        newest = state["backups"][-2]["metadata"]["name"]
        self.one(check(state, objects), f"a new full was due but {newest} is an increment")
        state["records"][12].previous = ""
        self.assertEqual(check(state, objects), [])
        self.assertTrue(any(f"{newest}: 1 fulls, 0 increments" in line for line in self.lines))

    def test_increment_expires_too_early(self):
        state, objects = world(weeks=5)
        state["backups"][1]["status"]["expiration"] = stamp(NOW + dt.timedelta(days=2))
        self.one(check(state, objects), "increment")
        state["backups"][1]["status"]["expiration"] = stamp(NOW + dt.timedelta(days=15))
        self.assertEqual(check(state, objects), [])

    def test_wrong_kind_of_failure_is_not_hidden(self):
        state, objects = world()
        state["schedules"].append(schedule("retain-new", "0 5 * * 1", when=NOW))
        state["records"].append(record("z", "retain-new-1", schedule="retain-new"))
        state["claims"].append(claim("z", "new"))
        with self.assertRaisesRegex(bc.CheckError, "no incremental count"):
            check(state, objects)


def parse(run):
    return bc.parse_time(run[2]["status"]["expiration"])


# --- streams -------------------------------------------------------------------------------------


def fletcher4(data, words):
    a, b, c, d = words
    for (value,) in struct.iter_unpack("<I", data):
        a = (a + value) % 2**64
        b = (b + a) % 2**64
        c = (c + b) % 2**64
        d = (d + c) % 2**64
    return a, b, c, d


def stream(volume, name, toguid, fromguid=0, payload=b"data" * 1024):
    """BEGIN, one 4 KiB WRITE, END, with the running checksums that `zfs send` adds."""
    toname = f"pool/{volume}@{name}".encode()
    begin = struct.pack("<IIQQQIIQQ256s", 0, 0, bc.BEGIN_MAGIC, 1, 0, 2, 0, toguid, fromguid, toname)
    write = struct.pack("<IIQIIQQQ", 3, 0, 1, 19, 0, 0, len(payload), toguid).ljust(280, b"\0")
    data = begin
    words = fletcher4(begin, (0, 0, 0, 0))
    words = fletcher4(write, words)
    write += struct.pack("<4Q", *words)
    words = fletcher4(write[280:], words)
    words = fletcher4(payload, words)
    data += write + payload
    end = struct.pack("<II4QQ", 5, 0, *words, toguid).ljust(280, b"\0")
    return data + end + struct.pack("<4Q", *fletcher4(end, words))


class Handler(http.server.BaseHTTPRequestHandler):
    files, cut = {}, []

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        key = urllib.parse.unquote(url.path).removeprefix("/velero").lstrip("/")
        if not key:
            names = sorted(self.files)
            token = int(urllib.parse.parse_qs(url.query).get("continuation-token", ["0"])[0])
            page = names[token:token + 2]
            more = token + 2 < len(names)
            body = "".join(f"<Contents><Key>{n}</Key><Size>{len(self.files[n])}</Size></Contents>" for n in page)
            body += f"<IsTruncated>{str(more).lower()}</IsTruncated>"
            body += f"<NextContinuationToken>{token + 2}</NextContinuationToken>" if more else ""
            data = f'<L xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{body}</L>'.encode()
        elif key in self.files:
            data = self.files[key]
            if value := self.headers.get("Range"):
                first, last = value.removeprefix("bytes=").split("-")
                data = data[int(first):int(last) + 1] if first else data[-int(last):]
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if key in self.cut and not self.headers.get("Range"):
            self.cut.remove(key)
            data = data[:len(data) // 2]
            self.close_connection = True
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@unittest.skipUnless(ZSTREAM, "zstream is not installed")
class Contents(Quiet):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        self.sleep, bc.time.sleep = bc.time.sleep, lambda _: None
        self.now = dt.datetime.now(dt.timezone.utc)
        self.state, _ = world(now=self.now)
        files = {}
        for number, r in enumerate(self.state["records"], start=1):
            source = number - 1 if r.previous else 0
            files[r.key("zfs")] = stream(r.volume, r.backup, number, source)
            files[r.key("zfs") + ".zfsvol"] = b"{}"
        Handler.files, Handler.cut = files, []
        self.keys = [r.key("zfs") for r in self.state["records"]]
        self.store = bc.Store(f"http://127.0.0.1:{self.server.server_port}", "r", "velero", "k", "s")

    def tearDown(self):
        bc.time.sleep = self.sleep
        super().tearDown()

    def check(self, mode="contents", states=None):
        answers = list(states or [])
        cluster = type("C", (), {"state": lambda _: answers.pop(0) if answers else self.state})()
        return bc.run(mode, cluster, self.store, CONFIG)

    def test_good(self):
        self.assertEqual(self.check(), [])
        self.assertEqual(self.check("records"), [])
        self.assertEqual(sum(line.startswith("ok ") for line in self.lines), 2)  # only the new ones

    def test_reads_everything_since_the_last_success(self):
        self.state["last_success"] = self.now - dt.timedelta(days=12)
        self.assertEqual(self.check(), [])
        self.assertEqual(sum(line.startswith("ok ") for line in self.lines), 3)

    def test_truncated(self):
        data = Handler.files[self.keys[3]]
        for size in (len(data) - 312, len(data) - 1, 3000, 624, 312, 100):
            with self.subTest(size):
                Handler.files[self.keys[3]] = data[:size]
                problems = self.check()
                self.assertTrue(problems)
                self.assertTrue(all(self.keys[3] in p for p in problems), problems)

    def test_every_flipped_byte_is_found(self):
        """Header, record, payload and end record. A few are found by the link check instead."""
        good = Handler.files[self.keys[3]]
        missed = []
        for offset in [*range(0, 624, 7), *range(624, len(good) - 312, 511), *range(len(good) - 312, len(good), 5)]:
            data = bytearray(good)
            data[offset] ^= 0x10
            Handler.files[self.keys[3]] = bytes(data)
            if not self.check():
                missed.append(offset)
        self.assertEqual(missed, [])

    def test_trailing_data(self):
        Handler.files[self.keys[3]] += b"\0" * 312
        self.assertTrue(self.check())

    def test_broken_chain_anywhere(self):
        r = self.state["records"][1]  # an old link, whose contents are not read again
        Handler.files[self.keys[1]] = stream("a", r.backup, 2, 77)
        self.one(self.check(), f"{self.keys[1]}: does not continue {r.previous}")

    def test_full_and_increment_mixed_up(self):
        full, second = self.state["records"][:2]
        good = Handler.files[self.keys[1]]
        Handler.files[self.keys[1]] = stream("a", second.backup, 2, 0)
        self.one(self.check(), "recorded as an increment but it is a full")
        Handler.files[self.keys[1]] = good
        Handler.files[self.keys[0]] = stream("a", full.backup, 1, 9)
        self.one([p for p in self.check() if self.keys[0] in p], "recorded as a full but it is an increment")

    def test_stream_of_another_volume(self):
        Handler.files[self.keys[3]] = stream("b", self.state["records"][3].backup, 4, 3)
        self.one(self.check(), "contains another snapshot")

    def test_missing_file(self):
        del Handler.files[self.keys[4]]
        self.assertTrue(any("missing" in p for p in self.check()))
        self.assertTrue(any("file missing" in p for p in self.check("records")))

    def test_dropped_connection_is_retried(self):
        Handler.cut = [self.keys[3]]
        self.assertEqual(self.check(), [])
        self.assertTrue(any(line.startswith("retrying") for line in self.lines))

    def test_unreachable_store_is_a_failure(self):
        self.store.endpoint = "http://127.0.0.1:1"
        with self.assertRaises(bc.CheckError):
            self.check()

    def test_backup_starting_meanwhile_restarts_the_check(self):
        busy, _ = world(now=self.now)
        busy["backups"].append(backup("retain-x", self.now))
        self.assertEqual(self.check(states=[self.state, busy, busy, busy]), [])
        self.assertEqual(sum("starting over" in line for line in self.lines), 1)
        self.assertEqual(sum(line.startswith("ok ") for line in self.lines), 2)  # not read twice

    def test_damage_survives_a_restart(self):
        data = bytearray(Handler.files[self.keys[3]])
        data[1000] ^= 1
        Handler.files[self.keys[3]] = bytes(data)
        busy, _ = world(now=self.now)
        busy["backups"].append(backup("retain-x", self.now))
        self.one(self.check(states=[self.state, busy, busy, busy]), "checksum mismatch")

    def test_endless_backups_are_a_failure(self):
        states = [self.state]
        for i in range(1, 7):
            state, _ = world(now=self.now)
            state["backups"] += [backup("retain-x", self.now + dt.timedelta(minutes=m)) for m in range(i)]
            states.append(state)
        with self.assertRaisesRegex(bc.CheckError, "kept starting"):
            self.check(states=states)


if __name__ == "__main__":
    unittest.main()
