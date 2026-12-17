#!/usr/bin/env python3
"""Kivi v6.5 arm, seed and threshold, by the rule pre-registered in kivi-models docs/plan/2026-12-15-v6p5-plan.md
(written before training). Reads only: the synthetic validation and C5 sets, the room audio and live clips of the
selection days 2026-11-20 and -24 (left out of the `sel` training data) and the window tables. Counts only.

Reference = the live model v6.4 (`oye_kivi_ctx4`, raw 0.983), in the same replay.
1. Tries per run: the highest raw value t on the grid 0.9000, 0.9005, ..., 0.9995 with R(t) >= R_ref (mean accept rate on
   `v6/feat/pos_test.npy` and `v6p1/feat/ctxp_syn_pos_val.npy`), then with R >= R_ref - 1, - 2, - 3 points.
2. Must-hold at a try, all of:
   (a) C5: accept rate of the held-out-voice positives (clean, TV 10 dB, quiet) within 5 points of v6.4's, each;
   (b) calls on the selection days (trusted true live clips caught + owner-labelled attempt windows detected on the room
       replay) >= v6.4's count - 1. v6.4 was live on both days, so its live recall is 100 % by construction (K-002):
       the one-call margin keeps the rule passable (review 2026-12-15, finding G2).
3. False fires at a try: TFLite detections at the server grid (`v6_replay.py`, 2 s refractory) of both whole days minus
   those within 3 s of an owner-labelled attempt, plus the trusted false live clips of the days on which the model crosses
   anywhere in tail + request audio. Per TV and in total.
4. Choice. Arm: the lowest median over its seeds of the seed's best eligible total (a seed without an eligible try counts
   as v6.4's total + 1); tie: A. Inside the arm, among all eligible (seed, try): fewest total fires; tie: fewest c3-b;
   tie: the lowest try (a higher threshold must buy strictly fewer fires); tie: fewest decoy clips fired; tie: lower
   accept rate on `v6/feat/near_test.npy`; tie: lower seed. No eligible try anywhere: no v6.5.
5. Final threshold (for the retrain of the chosen arm and seed on every day, `v6p5_train.sh final`): `--final RUN_DIR`
   prints the highest grid t at which the final model's R is >= the chosen run's R at its threshold (R-matched transfer).

    v6p5_select.py --runs v6p5/runs --out v6p5/selection.json
    v6p5_select.py --final v6p5/final/A2 --out v6p5/selection.json     # adds "final" to the selection file
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

import kivi_real_common as C  # noqa: E402
import v6p4_select as S4  # noqa: E402

KH = C.kivi_home()
HERE = Path(__file__).resolve().parent
GRID = S4.GRID
ARMS = ("A", "B")
REF = ("releases/v6-p4-oye-kivi-2026-11-16/model/oye_kivi_ctx4_uncalibrated", 0.983)     # v6.4, live
REF_NAME = "v6.4"
SEL_DAYS = ("2026-11-20", "2026-11-24")
R_SETS, NEAR, C5_SETS, DECOY = S4.R_SETS, S4.NEAR, S4.C5_SETS, S4.DECOY
C5_POINTS, MATCH_S, SLACKS = S4.C5_POINTS, S4.MATCH_S, S4.SLACKS
CALL_MARGIN = 1


def replay(specs, out, jobs):
    """v6_replay.py on the selection days' room audio at the server grid; {name: [(device, epoch)]} of detections."""
    if not Path(out).exists():
        cmd = [sys.executable, str(HERE / "v6_replay.py"), "--dataset-root", str(KH / "datasets/real"),
               "--src", "negatives-daily:*", "--local-date", ",".join(SEL_DAYS), "--bracket", "mid", "--require-grid",
               "--jobs", str(jobs), "--out", str(out)] + [f"--model={n}={f}:{t}" for n, (f, t) in specs.items()]
        subprocess.run(cmd, check=True)
        os.chmod(out, 0o600)
    res = json.loads(Path(out).read_text())
    dets = {n: [] for n in specs}
    for pc in res["pieces_detail"]:
        for n, ts in pc.get("times", {}).items():
            dets[n] += [(pc["device"], pc["start"] + x) for x in ts]
    return dets, res


