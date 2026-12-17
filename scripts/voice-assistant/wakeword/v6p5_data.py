#!/usr/bin/env python3
"""Kivi v6.5 data, pre-registered in kivi-models docs/plan/2026-12-15-v6p5-plan.md (owner decisions K-415, K-010).
`v6p4_data.py` stays frozen; this builder reuses its recipe and helpers with every collected day. Counts only.

    v6p5_data.py clean             # kivi_clean.py build of every day into $KIVI_HOME/v6p5/clean (older caches read only)
    v6p5_data.py build --mode sel  # -> v6p5/sel/feat: every day except the selection days 2026-11-20 and -24
    v6p5_data.py build --mode full # -> v6p5/full/feat: every day (the final retrain of the selected recipe)
    v6p5_data.py counts            # counts per source, day role, TV and label, as markdown tables

Day rule (K-010 supersedes the K-007 train/test split for training): training reads EVERY collected day, odd and even.
The selection days 2026-11-20 and 2026-11-24 are left out of the `sel` build only (arm, seed and threshold are chosen on
them); the `full` build includes them. Verification is prospective: live days after the promote (K-010).

Sets written (v6p5/<mode>/feat/), as v6p4_data.py unless noted:
  pos_live, pos_att, hard, conv, negpart, winneg   v6p3 live sets of <= 2026-11-08 plus the clean live clips (true /
                false, owner or trusted auto, not uncertain) of every later day
  hwin_eve, hwin_day   labelled false windows of every table and day (owner, or trusted auto other-speech / noise)
  mined_v6x_day, mined_v6x_eve, mined_v5   room moments of `labelq/moments.json` where v6 / v6.2 / v6.3 / v6.4 >= 0.5
                (v6x) or v5 >= 0.3 (the floors now include the heads that scored the later days)
  room_w8       v6p3 room windows (2026-11-05/-06/-08, stride 8) minus the exclusions
  room_new      room windows of every day after 2026-11-08 with cached embeddings (stride ROOM_STRIDE) minus exclusions
"""
import argparse
import json
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import kivi_clean as KC  # noqa: E402
import kivi_live_wakes as L  # noqa: E402
import kivi_real_common as C  # noqa: E402
import v6p4_data as D  # noqa: E402

KH = C.kivi_home()
ROOT = KH / "datasets" / "real"
BASE = KH / "v6p5"
CLEAN = BASE / "clean"
P3 = KH / "v6p3" / "feat"
SEL_DAYS = ("2026-11-20", "2026-11-24")
GRANDFATHER = "2026-11-08"          # days up to here come from the v6p3 sets (augmented), later days from the clean inventory
MINE_FLOORS = {"v5": 0.3, "v6": 0.5, "v6.2": 0.5, "v6.3": 0.5, "v6.4": 0.5}
V6X = ("v6", "v6.2", "v6.3", "v6.4")
ROOM_STRIDE = 96                    # 1 window per 7.7 s of room audio (v6.4: 32 on two days); about 470 rows per hour
PER_CLIP = D.PER_CLIP
SETS = ("pos_live", "pos_att", "hard", "conv", "negpart", "winneg", "hwin_eve", "hwin_day", "mined_v6x_day",
        "mined_v6x_eve", "mined_v5", "room_w8", "room_new")


class After:
    """`day in After(d)` is True for every day after d (the clean-inventory days)."""
    def __init__(self, d):
        self.d = d

    def __contains__(self, day):
        return day > self.d


CLEAN_DAYS = After(GRANDFATHER)


def is_train(day, mode):
    return mode == "full" or day not in SEL_DAYS


def cmd_clean(a):
    """kivi_clean.py build of every day into v6p5/clean. The v6p4 and v6p3r caches are read when an item is there,
    never written, so both stay reproducible."""
    CLEAN.mkdir(parents=True, exist_ok=True)
    os.chmod(BASE, 0o700)
    os.chmod(CLEAN, 0o700)
    KC.OUT = CLEAN
    KC.is_train_day = lambda day: True
    KC.NEW_DAYS = CLEAN_DAYS
    KC.MINE_FLOORS = dict(MINE_FLOORS)
    KC.ROOM_STRIDE = ROOM_STRIDE
    orig = KC.feat_cache

    def cache(key):
        new = orig(key)                                    # KC.OUT is now v6p5/clean
        if new.exists():
            return new
        for old in (KH / "v6p4" / "clean" / "feat" / new.name, KH / "v6p3r" / "clean" / "feat" / new.name):
            if old.exists():
                return old
        return new
    KC.feat_cache = cache
    KC.cmd_build(a)


