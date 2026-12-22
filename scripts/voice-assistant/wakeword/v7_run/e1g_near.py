"""E1g: v7 near-misses that v6.5 already rejects, and the K vs H vs A test (v7 plan section 10 "E1g").

  e1g_near.py filter --out v7/p3g/feat       keep whole confusers with < 1 % of rows above v6.5's threshold, then drop
                                             the few kept rows still above it (v7/p3 is not changed)
  e1g_near.py stats --eval e1g.json --runs DIR --kept v7/p3g/feat/kept.json
Synthetic clips and counts only. Paths are relative to $KH (default ~/kivi-models/data).
"""
import argparse
import csv
import json
import os
import statistics as st
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import v6_room as R  # noqa: E402
from e1f_stats import FRESH, boot_ci, perm_p  # noqa: E402

KH = Path(os.environ.get("KH", Path.home() / "kivi-models/data"))
V65, T65 = "releases/v6-p5-oye-kivi-2026-12-15/model/oye_kivi_ctx5_uncalibrated.onnx", 0.9895
MAX_PASS = 0.01


def variants(man, seed, feats):
    """Confuser of every feature row: the manifest shuffled with the augmenter's seed, checked against .files.txt."""
    var = {r["file"]: r["variant"] for r in csv.DictReader(open(KH / f"v7/p3/manifests/{man}.manifest.csv"))}
    files = list(var)
    np.random.default_rng(seed).shuffle(files)
    if [os.path.basename(f) for f in files] != (KH / f"v7/p3/feat/{feats}.npy.files.txt").read_text().split("\n")[:-1]:
        sys.exit(f"{feats}: row order does not match the manifest")
    return [var[f] for f in files]


def cmd_filter(a):
    v = np.array(variants("near", 614, "near_train_r1") + variants("near", 616, "near_train_r2"))
    x = np.load(KH / "v7/p3/feat/near_train.npy")
    assert len(x) == len(v)
    hot = R.Head(KH / V65)(x) > T65
    rate = {k: float(hot[v == k].mean()) for k in sorted(set(v))}
    kept = [k for k in rate if rate[k] < MAX_PASS]
    m = np.isin(v, kept) & ~hot
    out = KH / a.out
    out.mkdir(parents=True, exist_ok=True)
    np.save(out / "near_safe.npy", x[m])
    os.chmod(out / "near_safe.npy", 0o600)
    info = {"rows_in": len(x), "rows_kept": int(m.sum()), "kept": kept,
            "dropped": {k: round(100 * r, 1) for k, r in rate.items() if k not in kept},
            "rows_dropped_in_kept": int((np.isin(v, kept) & hot).sum()), "rows_per_kept": dict(Counter(v[m].tolist()))}
    (out / "kept.json").write_text(json.dumps(info, indent=1, ensure_ascii=False))
    print({k: info[k] for k in ("rows_in", "rows_kept", "dropped", "rows_dropped_in_kept")})


def cmd_stats(a):
    ev = json.loads((KH / a.eval).read_text())["runs"]
    kept = set(json.loads((KH / a.kept).read_text())["kept"])
    v = np.array(variants("near_heldout", 612, "near_heldout"))
    x, safe = np.load(KH / "v7/p3/feat/near_heldout.npy"), np.isin(v, list(kept))
    piper = np.load(KH / "v6/feat/near_test.npy")
    rec = {}
    for n, r in ev.items():
        if r["seed"] not in FRESH:
            continue
        h = R.Head(KH / a.runs / n / "kivi.onnx")
        s, p = h(x), h(piper)
        d = {}
        for lab, q in (("1 fire per 24 h", r["at_1_per_day"]), ("0 fires", r)):
            t = q["threshold"]
            d.update({f"real-call recall, {lab}": q["live_row_recall"], f"calls caught of 52, {lab}": q["live_calls_caught"],
                      f"v7 near-misses passed, {lab}": 100 * float((s > t).mean()),
                      f"- kept confusers, {lab}": 100 * float((s[safe] > t).mean()),
                      f"- dropped confusers, {lab}": 100 * float((s[~safe] > t).mean()),
                      f"Piper near-misses passed, {lab}": 100 * float((p > t).mean())})
        d["C5 clean, 0 fires"] = r["c5_clean"]
        rec.setdefault(r["arm"], {})[r["seed"]] = d
    for k in "AHK":
        assert set(rec.get(k, {})) == set(FRESH), f"missing runs in {k}"
    print("Seeds 5-13, medians; mean differences with 95 % CI and exact one-sided p (recall, calls, C5: K higher; "
          "near-misses: K lower).\n\n| metric | A | H | K | K - H | p | K - A | p |\n|" + "---|" * 8)
    for m in rec["A"][5]:
        c = {k: [rec[k][s][m] for s in FRESH] for k in "AHK"}
        lower, cells = "miss" in m or "confusers" in m, []
        for b in "HA":
            lo, hi = boot_ci(c[b], c["K"])
            p = perm_p(c["K"], c[b]) if lower else perm_p(c[b], c["K"])
            cells += [f"{st.mean(c['K']) - st.mean(c[b]):+.2f} ({lo:+.2f} to {hi:+.2f})", f"{p:.4f}" if p >= 1e-4 else "< 0.0001"]
        print(f"| {m} | " + " | ".join(f"{st.median(c[k]):.2f}" for k in "AHK") + " | " + " | ".join(cells) + " |")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("filter")
    f.add_argument("--out", required=True)
    s = sub.add_parser("stats")
    for o in ("--eval", "--runs", "--kept"):
        s.add_argument(o, required=True)
    a = ap.parse_args()
    {"filter": cmd_filter, "stats": cmd_stats}[a.cmd](a)


if __name__ == "__main__":
    main()