def live_scores(specs):
    """Per model: crossed false clips and caught true clips (trusted labels) of the selection days, per TV
    (v6p4_select.live_scores over both days)."""
    import eval_stream as E
    import kivi_fair_fa as F
    import kivi_live_wakes as L
    F.MODELS = {n: (f, t, "") for n, (f, t) in specs.items()}
    feats, models = E.load_models([f"{n}={f}" for n, (f, _) in specs.items()])
    false = {n: {"c3-a": 0, "c3-b": 0} for n in specs}
    true = {n: {"c3-a": 0, "c3-b": 0} for n in specs}
    total = {"false": {"c3-a": 0, "c3-b": 0}, "true": {"c3-a": 0, "c3-b": 0}}
    for r in L.read_table(F.ROOT / "live" / "live_wakes.csv"):
        if F.madrid(L.detection_epoch(r))[0] not in SEL_DAYS:
            continue
        cls = F.live_class(r)
        if cls not in ("false", "true"):
            continue
        d = F.ROOT / "live" / r["device"] / r["utc"]
        tail = C.read_pcm16(d / "wake_tail.wav")
        stt = C.read_pcm16(d / "stt.wav") if (d / "stt.wav").exists() else np.zeros(0, np.int16)
        sc = F.score_clip(feats, models, tail, stt, E.wake_samples(r["wake_len"] or 0))
        total[cls][r["device"]] += 1
        for n, (first, _pk, hit) in sc.items():
            if cls == "false":
                false[n][r["device"]] += int(first is not None)
            else:
                true[n][r["device"]] += int(hit)
    return false, true, total


def r_at(head, t):
    return float(np.mean([(head(np.load(KH / f)) > t).mean() for f in R_SETS]))


