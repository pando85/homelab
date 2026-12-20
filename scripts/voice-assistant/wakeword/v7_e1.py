#!/usr/bin/env python3
"""Kivi v7 E1 (plan 2026-12-15-v7-plan.md section 5): does the v7 TTS core transfer better to real voices than the Piper
core? Arms OLD, NEW and MIX trained from scratch (seeds 2, 3, 4, no household positives; `$KH/v7/run/stages/30_e1.sh`).

Metric, fixed in plan section 10 "E1" before any E1 model was trained:
  1. Room false fires: each head on the cached server-exact room embeddings (`labelq/room_emb`, v6_room framing) of
     the held-out room set, the selection days 2026-11-20 and -24 (left out of the `v6p5/sel` build the arms train
     on); detections above the threshold with a 2 s refractory, minus those inside the full build's room exclusions
     or within 3 s of a live wake that is not a trusted false wake (calls and unclear moments are not false fires).
  2. Reference rate: released v6.5 (`oye_kivi_ctx5`, raw 0.9895) on the same pieces with the same rule.
  3. Per run: t* = the lowest threshold on GRID whose fires per hour are <= the reference's ("matched" false when even
     the top of the grid fires more; t* is then the top). v6.5 has 0 fires in 95.6 h, so t* sits just above the run's
     highest kept room score. Context only, not in the rule: the same measures at 1 fire per 24 h.
  4. Real-call recall at t* = accept share of the `v6p5/full/feat/pos_live.npy` rows (every trusted real household
     call, 150 rows per call); also the clean calls caught (any of a call's rows above t*), the held-out synthetic
     speakers (v7 P3 `pos_heldout`), the old C5 voices and the held-out near negatives.
  5. Rule: the median over seeds of NEW and MIX minus OLD's median; if the better of them is >= 5 points, it is the
     v7 core (NEW on a tie); otherwise the core does not change.
Counts and rates only (K-407): no audio is read here, only cached embeddings and feature rows.

    v7_e1.py room --model v65=releases/.../oye_kivi_ctx5_uncalibrated.onnx:0.9895 --out v7/e1/room_ref.json
    v7_e1.py eval --runs v7/e1/runs --out v7/e1/e1.json --md v7/e1/e1.md
"""
import argparse
import json
import os
import statistics
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

KH = Path(os.environ.get("KIVI_HOME", Path.home() / "kivi-models" / "data"))
ROOM_INDEX = KH / "labelq/room_emb/index.json"
HELDOUT_DAYS = ("2026-11-20", "2026-11-24")
ROOM_EXCLUDE = KH / "v6p5/full/room_exclude.json"
REF = ("v65", KH / "releases/v6-p5-oye-kivi-2026-12-15/model/oye_kivi_ctx5_uncalibrated.onnx", 0.9895)
POS_LIVE = KH / "v6p5/full/feat/pos_live.npy"
LIVE_V6P3_ROWS = 1800        # the 12 v6p3 calls (augmented rows, no per-call map); then 150 rows per clean call
PER_CALL = 150
P3 = KH / "v7/p3/feat"
HELDOUT = {"heldout_pos": P3 / "pos_heldout.npy", "heldout_near": P3 / "near_heldout.npy"}
C5_SETS = (("c5_clean", "vnext/feat/eval_pos_clean.npz"), ("c5_tv10", "vnext/feat/eval_pos_snr10.npz"),
           ("c5_quiet", "vnext/feat/eval_pos_quiet.npz"))
MATCH_S = 3.0
REFRACTORY_S = 2.0
RULE_POINTS = 5.0
ARMS = ("OLD", "NEW", "MIX")
GRID = np.unique(np.round(np.concatenate([np.arange(0.5, 0.9, 0.01), 1 - np.logspace(-1, -7, 601)]), 10))
PER_DAY_FIRES = 1.0          # secondary operating point (context only, not in the rule): 1 room fire per 24 h


# ---------------------------------------------------------------- pure helpers (tested without models)

def events(times, p, thr, refractory=REFRACTORY_S):
    """Detection times: probability above thr, 2 s refractory (wyoming-openwakeword handler)."""
    out, last = [], -1e18
    for i in np.flatnonzero(np.asarray(p) > thr):
        if times[i] - last >= refractory:
            out.append(float(times[i]))
            last = times[i]
    return out


def merge_intervals(intervals):
    """{device: [(a, b)]} -> {device: (starts, ends)} merged and sorted, for vectorised membership."""
    out = {}
    for dev, xs in intervals.items():
        m = []
        for a, b in sorted(xs):
            if m and a <= m[-1][1]:
                m[-1][1] = max(m[-1][1], b)
            else:
                m.append([a, b])
        out[dev] = (np.array([x[0] for x in m]), np.array([x[1] for x in m]))
    return out


def excluded(ts, dev, merged):
    """Boolean mask of the epoch times inside any merged interval of the device."""
    ts = np.asarray(ts, float)
    if dev not in merged or not len(merged[dev][0]):
        return np.zeros(len(ts), bool)
    st, en = merged[dev]
    i = np.searchsorted(st, ts, side="right") - 1
    return (i >= 0) & (ts <= en[np.maximum(i, 0)])


