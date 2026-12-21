#!/usr/bin/env python3
"""Kivi v7 E1b (kivi-models docs/plan/2026-12-15-v7-plan.md section 10 "E1b", fixed before training): does the MIX
synthetic core help a warm v6.5-style model on real calls it has not seen? E1 (cold, no household positives) was floored
near 0 on real calls for every arm (K-013), so it could not answer that.

Arms, warm start v6.4 (`v6p4/runs/s2`, trained on days <= 2026-11-16), 4 000 steps, seeds 2, 3, 4
(`$KH/v7/run/e1b.sh`):
  A   v6.5 arm A (`v6p5_train.sh` A) on the `cut` build
  M   A with the Piper core sets swapped for E1's MIX at the same rows per step
Data: the v6p5 build rules with every day >= CUT (2026-11-20) left out (`build`, -> v7/e1b/cut/feat).
Measure (`eval`):
  - t* per run: v6.5's room false fires per hour on the held-out room days 2026-11-20 and -24 (as E1, `v7_e1.py`);
  - held-out real-call recall at t*: the trusted live calls of days >= CUT (`heldout`, 150 rows per call), row share
    and calls caught; also held-out synthetic speakers, near negatives, C5 voices, and the same at 1 fire per 24 h.
Rule: M's median held-out real-call row recall minus A's >= 5 points, and M's median C5 clean recall not more than 5
points below A's -> "MIX helps" (E2 with N = MIX may follow, on the owner's word). Otherwise "MIX does not help".
Counts and rates only (K-407): no audio is read, only cached embeddings and feature rows.

    v7_e1b.py build
    v7_e1b.py heldout
    v7_e1b.py eval --runs v7/e1b/runs --out v7/e1b/e1b.json --md v7/e1b/e1b.md
"""
import argparse
import json
import os
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import v7_e1 as E  # noqa: E402

KH = E.KH
CUT = "2026-11-20"
OUT = KH / "v7" / "e1b"
HELD_CALLS = OUT / "heldout" / "pos_calls.npy"
ARMS = ("A", "M")
RULE_POINTS = 5.0
C5_GUARD = 5.0


def setup_builder():
    import kivi_clean as KC
    import v6p5_data as V
    V.BASE = OUT
    V.is_train = lambda day, mode: day < CUT
    KC.OUT = V.CLEAN                       # read-only: the v6p5 clean inventory
    return V, KC


def cmd_build(a):
    V, _ = setup_builder()
    OUT.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT, 0o700)
    V.cmd_build(argparse.Namespace(mode="cut"))


def cmd_heldout(a):
    """Trusted live calls of days >= CUT (clean inventory, same filters as the v6p5 build), 150 rows per call."""
    V, KC = setup_builder()
    import v6p4_data as D
    windows = KC.window_rows()
    _, _, drop = D.build_exclusions(windows, KC.plan_pending_refs())
    drop_runs = set(drop["live_run_ids"])
    by_run = {r["run_id"]: r for r in D.live_rows().values()}
    H = np.load(V.CLEAN / "feat" / "house_live_pos.npy", mmap_mode="r")
    rows, per_day = [], Counter()
    for it in KC.read_items():
        if it["set"] != "live_pos" or it["day"] < CUT or it["ref"] in drop_runs:
            continue
        r = by_run.get(it["ref"])
        if r is None or D.live_class(r) != "true":
            continue
        a0, b0 = it["rows"]
        x = np.asarray(H[a0:b0], np.float16)[list(it["score_rows"])]
        if len(x):
            rows.append(x[np.resize(np.arange(len(x)), E.PER_CALL)])
            per_day[it["day"]] += 1
    HELD_CALLS.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(HELD_CALLS.parent, 0o700)
    np.save(HELD_CALLS, np.concatenate(rows))
    os.chmod(HELD_CALLS, 0o600)
    summ = {"cut": CUT, "calls": sum(per_day.values()), "per_day": dict(sorted(per_day.items()))}
    (HELD_CALLS.parent / "summary.json").write_text(json.dumps(summ, indent=1))
    print(json.dumps(summ))


def verdict(rec, c5):
    """Each challenger arm (every arm but A) against A, same rule."""
    med = {k: statistics.median(rec[k].values()) for k in ARMS if rec.get(k)}
    c5m = {k: statistics.median(c5[k].values()) for k in ARMS if c5.get(k)}
    if set(med) != set(ARMS):
        return med, c5m, None, "incomplete: every arm needed"
    deltas, why = {}, []
    for k in ARMS[1:]:
        d = round(med[k] - med["A"], 2)
        dc = round(c5m[k] - c5m["A"], 2)
        deltas[k] = d
        if d >= RULE_POINTS and dc >= -C5_GUARD:
            why.append(f"{k} beats A by {d} points of held-out real-call recall (>= {RULE_POINTS:g}) and C5 clean "
                       f"moves {dc:+} (guard -{C5_GUARD:g}): {k} helps")
        else:
            why.append((f"{k} - A = {d:+} points (needs >= {RULE_POINTS:g})" if d < RULE_POINTS
                        else f"{k}: C5 clean {dc:+} breaks the -{C5_GUARD:g} guard") + f": {k} does not help")
    return med, c5m, (deltas if len(deltas) > 1 else next(iter(deltas.values()))), "; ".join(why)


