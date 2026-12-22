#!/usr/bin/env python3
"""Kivi v7.0 (kivi-models docs/plan/2026-12-22-v70-plan.md, owner 2026-12-22: train on every clip, verify on clips
labelled later). The v6p5 build rules on every collected day plus E1f's recipe H. Counts, scores and rates only.

    v70.py clean | build                 # v6p5_data.py on every day -> v70/clean, v70/full
    v70.py opoint --out v70/opoint.json  # operating point from the E1f models (trained on days < 2026-11-20)
    v70.py target                        # v6.5's operating point carried to recipe H -> v70/target.json
    v70.py pick                          # threshold per final seed and the seed, by the plan's rule -> v70/pick.json
"""
import argparse
import json
import os
import statistics as st
import sys
from collections import Counter
from pathlib import Path

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import v6p4_select as S4  # noqa: E402
import v6p5_data as V  # noqa: E402
import v7_e1 as E  # noqa: E402

KH = E.KH
BASE = KH / "v70"
CUT = "2026-11-20"
SEEDS = range(5, 14)
V65 = (str(E.REF[1]), 0.9895)
FLOOR = 0.9


def setup():
    V.BASE, V.CLEAN = BASE, BASE / "clean"
    V.MINE_FLOORS = {**V.MINE_FLOORS, "v6.5": 0.5}          # the head that scored the new days
    V.V6X = V.V6X + ("v6.5",)


def cmd_clean(a):
    import kivi_clean as KC
    setup()
    orig = KC.feat_cache

    def cache(key):                                         # v6p5's cached features are read, never written
        new = orig(key)
        old = KH / "v6p5" / "clean" / "feat" / new.name
        return old if old.exists() and not new.exists() else new
    KC.feat_cache = cache
    V.cmd_clean(a)


def cmd_build(a):
    setup()
    a.mode = "full"
    V.cmd_build(a)


# ---------------------------------------------------------------- room scores

def gpu_probs(heads, e, first, batch=32768):
    """v6_room.piece_probs for several heads at once: the windows are cut on the GPU."""
    import torch
    x = torch.from_numpy(np.asarray(e, np.float32)).to(heads[0].dev)
    v = x.unfold(0, 16, 1).transpose(1, 2)[first:]                 # window j -> step j + 15
    out = [[] for _ in heads]
    with torch.no_grad():
        for k in range(0, len(v), batch):
            w = v[k:k + batch].contiguous()
            for i, h in enumerate(heads):
                out[i].append(h.net(w).reshape(-1).float().cpu().numpy())
    return [np.concatenate(o) if o else np.zeros(0, np.float32) for o in out]


def room(runs, since, out):
    """Every cached room piece of the days >= since: the steps above FLOOR per run, and the hours per day."""
    import v6_room as R
    if Path(out).exists():
        return json.loads(Path(out).read_text())
    heads = {n: R.Head(p) for n, p in runs.items()}
    res = {"since": since, "hours": Counter(), "runs": {n: [] for n in runs}}
    first, checked = R.FIRST_STEP - 15, False
    for pc in json.loads(E.ROOM_INDEX.read_text())["pieces"]:
        day = R.local_date(pc["start_utc"])
        if day < since or not Path(pc["emb"]).exists():
            continue
        e = np.load(pc["emb"], mmap_mode="r")
        if len(e) < R.FIRST_STEP + 1:
            continue
        ps, t0 = gpu_probs(list(heads.values()), e, first), R._utc(pc["start_utc"]).timestamp()
        if not checked:                                            # same numbers as the frozen evaluation code
            steps, p = R.piece_probs(next(iter(heads.values())), e)
            assert len(p) == len(ps[0]) and np.abs(p - ps[0]).max() < 1e-4 and steps[0] == first + 15
            checked = True
        res["hours"][day] += pc["samples"] / 16000 / 3600
        for n, p in zip(heads, ps):
            i = np.flatnonzero(p > FLOOR)
            if len(i):
                res["runs"][n].append([pc["device"], (t0 + R.step_time(i + first + 15)).round(3).tolist(),
                                       p[i].astype(float).round(7).tolist()])
    Path(out).write_text(json.dumps(res))
    os.chmod(out, 0o600)
    return res