def fires_curve(pieces, grid, merged, cap=2000):
    """Kept fires per grid threshold over pieces [(device, start epoch, times, probs)], scanned from the top of the
    grid down; below the first threshold whose total passes cap the counts are left at cap + 1 (never matched)."""
    pre = [(dev, t0, times[p > grid[0]], p[p > grid[0]]) for dev, t0, times, p in pieces]
    out = np.full(len(grid), cap + 1, int)
    for j in np.argsort(grid)[::-1]:
        k = 0
        for dev, t0, tt, pp in pre:
            ev = np.asarray(events(tt, pp, grid[j]))
            if len(ev):
                k += int((~excluded(t0 + ev, dev, merged)).sum())
        out[j] = k
        if k > cap:
            break
    return out


def match_threshold(grid, fires, hours, ref_rate):
    """The lowest grid threshold whose fires per hour are <= ref_rate (the top of the grid if none)."""
    ok = np.flatnonzero(np.asarray(fires) / hours <= ref_rate + 1e-12)
    return float(grid[ok.min()]) if len(ok) else float(grid[-1])


def live_recall(p, thr, v6p3_rows=LIVE_V6P3_ROWS, per_call=PER_CALL):
    """(row recall in %, clean calls caught, clean calls) of pos_live scores at thr."""
    p = np.asarray(p)
    clean = p[v6p3_rows:]
    n = len(clean) // per_call
    caught = int((clean[:n * per_call].reshape(n, per_call) > thr).any(1).sum())
    return 100.0 * float((p > thr).mean()), caught, n


def verdict(recall):
    """recall: {arm: {seed: real-call recall %}} -> (core, medians, deltas, sentence). Rule of plan section 5."""
    med = {a: statistics.median(recall[a].values()) for a in ARMS if recall.get(a)}
    delta = {a: round(med[a] - med["OLD"], 2) for a in ("NEW", "MIX") if a in med}
    ok = [a for a in ("NEW", "MIX") if a in delta and delta[a] >= RULE_POINTS]
    if not ok:
        return "OLD", med, delta, (f"neither NEW ({delta.get('NEW')}) nor MIX ({delta.get('MIX')}) beats OLD by "
                                   f">= {RULE_POINTS:g} points: the core does not change; report to the owner, no v7 "
                                   f"release on the new core")
    best = max(ok, key=lambda a: (med[a], a == "NEW"))
    return best, med, delta, f"{best} beats OLD by {delta[best]} points (>= {RULE_POINTS:g}): {best} is the v7 core"


# ---------------------------------------------------------------- data access

def room_intervals():
    """Exclusions per device (epoch intervals): the full build's room exclusions plus 3 s around every live wake of the
    held-out days that is not a trusted false wake. Labels and times only."""
    import kivi_fair_fa as F
    import kivi_live_wakes as L
    iv = {d: [tuple(x) for x in xs] for d, xs in json.loads(ROOM_EXCLUDE.read_text()).items()}
    n = 0
    for r in L.read_table(F.ROOT / "live" / "live_wakes.csv"):
        t = L.detection_epoch(r)
        if F.madrid(t)[0] in HELDOUT_DAYS and F.live_class(r) != "false":
            iv.setdefault(r["device"], []).append((t - MATCH_S, t + MATCH_S))
            n += 1
    return merge_intervals(iv), n


def room_pieces():
    import v6_room as R
    a = argparse.Namespace(index=str(ROOM_INDEX), part=",".join(f"d-{d.replace('-', '')}" for d in HELDOUT_DAYS),
                           local_date=",".join(HELDOUT_DAYS))
    return R.load_index(a)


def room_scores(head, pieces):
    import v6_room as R
    out = []
    for pc in pieces:
        e = np.load(pc["emb"], mmap_mode="r")
        steps, p = R.piece_probs(head, e)
        out.append((pc["device"], R._utc(pc["start_utc"]).timestamp(), R.step_time(steps), p))
    return out


def room_eval(head, pieces, intervals, extra=()):
    sc = room_scores(head, pieces)
    hours = sum(pc["samples"] for pc in pieces) / 16000 / 3600
    grid = np.unique(np.concatenate([GRID, np.asarray(extra, float)]))
    return grid, fires_curve(sc, grid, intervals), hours


def cmd_room(a):
    import v6_room as R
    pieces = room_pieces()
    iv, n_live = room_intervals()
    res = {"days": HELDOUT_DAYS, "pieces": len(pieces), "live_wakes_excluded": n_live, "models": {}}
    for spec in a.model:
        name, rest = spec.split("=", 1)
        path, thr = rest.rsplit(":", 1)
        h = R.Head(KH / path)
        grid, fires, hours = room_eval(h, pieces, iv, [float(thr)])
        k = int(fires[list(grid).index(float(thr))])
        res["hours"] = round(hours, 3)
        res["models"][name] = {"path": path, "threshold": float(thr), "fires": k, "per_hour": k / hours,
                               "curve": {f"{t:.9g}": int(f) for t, f in zip(grid, fires) if f}}
        print(f"{name} @ {thr}: {k} fires in {hours:.1f} h", flush=True)
    Path(a.out).write_text(json.dumps(res, indent=1))
    os.chmod(a.out, 0o600)