def cmd_final(a):
    import v6_room as R
    res = json.loads(Path(a.out).read_text())
    ch = res.get("chosen")
    assert ch, "no chosen run in the selection file"
    h = R.Head(KH / a.final / "kivi.onnx")
    rc = S4.r_curve(h, R_SETS)
    target = ch["R"] / 100.0
    k = np.flatnonzero(rc >= target - 1e-12)
    t = float(GRID[k.max()]) if len(k) else float(GRID[0])
    res["final"] = {"run": a.final, "threshold": t, "R": round(100 * float(rc[list(GRID).index(t)]), 2),
                    "R_target": ch["R"], "c5": {lab: round(100 * v, 2) for lab, v in S4.c5_rates(h, t).items()}}
    Path(a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res["final"], indent=1))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", help="directory holding the runs A2 .. B4")
    ap.add_argument("--final", help="final run dir (relative to KIVI_HOME): R-matched threshold transfer")
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=7)
    a = ap.parse_args()
    if a.final:
        return cmd_final(a)
    import v6_room as R
    import v6_seq_eval as SE
    import kivi_clean as KC
    import kivi_fair_fa as F
    runs = {}
    for d in sorted((KH / a.runs).iterdir()):
        if d.is_dir() and (d / "oye_kivi_uncalibrated.tflite").exists() and d.name[:1] in ARMS:
            runs[d.name] = d
    ref_h = R.Head(KH / (REF[0] + ".onnx"))
    r_ref = r_at(ref_h, REF[1])
    c5_ref = S4.c5_rates(ref_h, REF[1])
    near = np.load(KH / NEAR)
    dz = np.load(KH / DECOY)
    res = {"rule": "docs/plan/2026-12-15-v6p5-plan.md section 4", "selection_days": SEL_DAYS,
           "R_ref": round(100 * r_ref, 2), "c5_ref": {k: round(100 * v, 2) for k, v in c5_ref.items()}, "runs": {}}
    tries = {}
    for n, d in runs.items():
        h = R.Head(d / "kivi.onnx")
        rc = S4.r_curve(h, R_SETS)
        tt = []
        for drop in SLACKS:
            k = np.flatnonzero(rc >= r_ref - drop - 1e-12)
            if len(k) and float(GRID[k.max()]) not in tt:
                tt.append(float(GRID[k.max()]))
        tries[n] = tt
        mx = {lab: SE.clip_max(h, np.load(KH / f)) for lab, f in C5_SETS}
        mxd = SE.clip_max(h, dz)
        info = {"tries": tt, "per_try": {}}
        for t in tt:
            info["per_try"][f"{t:.4f}"] = {
                "R": round(100 * float(rc[list(GRID).index(t)]), 2),
                "c5": {lab: round(100 * float((m > t).mean()), 2) for lab, m in mx.items()},
                "c5_ok": all(float((m > t).mean()) >= c5_ref[lab] - C5_POINTS for lab, m in mx.items()),
                "decoy_fired": int((mxd > t).sum()), "near_test": round(100 * float((h(near) > t).mean()), 3)}
        res["runs"][n] = info
    specs = {REF_NAME: (str(KH / (REF[0] + ".tflite")), REF[1])}
    for n, tt in tries.items():
        for t in tt:
            specs[f"{n}@{t:.4f}"] = (str(runs[n] / "oye_kivi_uncalibrated.tflite"), t)
    dets, rep = replay(specs, Path(a.out).with_name("sel_replay_1120_1124.json"), a.jobs)
    res["replay_hours"] = round(sum(sum(pc.get("hours_by_date", {}).values()) for pc in rep["pieces_detail"]), 1)
    res["replay_pieces"] = len(rep["pieces_detail"])
    lfalse, ltrue, ltotal = live_scores(specs)
    res["live_clips_selection_days"] = ltotal
    attempts = [{"device": w["device"], "t": w["t"], "label": "attempt"} for w in KC.window_rows()
                if w["label"] == "attempt" and w["source"] in KC.OWNER and KC.madrid(w["t"])[0] in SEL_DAYS]
    res["owner_attempt_windows_selection_days"] = len(attempts)

    def count(name):
        kept = [(d, t) for d, t in dets[name] if F.window_class(attempts, d, t)[0] != "attempt"]
        c = {"c3-b": sum(d == "c3-b" for d, _ in kept) + lfalse[name]["c3-b"],
             "c3-a": sum(d == "c3-a" for d, _ in kept) + lfalse[name]["c3-a"],
             "room": len(kept), "live_false": lfalse[name]}
        c["total"] = c["c3-a"] + c["c3-b"]
        caught_att = sum(any(d == x["device"] and abs(t - x["t"]) <= MATCH_S for d, t in dets[name]) for x in attempts)
        c["calls"] = sum(ltrue[name].values()) + caught_att
        c["calls_detail"] = {"live_true": ltrue[name], "attempt_windows": caught_att}
        return c

    ref = count(REF_NAME)
    res[f"{REF_NAME}_selection_days"] = ref
    for n, tt in tries.items():
        for t in tt:
            pt = res["runs"][n]["per_try"][f"{t:.4f}"]
            c = pt["selection_days"] = count(f"{n}@{t:.4f}")
            pt["calls_ok"] = c["calls"] >= ref["calls"] - CALL_MARGIN
            pt["eligible"] = bool(pt["c5_ok"] and pt["calls_ok"])

    def key(nt):
        n, t = nt
        pt = res["runs"][n]["per_try"][f"{t:.4f}"]
        c = pt["selection_days"]
        return (c["total"], c["c3-b"], tries[n].index(t), pt["decoy_fired"], pt["near_test"], int(n[1:]))

    elig = {n: [(n, t) for t in tt if res["runs"][n]["per_try"][f"{t:.4f}"]["eligible"]] for n, tt in tries.items()}
    arm_score = {}
    for arm in ARMS:
        seeds = [n for n in runs if n[0] == arm]
        best = [res["runs"][n]["per_try"][f"{min(elig[n], key=key)[1]:.4f}"]["selection_days"]["total"]
                if elig[n] else ref["total"] + 1 for n in seeds]
        if seeds:
            arm_score[arm] = {"median_best_total": statistics.median(best), "per_seed": dict(zip(seeds, best)),
                              "eligible_seeds": sum(bool(elig[n]) for n in seeds)}
    res["arms"] = arm_score
    res["chosen"] = None
    cands = [arm for arm in ARMS if arm in arm_score and arm_score[arm]["eligible_seeds"]]
    if cands:
        arm = min(cands, key=lambda x: (arm_score[x]["median_best_total"], ARMS.index(x)))
        n, t = min([nt for nn in runs if nn[0] == arm for nt in elig[nn]], key=key)
        pt = res["runs"][n]["per_try"][f"{t:.4f}"]
        res["chosen"] = {"arm": arm, "run": n, "seed": int(n[1:]), "threshold": t, "R": pt["R"],
                         "selection_days": pt["selection_days"], "reference": ref}
    Path(a.out).write_text(json.dumps(res, indent=1))
    os.chmod(a.out, 0o600)
    print(json.dumps({k: res[k] for k in ("R_ref", "arms", "chosen", f"{REF_NAME}_selection_days")}, indent=1))


if __name__ == "__main__":
    main()