def masks():
    """Merged intervals: `calls` = 3 s around live wakes that are not trusted false wakes and owner attempts / unclear
    windows; `known` = calls plus the build's exclusions (windows still waiting for a label)."""
    import kivi_clean as KC
    import kivi_fair_fa as F
    import kivi_live_wakes as L
    import v6p4_data as D
    calls = {}
    for r in L.read_table(F.ROOT / "live" / "live_wakes.csv"):
        if F.live_class(r) != "false":
            t = L.detection_epoch(r)
            calls.setdefault(r["device"], []).append((t - E.MATCH_S, t + E.MATCH_S))
    wins = KC.window_rows()
    for w in wins:
        if D.window_class(w) in ("attempt", "unclear"):
            calls.setdefault(w["device"], []).append((w["t"] - E.MATCH_S, w["t"] + E.MATCH_S))
    iv, _, _ = D.build_exclusions(wins, KC.plan_pending_refs())
    known = {d: [tuple(x) for x in iv.get(d, [])] + calls.get(d, []) for d in set(iv) | set(calls)}
    return E.merge_intervals(calls), E.merge_intervals(known)


def fires(rec, grid, merged):
    out = np.zeros(len(grid), int)
    for dev, t, p in rec:
        t, p = np.array(t), np.array(p)
        for j, th in enumerate(grid):
            ev = np.asarray(E.events(t, p, th))
            if len(ev):
                out[j] += int((~E.excluded(ev, dev, merged)).sum())
    return out


GRID = S4.GRID


def synth(path, t):
    import v6_room as R
    h = R.Head(path)
    return round(100 * float(S4.r_curve(h, S4.R_SETS)[int(np.argmin(np.abs(GRID - t)))]), 2)


def lowest(k, limit):
    ok = np.flatnonzero(k <= limit)
    return int(ok.min()) if len(ok) else len(GRID) - 1


def cmd_opoint(a):
    """Per E1f model and allowed fire count: threshold, synthetic accept rate R, held-out real calls."""
    import v6_room as R
    runs = {f"{k}{s}": str(KH / f"v7/e1f/runs/{k}{s}/kivi.onnx") for k in "AH" for s in SEEDS}
    rm = room({**runs, "v6.5": V65[0]}, CUT, BASE / "room_e1f.json")
    calls, known = masks()
    hours = sum(rm["hours"].values())
    live = np.load(KH / "v7/e1b/heldout/pos_calls.npy")
    ref = {lab: int(fires(rm["runs"]["v6.5"], [V65[1]], m)[0]) for lab, m in (("raw", calls), ("known", known))}
    print(f"{len(rm['hours'])} days, {hours:.0f} h; v6.5 at {V65[1]}: fires {ref} (in-sample until 2026-12-13), "
          f"R {synth(*V65)}")
    out = {"hours": hours, "days": rm["hours"], "v6.5": ref, "table": {}}
    cur = {n: {"raw": fires(rm["runs"][n], GRID, calls), "known": fires(rm["runs"][n], GRID, known)} for n in runs}
    print("| arm | count | fires allowed | threshold | R | real-call recall | calls of 52 |\n" + "|---|" * 7)
    for lab in ("raw", "known"):
        for lim in (0, 1, 2, 4, 7, 14):
            for k in "AH":
                rows = []
                for s in SEEDS:
                    n = f"{k}{s}"
                    t = float(GRID[lowest(cur[n][lab], lim)])
                    p = R.Head(runs[n])(live)
                    rec, caught, _ = E.live_recall(p, t, 0, E.PER_CALL)
                    rows.append((t, synth(runs[n], t), rec, caught))
                med = [round(st.median(c), 4) for c in zip(*rows)]
                out["table"][f"{lab}|{lim}|{k}"] = {"median": med, "rows": rows}
                print(f"| {k} | {lab} | {lim} | " + " | ".join(map(str, med)) + " |", flush=True)
    Path(a.out).write_text(json.dumps(out, indent=1))
    os.chmod(a.out, 0o600)


def rcurve(path):
    import v6_room as R
    return 100 * S4.r_curve(R.Head(path), S4.R_SETS)


def at_r(rc, target):
    """The highest grid threshold whose synthetic accept rate is >= target."""
    k = np.flatnonzero(rc >= target - 1e-9)
    return int(k.max()) if len(k) else 0


def live_at(path, t, npy="v7/e1b/heldout/pos_calls.npy", skip=0):
    import v6_room as R
    return E.live_recall(R.Head(path)(np.load(KH / npy)), t, skip, E.PER_CALL)