def cmd_build(a):
    mode = a.mode
    out_dir = BASE / mode
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    KC.OUT = CLEAN
    windows = KC.window_rows()
    win_by_ref = {(w["table"], w["id"]): w for w in windows}
    pending = KC.plan_pending_refs()
    iv, why, drop = D.build_exclusions(windows, pending)
    (out_dir / "room_exclude.json").write_text(json.dumps({d: [list(x) for x in v] for d, v in iv.items()}))
    os.chmod(out_dir / "room_exclude.json", 0o600)
    summ = {"mode": mode, "exclusions": dict(why), "rows": {}, "items": Counter(), "dropped": Counter()}
    live = D.live_rows()
    run_of = {k: r["run_id"] for k, r in live.items()}
    drop_runs = set(drop["live_run_ids"])
    drop_wins = set(drop["window_ids"])
    out = defaultdict(list)

    # 1. the v6p3 live sets (<= 2026-11-08), row by row, labels read now
    want = {"pos_spk01": ("pos_live", "true"), "pos_spk02": ("pos_live", "true"), "pos_att": ("pos_att", "attempt"),
            "hard": ("hard", "false"), "conv": ("conv", "false"), "negpart": ("negpart", "true"),
            "winneg": ("winneg", "false")}
    for g, (dst, need) in want.items():
        X = np.load(P3 / f"live_std_{g}.npy", mmap_mode="r")
        src = (P3 / f"live_std_{g}.npy.sources.txt").read_text().split("\n")[:len(X)]
        keep = np.zeros(len(X), bool)
        for i, s in enumerate(src):
            if s.startswith("win:"):
                _, table, ref = s.split(":", 2)
                w = win_by_ref.get((table, ref))
                if w is None:
                    summ["dropped"][f"v6p3 {g}: window gone"] += 1
                    continue
                day = KC.madrid(w["t"])[0]
                ok = (is_train(day, mode) and day not in CLEAN_DAYS and D.window_class(w) == need
                      and f"{table}:{ref}" not in drop_wins)
            else:
                r = live.get(s)
                if r is None:
                    summ["dropped"][f"v6p3 {g}: clip gone"] += 1
                    continue
                day = KC.madrid(L.detection_epoch(r))[0]
                ok = (is_train(day, mode) and day not in CLEAN_DAYS and D.live_class(r) == need
                      and run_of[s] not in drop_runs)
            keep[i] = ok
            if not ok:
                summ["dropped"][f"v6p3 {g}: label / drop / day"] += 1
        out[dst].append(np.asarray(X[keep], np.float16))
        summ["items"][f"v6p3 {g} sources kept"] += len({s for s, k in zip(src, keep) if k})

    # 2. clean inventory items, labels read now
    items = KC.read_items()
    H = {s: np.load(CLEAN / "feat" / f"house_{s}.npy", mmap_mode="r")
         for s in ("live_pos", "live_hard", "live_conv", "win_neg", "mined", "room_new", "win_att")
         if (CLEAN / "feat" / f"house_{s}.npy").exists()}
    by_run = {r["run_id"]: r for r in live.values()}
    for it in items:
        s = it["set"]
        if not is_train(it["day"], mode):
            summ["dropped"][f"{s}: selection day"] += 1
            continue
        if s in ("live_pos", "live_hard", "live_conv"):
            r = by_run.get(it["ref"])
            if r is None or it["day"] not in CLEAN_DAYS:       # <= 11-08 clips come from the v6p3 sets (augmented)
                continue
            if it["ref"] in drop_runs:
                summ["dropped"][f"{s}: drop.json"] += 1
                continue
            a0, b0 = it["rows"]
            if s == "live_pos":
                if D.live_class(r) != "true":
                    summ["dropped"]["live_pos: not a trusted call now"] += 1
                    continue
                rows = np.asarray(H[s][a0:b0], np.float16)[list(it["score_rows"])]
                dst = "pos_live"
            else:
                if D.live_class(r) != "false":
                    summ["dropped"][f"{s}: label now {D.live_class(r)}"] += 1
                    continue
                rows = np.asarray(H[s][a0:b0], np.float16)
                dst = "hard" if s == "live_hard" else "conv"
            if len(rows):
                out[dst].append(rows[np.resize(np.arange(len(rows)), PER_CLIP[dst])])
                summ["items"][f"{dst} clips|{'odd' if int(it['day'][-2:]) % 2 else 'even'}|{r['device']}|"
                              f"{r['label_source'] or 'none'}"] += 1
        elif s == "win_neg":
            w = win_by_ref.get((it["table"], it["ref"]))
            if w is None:
                continue
            if D.window_class(w) != "false" or ("window", w["table"], w["id"]) in pending:
                summ["dropped"]["window: not a definite false label now"] += 1
                continue
            if f"{it['table']}:{it['ref']}" in drop_wins:
                summ["dropped"]["window: drop.json"] += 1
                continue
            a0, b0 = it["rows"]
            dst = "hwin_eve" if it["evening"] else "hwin_day"
            out[dst].append(np.asarray(H[s][a0:b0], np.float16))
            summ["items"][f"{dst} windows|{it['device']}|{'owner' if w['source'] in KC.OWNER else 'auto'}"] += 1
        elif s == "mined":
            if D.inside_any(iv, it["device"], [it["t"]])[0]:
                summ["dropped"]["mined: excluded"] += 1
                continue
            sc = it["scores"]
            v6x = any(sc.get(h, 0) >= 0.5 for h in V6X)
            if not v6x and sc.get("v5", 0) < 0.3:
                continue
            dst = ("mined_v6x_eve" if it["evening"] else "mined_v6x_day") if v6x else "mined_v5"
            a0, b0 = it["rows"]
            out[dst].append(np.asarray(H[s][a0:b0], np.float16))
            summ["items"][f"{dst} moments|{it['device']}"] += 1
        elif s == "room_new":
            if it["day"] not in CLEAN_DAYS:
                continue
            a0, b0 = it["rows"]
            m = ~D.inside_any(iv, it["device"], it["row_t"])
            out["room_new"].append(np.asarray(H[s][a0:b0], np.float16)[m])
            summ["dropped"]["room_new rows excluded"] += int((~m).sum())
        elif s == "win_att":
            w = win_by_ref.get((it["table"], it["ref"]))
            if w is None or it["day"] <= GRANDFATHER:              # <= 11-08: v6p3 pos_att
                continue
            if D.window_class(w) != "attempt" or f"{it['table']}:{it['ref']}" in drop_wins:
                continue
            a0, b0 = it["rows"]
            rows = np.asarray(H[s][a0:b0], np.float16)
            out["pos_att"].append(rows[np.resize(np.arange(len(rows)), PER_CLIP["pos_att"])])
            summ["items"][f"pos_att owner attempts|{it['device']}"] += 1

    # 3. room windows of the v6p3 builder minus the new exclusions
    X = np.load(P3 / "room_train_w8.npy", mmap_mode="r")
    devs, ts = KC.w8_meta()
    assert len(devs) == len(X), (len(devs), len(X))
    keep = np.ones(len(X), bool)
    for dev in set(devs.tolist()):
        sel = devs == dev
        keep[sel] = ~D.inside_any(iv, dev, ts[sel])
    out["room_w8"].append(np.asarray(X[keep], np.float16))
    summ["dropped"]["room_w8 rows excluded"] = int((~keep).sum())

    D.OUT = out_dir
    for name in SETS:
        parts = [p for p in out.get(name, []) if len(p)]
        D.save(name, np.concatenate(parts) if parts else [], summ)
    summ["items"] = dict(sorted((k, v) for k, v in summ["items"].items() if v))
    summ["dropped"] = dict(sorted(summ["dropped"].items()))
    summ["selection_days_left_out"] = list(SEL_DAYS) if mode == "sel" else []
    (out_dir / "data_summary.json").write_text(json.dumps(summ, indent=1))
    os.chmod(out_dir / "data_summary.json", 0o600)
    print(json.dumps(summ, indent=1))