def cmd_eval(a):
    import v6_room as R
    import v6_seq_eval as SE
    ref = json.loads(Path(a.ref).read_text())
    rm = ref["models"][REF[0]]
    ref_rate = rm["per_hour"]
    pieces = room_pieces()
    iv, _ = room_intervals()
    live = np.load(POS_LIVE)
    held = {k: np.load(p) for k, p in HELDOUT.items() if p.exists()}
    c5 = {lab: np.load(KH / f) for lab, f in C5_SETS}
    out = {"reference": {"model": rm["path"], "threshold": rm["threshold"], "fires": rm["fires"],
                         "hours": ref["hours"], "per_hour": ref_rate}, "runs": {}}
    if a.with_reference:
        h = R.Head(REF[1])
        out["reference"].update(score_head(h, rm["threshold"], live, held, c5, SE))
    for d in sorted(Path(a.runs).iterdir()):
        if not (d / "kivi.onnx").exists() or d.name[:3] not in ARMS:
            continue
        h = R.Head(d / "kivi.onnx")
        grid, fires, hours = room_eval(h, pieces, iv)
        t = match_threshold(grid, fires, hours, ref_rate)
        k = int(fires[list(grid).index(t)])
        r = {"arm": d.name[:3], "seed": int(d.name[3:]), "threshold": t, "fires": k,
             "matched": bool(k / hours <= ref_rate + 1e-12), "hours": round(hours, 3)}
        r.update(score_head(h, t, live, held, c5, SE))
        t1 = match_threshold(grid, fires, hours, PER_DAY_FIRES / 24)
        r["at_1_per_day"] = {"threshold": t1, **score_head(h, t1, live, held, {}, SE)}
        out["runs"][d.name] = r
        print(json.dumps({d.name: r}), flush=True)
    rec = {}
    for n, r in out["runs"].items():
        rec.setdefault(r["arm"], {})[r["seed"]] = r["live_row_recall"]
    core, med, delta, why = verdict(rec)
    out["verdict"] = {"core": core, "medians": med, "delta_vs_old": delta, "reason": why}
    Path(a.out).write_text(json.dumps(out, indent=1))
    os.chmod(a.out, 0o600)
    Path(a.md).write_text(markdown(out))
    print(why)


def score_head(h, t, live, held, c5, SE):
    lr, caught, n = live_recall(h(live), t)
    r = {"live_row_recall": round(lr, 2), "live_calls_caught": caught, "live_calls_clean": n}
    for k, x in held.items():
        r[k] = round(100 * float((h(x) > t).mean()), 2)
    for lab, z in c5.items():
        r[lab] = round(100 * float((SE.clip_max(h, z) > t).mean()), 2)
    return r


def markdown(out):
    ref = out["reference"]
    cols = ["threshold", "fires", "matched", "live_row_recall", "live_calls_caught", "heldout_pos", "heldout_near", "c5_clean",
            "c5_tv10", "c5_quiet"]
    lines = [f"Reference: v6.5 at {ref['threshold']} = {ref['fires']} room fires in {ref['hours']} h "
             f"({ref['per_hour']:.4f}/h) on the held-out room set.", "",
             "| run | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 1)]
    rows = sorted(out["runs"].items(), key=lambda kv: (ARMS.index(kv[1]["arm"]), kv[1]["seed"]))
    if "live_row_recall" in ref:
        rows = [("v6.5 (reference, warm, with household positives)", {**ref})] + rows
    for n, r in rows:
        lines.append(f"| {n} | " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    lines += ["", "Context only (not in the rule), at 1 room fire per 24 h: " + "; ".join(
        f"{n} t {r['at_1_per_day']['threshold']:.7g} live {r['at_1_per_day']['live_row_recall']}"
        for n, r in rows if "at_1_per_day" in r) + "."]
    v = out["verdict"]
    lines += ["", "Median real-call row recall per arm: " + ", ".join(f"{a} {m:.2f}" for a, m in v["medians"].items())
              + "; vs OLD: " + ", ".join(f"{a} {d:+.2f}" for a, d in v["delta_vs_old"].items()) + ".",
              "", f"**Verdict (rule of section 5, applied mechanically): {v['reason']}.**", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("room")
    s.add_argument("--model", action="append", required=True, metavar="NAME=ONNX:THRESHOLD")
    s.add_argument("--out", required=True)
    s = sub.add_parser("eval")
    s.add_argument("--runs", required=True)
    s.add_argument("--ref", required=True, help="room_ref.json of `room` (reference fires)")
    s.add_argument("--out", required=True)
    s.add_argument("--md", required=True)
    s.add_argument("--with-reference", action="store_true", help="also score v6.5 itself (context row)")
    a = ap.parse_args()
    {"room": cmd_room, "eval": cmd_eval}[a.cmd](a)


if __name__ == "__main__":
    main()