def cmd_target(a):
    """v6.5's operating point carried to recipe H: A at v6.5's R -> its fires on days it never saw -> H's R there."""
    rm = json.loads((BASE / "room_e1f.json").read_text())
    calls, _ = masks()
    r65 = float(rcurve(V65[0])[int(np.argmin(np.abs(GRID - V65[1])))])
    rows = {"A": [], "H": []}
    for s in SEEDS:
        n = str(KH / f"v7/e1f/runs/A{s}/kivi.onnx")
        j = at_r(rcurve(n), r65)
        rows["A"].append((float(GRID[j]), r65, int(fires(rm["runs"][f"A{s}"], GRID[[j]], calls)[0]),
                          *live_at(n, GRID[j])[:2]))
    budget = int(st.median(r[2] for r in rows["A"]))
    for s in SEEDS:
        n = str(KH / f"v7/e1f/runs/H{s}/kivi.onnx")
        k = fires(rm["runs"][f"H{s}"], GRID, calls)
        j = lowest(k, budget)
        rows["H"].append((float(GRID[j]), float(rcurve(n)[j]), int(k[j]), *live_at(n, GRID[j])[:2]))
    out = {"R_v65": round(r65, 2), "budget": budget, "hours": sum(rm["hours"].values()),
           "R_target": round(st.median(r[1] for r in rows["H"]), 2), "rows": rows}
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}))
    for k, v in rows.items():
        print(k, "median threshold / R / fires / recall / calls:", [round(st.median(c), 4) for c in zip(*v)],
              "calls per seed", [r[4] for r in v], "fires per seed", [r[2] for r in v])
    (BASE / "target.json").write_text(json.dumps(out, indent=1))


def cmd_pick(a):
    """The plan's rule on the final runs v70/runs/H5 .. H13 (trained on every day: all numbers here are in-sample)."""
    import v6_room as R
    tgt = json.loads((BASE / "target.json").read_text())["R_target"]
    runs = {f"H{s}": str(BASE / f"runs/H{s}/kivi.onnx") for s in SEEDS}
    rm = room({**runs, "v6.5": V65[0]}, CUT, BASE / "room_final.json")
    calls, known = masks()
    pos = "v70/full/feat/pos_live.npy"

    def row(n, path, t, r):
        h, m = R.Head(path), {}
        m["threshold"], m["R"] = round(t, 4), round(r, 2)
        m["fires"] = int(fires(rm["runs"][n], [t], calls)[0])
        m["fires_not_pending"] = int(fires(rm["runs"][n], [t], known)[0])
        rec, m["calls"], m["calls_of"] = live_at(path, t, pos, E.LIVE_V6P3_ROWS)
        m["row_recall"] = round(rec, 2)
        m["c5"] = {k: round(100 * v, 2) for k, v in S4.c5_rates(h, t).items()}
        m["piper_near"] = round(100 * float((h(np.load(KH / S4.NEAR)) > t).mean()), 3)
        return m
    ref = row("v6.5", V65[0], V65[1], float(rcurve(V65[0])[int(np.argmin(np.abs(GRID - V65[1])))]))
    out = {"R_target": tgt, "hours": sum(rm["hours"].values()), "v6.5": ref, "runs": {}}
    print("v6.5", json.dumps(ref))
    for n, path in runs.items():
        rc = rcurve(path)
        j = at_r(rc, tgt)
        m = row(n, path, float(GRID[j]), float(rc[j]))
        m["ok"] = {"c5": all(m["c5"][k] >= ref["c5"][k] - 5 for k in ref["c5"]), "calls": m["calls"] >= ref["calls"],
                   "fires": m["fires"] <= ref["fires"]}
        out["runs"][n] = m
        print(n, json.dumps(m), flush=True)
    ok = [n for n, m in out["runs"].items() if all(m["ok"].values())]
    key = {n: (out["runs"][n]["fires"], -out["runs"][n]["row_recall"]) for n in ok}
    out["chosen"] = min(ok, key=key.get) if ok else None
    print("chosen:", out["chosen"])
    (BASE / "pick.json").write_text(json.dumps(out, indent=1))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["clean", "build", "opoint", "target", "pick"])
    ap.add_argument("--out")
    a = ap.parse_args()
    BASE.mkdir(parents=True, exist_ok=True)
    os.chmod(BASE, 0o700)
    if a.what == "opoint":
        a.out = a.out or str(BASE / "opoint.json")
    {"clean": cmd_clean, "build": cmd_build, "opoint": cmd_opoint, "target": cmd_target, "pick": cmd_pick}[a.what](a)


if __name__ == "__main__":
    main()