def role(day):
    if day in SEL_DAYS:
        return "selection"
    return "odd" if int(day[-2:]) % 2 else "even"


def cmd_counts(a):
    """Counts only, labels read now: labelled windows and live clips by source, day role, TV and class."""
    pend = KC.plan_pending_refs()
    win = Counter()
    for w in KC.window_rows():
        if w["table"] == KC.TABLE:
            continue
        cls = D.window_class(w)
        if ("window", w["table"], w["id"]) in pend and cls == "false":
            cls = "pending (blind audit of an auto label)"
        src = w["source"] if cls in ("false", "attempt") else ""
        win[(role(KC.madrid(w["t"])[0]), w["device"], cls, src or "-")] += 1
    live = Counter()
    for r in L.read_table(ROOT / "live" / "live_wakes.csv"):
        day = KC.madrid(L.detection_epoch(r))[0]
        live[(role(day), r["device"], r.get("trigger", "") or "-", D.live_class(r), r["label_source"] or "-")] += 1
    print("Windows: role, TV, class, label source\n")
    print(D.table_md(["role", "TV", "class", "source"], win, 4))
    print("\nLive clips: role, TV, trigger, class, label source\n")
    print(D.table_md(["role", "TV", "trigger", "class", "source"], live, 5))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("what", choices=["clean", "build", "counts"])
    ap.add_argument("--mode", choices=["sel", "full"], default="sel", help="(build) leave the selection days out or not")
    a = ap.parse_args()
    {"clean": cmd_clean, "build": cmd_build, "counts": cmd_counts}[a.what](a)


if __name__ == "__main__":
    main()
