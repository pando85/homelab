#!/usr/bin/env python3
"""Kivi v7 diagnostics (owner 2026-12-21: "the v7 data is good, we are working badly with it": find out why before any
new training). No training; counts and distances only (K-407: household features are read as cached embeddings, only
aggregate numbers are written, no vector is saved).

1. Scores: which v7 positives does a working head accept? v6.5 (live), E1b arm A (A2-4) and E1c arm N (v7 only,
   N2-4) at each run's t* (v6.5's room rate, from e1c.json), on v7 held-out / train positives grouped by engine, voice
   kind, region, variant, duration and level; Piper positives and the 52 held-out real calls for comparison.
2. Clips: duration, leading / trailing silence and active length of v7 cut clips against the Piper positives, read
   from the synthetic wavs (random 1 500 each).
3. Embeddings: cosine distance of each positive's (16, 96) window to the centroid of the real calls' best windows
   (the row v6.5 scores highest in each held-out call), per group.

    v7_diag.py [--out v7/diag]
"""
import argparse
import csv
import json
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

KH = Path(os.environ.get("KH", Path.home() / "kivi-models/data"))
F7 = KH / "v7/p3/feat"
REF = KH / "releases/v6-p5-oye-kivi-2026-12-15/model/oye_kivi_ctx5_uncalibrated.onnx"
PER_CALL = 150


def pct(x):
    return round(100 * float(np.mean(x)), 2) if len(x) else None


def heads():
    import v6_room as R
    e1c = json.loads((KH / "v7/e1c/e1c.json").read_text())
    hs = {"v65": (R.Head(REF), 0.9895)}
    for n in ("A2", "A3", "A4", "N2", "N3", "N4"):
        hs[n] = (R.Head(KH / "v7/e1c/runs" / n / "kivi.onnx"), e1c["runs"][n]["threshold"])
    return hs


def v7_meta():
    reg = {r["voice_id"]: r["region"] for r in csv.DictReader(open(KH / "v7/refs/voices.csv", encoding="utf-8"))}
    meta = {}
    for man in ("pos", "pos_heldout"):
        for r in csv.DictReader(open(KH / f"v7/p3/manifests/{man}.manifest.csv", encoding="utf-8")):
            meta[r["file"]] = {"engine": r["engine"], "voice_kind": r["voice_kind"], "variant": r["variant"],
                               "region": reg.get(r["speaker_id"], "") or r["voice_kind"],
                               "dur": float(r["duration_s"]), "voice": r["speaker_id"]}
    return meta


def dur_bin(d):
    return "<0.45" if d < 0.45 else "0.45-0.55" if d < 0.55 else "0.55-0.7" if d < 0.7 else ">=0.7"


def lvl_bin(v):
    return "<-30" if v < -30 else "-30..-20" if v < -20 else "-20..-10" if v < -10 else ">=-10"


def grouped(scores, paths, meta, levels=None):
    """scores: {model: (pass bool array, raw score array)} -> {key: {value: {n, model: pass %}}}"""
    keys = {"engine": lambda m, i: m["engine"], "voice_kind": lambda m, i: m["voice_kind"],
            "engine+kind": lambda m, i: f"{m['engine']} {m['voice_kind']}",
            "region (invented)": lambda m, i: m["region"] if m["voice_kind"] == "invented" else None,
            "variant": lambda m, i: m["variant"], "duration_s": lambda m, i: dur_bin(m["dur"])}
    if levels is not None:
        keys["level_db (col 0)"] = lambda m, i: lvl_bin(float(levels[i, 0]))
    out = {}
    for k, fn in keys.items():
        idx = defaultdict(list)
        for i, p in enumerate(paths):
            v = fn(meta[p], i)
            if v is not None:
                idx[v].append(i)
        out[k] = {v: {"n": len(ii), **{mn: pct(s[0][ii]) for mn, s in scores.items()}}
                  for v, ii in sorted(idx.items())}
    return out


def per_voice(scores, paths, meta, model):
    by = defaultdict(list)
    for i, p in enumerate(paths):
        by[meta[p]["voice"]].append(i)
    r = [float(np.mean(scores[model][0][ii])) for ii in by.values() if len(ii) >= 5]
    return {"voices_with_5+_clips": len(r), "share_of_voices_at_0_pct": pct(np.array(r) == 0) if r else None,
            "median_voice_pass_pct": round(100 * statistics.median(r), 2) if r else None,
            "p90_voice_pass_pct": round(100 * float(np.percentile(r, 90)), 2) if r else None}