def cmd_eval(a):
    global ARMS
    import v6_room as R
    ARMS = tuple(a.arms)
    if a.p3:
        E.HELDOUT = {"heldout_pos": Path(a.p3) / "pos_heldout.npy", "heldout_near": Path(a.p3) / "near_heldout.npy"}
    import v6_seq_eval as SE
    ref = json.loads((KH / "v7/e1/room_ref.json").read_text())
    rm = ref["models"][E.REF[0]]
    ref_rate = rm["per_hour"]
    pieces = E.room_pieces()
    iv, _ = E.room_intervals()
    orig = E.live_recall
    E.live_recall = lambda p, t: orig(p, t, 0, E.PER_CALL)       # held-out set: clean calls only, 150 rows each
    live = np.load(HELD_CALLS)
    held = {k: np.load(p) for k, p in E.HELDOUT.items() if p.exists()}
    c5 = {lab: np.load(KH / f) for lab, f in E.C5_SETS}
    out = {"reference": {"model": rm["path"], "threshold": rm["threshold"], "fires": rm["fires"],
                         "hours": ref["hours"], "per_hour": ref_rate}, "cut": CUT, "runs": {}}
    out["reference"].update(E.score_head(R.Head(E.REF[1]), rm["threshold"], live, held, c5, SE))
    for d in sorted(Path(a.runs).iterdir()):
        if not (d / "kivi.onnx").exists() or d.name[:1] not in ARMS:
            continue
        h = R.Head(d / "kivi.onnx")
        grid, fires, hours = E.room_eval(h, pieces, iv)
        t = E.match_threshold(grid, fires, hours, ref_rate)
        k = int(fires[list(grid).index(t)])
        r = {"arm": d.name[:1], "seed": int(d.name[1:]), "threshold": t, "fires": k,
             "matched": bool(k / hours <= ref_rate + 1e-12), "hours": round(hours, 3)}
        r.update(E.score_head(h, t, live, held, c5, SE))
        t1 = E.match_threshold(grid, fires, hours, E.PER_DAY_FIRES / 24)
        r["at_1_per_day"] = {"threshold": t1, **E.score_head(h, t1, live, held, {}, SE)}
        out["runs"][d.name] = r
        print(json.dumps({d.name: r}), flush=True)
    rec, c5c = {}, {}
    for r in out["runs"].values():
        rec.setdefault(r["arm"], {})[r["seed"]] = r["live_row_recall"]
        c5c.setdefault(r["arm"], {})[r["seed"]] = r["c5_clean"]
    med, c5m, d, why = verdict(rec, c5c)
    out["verdict"] = {"medians": med, "c5_clean_medians": c5m, "delta": d, "reason": why}
    Path(a.out).write_text(json.dumps(out, indent=1))
    os.chmod(a.out, 0o600)
    Path(a.md).write_text(markdown(out))
    print(why)


def markdown(out):
    ref = out["reference"]
    cols = ["threshold", "fires", "live_row_recall", "live_calls_caught", "live_calls_clean", "heldout_pos",
            "heldout_near", "c5_clean", "c5_tv10", "c5_quiet"]
    lines = [f"Held-out real calls: trusted live calls of days >= {out['cut']}. t*: v6.5's room rate ({ref['fires']} "
             f"fires in {ref['hours']} h) on 2026-11-20 and -24.", "",
             "| run | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 1),
             "| v6.5 (context only: trained on these calls) | " + " | ".join(str(ref.get(c, "")) for c in cols) + " |"]
    for n, r in sorted(out["runs"].items(), key=lambda kv: (ARMS.index(kv[1]["arm"]), kv[1]["seed"])):
        lines.append(f"| {n} | " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    lines += ["", "Context only, at 1 room fire per 24 h: " + "; ".join(
        f"{n} t {r['at_1_per_day']['threshold']:.7g} live {r['at_1_per_day']['live_row_recall']} "
        f"calls {r['at_1_per_day']['live_calls_caught']}" for n, r in sorted(out["runs"].items())) + "."]
    v = out["verdict"]
    lines += ["", f"Medians: real-call row recall {v['medians']}; C5 clean {v['c5_clean_medians']}.", "",
              f"**Verdict (rule of section 10 \"E1b\", applied mechanically): {v['reason']}.**", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    sub.add_parser("heldout")
    s = sub.add_parser("eval")
    s.add_argument("--runs", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--arms", default="AM", help="arm letters, A first (the baseline); default AM")
    s.add_argument("--p3", help="feature dir of the held-out synthetic sets (default v7/p3/feat)")
    s.add_argument("--md", required=True)
    a = ap.parse_args()
    {"build": cmd_build, "heldout": cmd_heldout, "eval": cmd_eval}[a.cmd](a)


if __name__ == "__main__":
    main()
