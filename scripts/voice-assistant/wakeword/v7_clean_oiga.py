#!/usr/bin/env python3
"""Kivi v7: drop the "oiga Kivi" positives from the v7 P3 features (owner 2026-12-21: the wake word is "oye Kivi"
only; "oiga Kivi" came in as a positive variant from v4_gen.py and the v7 plan without the owner's decision).

No audio is read or re-rendered: rows are mapped back to their clips and filtered.
  - pos_train_r1/_r2 (augment_set `simple`): row order = the kept list shuffled by numpy default_rng(seed) (613 / 615),
    checked against the stored basenames before anything is written;
  - pos_heldout: the pos_heldout manifest after the same --max-dur 1.5 filter, shuffled with seed 611, checked the same;
  - ctxp_syn_pos / ctxp_syn_negpart: windows of an "oiga Kivi" sentence (by .sources.txt) are dropped.
Near negatives and ctx negatives are linked unchanged. Output: v7/p3c/feat (same file names as v7/p3/feat).

    v7_clean_oiga.py [--variant "oiga Kivi"]
"""
import argparse
import csv
import json
import os
from pathlib import Path

import numpy as np

KH = Path(os.environ.get("KH", Path.home() / "kivi-models/data"))
SRC = KH / "v7/p3/feat"
MAN = KH / "v7/p3/manifests"
OUT = KH / "v7/p3c/feat"
UNCHANGED = ("near_train.npy", "near_heldout.npy", "ctxn_syn_conf.npy")


def variants(*names):
    v = {}
    for n in names:
        for r in csv.DictReader(open(MAN / f"{n}.manifest.csv", encoding="utf-8")):
            v[r["file"]] = (r["variant"], float(r["duration_s"]))
    return v


def shuffled(files, seed, check):
    files = list(files)
    np.random.default_rng(seed).shuffle(files)
    got = [x.strip() for x in open(check) if x.strip()]
    if len(got) != len(files) or any(os.path.basename(a) != b for a, b in zip(files, got)):
        raise SystemExit(f"row order of {check} does not reproduce: stop, nothing written for it")
    return files


def save(name, x, rows_kept, rows_all, summ):
    np.save(OUT / name, x)
    os.chmod(OUT / name, 0o600)
    summ[name] = {"rows": rows_all, "kept": rows_kept, "dropped": rows_all - rows_kept}
    print(name, summ[name], flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variant", action="append", default=None, help="positive variant to drop (default oiga Kivi)")
    a = ap.parse_args()
    bad = set(a.variant or ["oiga Kivi"])
    OUT.mkdir(parents=True, exist_ok=True)
    os.chmod(OUT.parent, 0o700)
    os.chmod(OUT, 0o700)
    summ = {"drop_variants": sorted(bad)}
    v = variants("pos", "pos_heldout", "ctx_pos")

    kept = [x.strip() for x in open(SRC / "pos_train_r1.kept.txt") if x.strip()]
    parts = []
    for r, seed in (("r1", 613), ("r2", 615)):
        files = shuffled(kept, seed, SRC / f"pos_train_{r}.npy.files.txt")
        m = np.array([v[f][0] not in bad for f in files])
        x = np.load(SRC / f"pos_train_{r}.npy", mmap_mode="r")
        assert len(x) == len(m)
        parts.append(np.asarray(x[m]))
    save("pos_train.npy", np.concatenate(parts), sum(len(p) for p in parts), 2 * len(kept), summ)

    ho = [r["file"] for r in csv.DictReader(open(MAN / "pos_heldout.manifest.csv", encoding="utf-8"))
          if float(r["duration_s"]) <= 1.5]
    files = shuffled(ho, 611, SRC / "pos_heldout.npy.files.txt")
    m = np.array([v[f][0] not in bad for f in files])
    x = np.load(SRC / "pos_heldout.npy", mmap_mode="r")
    assert len(x) == len(m)
    save("pos_heldout.npy", np.asarray(x[m]), int(m.sum()), len(m), summ)

    for name in ("ctxp_syn_pos.npy", "ctxp_syn_negpart.npy"):
        src = [s.strip() for s in open(SRC / f"{name}.sources.txt") if s.strip()]
        m = np.array([v[s][0] not in bad for s in src])
        x = np.load(SRC / name, mmap_mode="r")
        assert len(x) == len(m)
        save(name, np.asarray(x[m]), int(m.sum()), len(m), summ)

    for name in UNCHANGED:
        dst = OUT / name
        if not dst.exists():
            dst.symlink_to(SRC / name)
    (OUT / "summary.json").write_text(json.dumps(summ, indent=1))
    os.chmod(OUT / "summary.json", 0o600)


if __name__ == "__main__":
    main()