def clip_stats(paths, n, seed):
    import soundfile as sf
    rng = np.random.default_rng(seed)
    pick = [paths[i] for i in rng.choice(len(paths), min(n, len(paths)), replace=False)]
    res = defaultdict(list)
    for p in pick:
        x, sr = sf.read(p, dtype="float32", always_2d=True)
        x = x[:, 0]
        f = int(0.01 * sr)
        fr = x[: len(x) // f * f].reshape(-1, f)
        db = 20 * np.log10(np.sqrt((fr ** 2).mean(1)) + 1e-9)
        act = np.where(db > db.max() - 30)[0]
        res["duration_s"].append(len(x) / sr)
        res["lead_silence_ms"].append(10 * act[0] if len(act) else 0)
        res["trail_silence_ms"].append(10 * (len(db) - 1 - act[-1]) if len(act) else 0)
        res["active_s"].append(0.01 * (act[-1] - act[0] + 1) if len(act) else 0)
        res["peak_dbfs"].append(float(20 * np.log10(np.abs(x).max() + 1e-9)))
    return {k: {"p10": round(float(np.percentile(v, 10)), 3), "median": round(float(np.median(v)), 3),
                "p90": round(float(np.percentile(v, 90)), 3)} for k, v in res.items()} | {"n": len(pick)}


def cos_dist(x, c):
    x = x.reshape(len(x), -1).astype(np.float32)
    return 1 - (x @ c) / (np.linalg.norm(x, axis=1) * np.linalg.norm(c) + 1e-9)


def q(v):
    return {"p10": round(float(np.percentile(v, 10)), 4), "median": round(float(np.median(v)), 4),
            "p90": round(float(np.percentile(v, 90)), 4)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="v7/diag")
    a = ap.parse_args()
    out_dir = KH / a.out
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    meta = v7_meta()
    rp = json.loads((F7 / "row_paths.json").read_text())
    sets = {"v7_heldout": (np.load(F7 / "pos_heldout.npy"), rp["pos_heldout"],
                           np.load(F7 / "pos_heldout.npy.levels.npy")),
            "v7_train_r1": (np.load(F7 / "pos_train_r1.npy"), rp["pos_train_r1"],
                            np.load(F7 / "pos_train_r1.npy.levels.npy"))}
    piper = {"piper_train": np.load(KH / "v6p2/feat/pos_train.npy"), "piper_test": np.load(KH / "v6/feat/pos_test.npy")}
    live = np.load(KH / "v7/e1b/heldout/pos_calls.npy")
    calls = live.reshape(-1, PER_CALL, *live.shape[1:])
    hs = heads()
    R = {"models": {k: t for k, (_, t) in hs.items()}, "scores": {}, "groups": {}, "per_voice": {}}

    # 1. scores
    raw = {}
    for name, (x, paths, lv) in sets.items():
        raw[name] = {mn: h(x) for mn, (h, t) in hs.items()}
    for name, x in piper.items():
        raw[name] = {mn: h(x) for mn, (h, t) in hs.items()}
    for name in raw:
        R["scores"][name] = {mn: {"pass_pct": pct(s > hs[mn][1]), "median_score": round(float(np.median(s)), 4)}
                             for mn, s in raw[name].items()}
    R["scores"]["real_calls"] = {}
    for mn, (h, t) in hs.items():
        s = h(live).reshape(len(calls), PER_CALL)
        R["scores"]["real_calls"][mn] = {"row_pass_pct": pct(s > t), "calls_caught": int((s.max(1) > t).sum()),
                                         "calls": len(calls), "median_best_row_score": round(float(np.median(s.max(1))), 4)}
    for name, (x, paths, lv) in sets.items():
        sc = {mn: (raw[name][mn] > hs[mn][1], raw[name][mn]) for mn in hs}
        R["groups"][name] = grouped(sc, paths, meta, lv)
        R["per_voice"][name] = {mn: per_voice(sc, paths, meta, mn) for mn in ("v65", "A2", "N2")}

    # 3. embeddings: centroid of the real calls' best windows (by v6.5), kept in memory only
    s65 = hs["v65"][0](live).reshape(len(calls), PER_CALL)
    best = calls[np.arange(len(calls)), s65.argmax(1)]
    c = best.reshape(len(best), -1).astype(np.float32).mean(0)
    emb = {"real_calls_best_window (to own centroid)": q(cos_dist(best, c))}
    for name, x in piper.items():
        emb[name] = q(cos_dist(x, c))
    for name, (x, paths, lv) in sets.items():
        d = cos_dist(x, c)
        emb[name] = q(d)
        by = defaultdict(list)
        for i, p in enumerate(paths):
            by[f"{meta[p]['engine']} {meta[p]['voice_kind']}"].append(i)
        for k, ii in sorted(by.items()):
            emb[f"{name} / {k}"] = q(d[ii])
    R["embedding_cos_dist_to_real_centroid"] = emb
    del c, best

    # 2. clip timing (synthetic wavs only)
    v7_paths = [str(KH / "v7/gen" / p) for p in rp["pos_train_r1"]]
    pman = list(csv.DictReader(open(KH / "vnext/clips/positive_train.manifest.csv", encoding="utf-8")))
    pdir = KH / "vnext/clips/positive_train"
    piper_paths = [str(pdir / r["file"]) for r in pman if (pdir / r["file"]).exists()]
    R["clips"] = {"v7_train": clip_stats(v7_paths, 1500, 1), "piper_train": clip_stats(piper_paths, 1500, 2)}
    by = defaultdict(list)
    for p in rp["pos_train_r1"]:
        by[f"{meta[p]['engine']} {meta[p]['voice_kind']}"].append(str(KH / "v7/gen" / p))
    for k, ps in sorted(by.items()):
        R["clips"][f"v7_train / {k}"] = clip_stats(ps, 400, 3)

    (out_dir / "diag.json").write_text(json.dumps(R, indent=1))
    os.chmod(out_dir / "diag.json", 0o600)
    print(json.dumps({k: R[k] for k in ("scores", "embedding_cos_dist_to_real_centroid")}, indent=1))


if __name__ == "__main__":
    main()
