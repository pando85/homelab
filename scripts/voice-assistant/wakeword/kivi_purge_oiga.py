#!/usr/bin/env python3
"""Delete every "oiga Kivi" positive from disk (owner 2026-12-21: the wake word is "oye Kivi" only).

Synthetic data only (v7 cloned-TTS clips and the old v4 Piper clips); no household audio is touched.
  - v7/gen: the wav of every row whose variant / target is "oiga Kivi", and those rows in every manifest, drops list,
    plan, post / render / report jsonl;
  - v7/p3: manifests, the ctx cut tables, and the feature rows (pos_train_r1/_r2/pos_train, pos_heldout, ctxp_syn_*
    with their files / sources / kept / levels lists; row order reproduced from the shuffle seeds as
    v7_clean_oiga.py does, checked before writing). v7/p3c then holds links to the cleaned v7/p3 files;
  - v4/clips: the wav of every positive whose phonemes start with "oɪɣa" (about 10 %), and those manifest rows;
  - v4/feat: pos_train / pos_test rows (+ files, levels) and the eval_pos_*.npz clips of those wavs.
Near negatives that say "oiga" or "oiga mira" without "Kivi" stay (they teach "not the wake word").
Dry run by default; --apply deletes and rewrites, and writes $KH/purge_oiga.<date>.json (counts and file names).

    kivi_purge_oiga.py [--apply]
"""
import argparse
import csv
import datetime
import json
import os
from pathlib import Path

import numpy as np

KH = Path(os.environ.get("KH", Path.home() / "kivi-models/data"))
csv.field_size_limit(1 << 30)


def is_oiga(d):
    for k in ("variant", "target"):
        v = str(d.get(k) or "").lower()
        if "oiga" in v and "kivi" in v:
            return True
    if "variant" in d or "target" in d:
        return False
    return "oɪɣa" in str(d.get("phonemes") or "")          # v4 rows: text is always "oye kivi"


def write_atomic(path, text_or_writer):
    tmp = path.with_name(path.name + ".purge.tmp")
    if callable(text_or_writer):
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            text_or_writer(f)
    else:
        tmp.write_text(text_or_writer, encoding="utf-8")
    os.chmod(tmp, path.stat().st_mode & 0o777)
    os.replace(tmp, path)


def save_npy(path, x):
    tmp = path.with_name(path.name + ".purge.tmp.npy")
    np.save(tmp, x)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Purge:
    def __init__(self, apply):
        self.apply = apply
        self.wavs = set()              # absolute paths
        self.rel7 = set()              # "engine/set/file.wav" relative to v7/gen
        self.v4n = {}                  # split -> set of basenames
        self.log = {"files_rewritten": {}, "features": {}}

    # ---- tables -------------------------------------------------------------------------------------------------
    def csv_table(self, path, wav_dirs=()):
        rows = list(csv.DictReader(open(path, encoding="utf-8")))
        if not rows:
            return
        bad = [r for r in rows if is_oiga(r)]
        if not bad:
            return
        for r in bad:
            f = r.get("file")
            if not f:
                continue
            for d in wav_dirs:
                p = d / f
                if p.exists():
                    self.wavs.add(p)
                    if "v7/gen" in str(p):
                        self.rel7.add(str(p.relative_to(KH / "v7/gen")))
                    break
        self.log["files_rewritten"][str(path.relative_to(KH))] = len(bad)
        if self.apply:
            keep = [r for r in rows if not is_oiga(r)]
            fields = list(rows[0])

            def w(f):
                wr = csv.DictWriter(f, fieldnames=fields)
                wr.writeheader()
                wr.writerows(keep)
            write_atomic(path, w)
        return bad

    def jsonl_table(self, path, drop=None):
        lines = open(path, encoding="utf-8").read().splitlines()
        keep, n = [], 0
        for ln in lines:
            try:
                d = json.loads(ln)
            except ValueError:
                keep.append(ln)
                continue
            if (isinstance(d, dict) and is_oiga(d)) or (drop and drop(d)):
                n += 1
            else:
                keep.append(ln)
        if n:
            self.log["files_rewritten"][str(path.relative_to(KH))] = n
            if self.apply:
                write_atomic(path, "\n".join(keep) + ("\n" if keep else ""))

    # ---- v7 -----------------------------------------------------------------------------------------------------
    def v7_tables(self):
        g = KH / "v7/gen"
        for m in sorted(g.rglob("*.csv")):
            if ".manifest" in m.name:
                shard = m.parent / m.name.split(".manifest")[0]
                self.csv_table(m, (shard, m.parent, g))
            elif m.name.endswith(".drops.csv"):
                self.csv_table(m)
        for m in sorted((KH / "v7/p3/manifests").glob("*.csv")):
            self.csv_table(m, (g,))

    def v7_jsonl(self):
        for p in sorted((KH / "v7/gen").rglob("*.jsonl")):
            self.jsonl_table(p)
        for p in sorted((KH / "v7/p3/cuts").glob("*.jsonl")):
            self.jsonl_table(p, drop=lambda d: d.get("id") in self.rel7)

    def v7_features(self, variants, ho):
        F = KH / "v7/p3/feat"
        bad = lambda f: variants.get(f) == "oiga Kivi"     # noqa: E731
        kept = [x.strip() for x in open(F / "pos_train_r1.kept.txt") if x.strip()]
        parts = []
        for r, seed in (("r1", 613), ("r2", 615)):
            files = list(kept)
            np.random.default_rng(seed).shuffle(files)
            got = [x.strip() for x in open(F / f"pos_train_{r}.npy.files.txt") if x.strip()]
            if len(got) != len(files) or any(os.path.basename(a) != b for a, b in zip(files, got)):
                if all(not bad(f) for f in kept):
                    print(f"pos_train_{r}: already clean")
                    return
                raise SystemExit(f"pos_train_{r}: row order does not reproduce; stop")
            m = np.array([not bad(f) for f in files])
            x = np.load(F / f"pos_train_{r}.npy")
            parts.append(x[m])
            self.log["features"][f"v7/p3/feat/pos_train_{r}.npy"] = int((~m).sum())
            if self.apply:
                save_npy(F / f"pos_train_{r}.npy", x[m])
                write_atomic(F / f"pos_train_{r}.npy.files.txt",
                             "\n".join(os.path.basename(f) for f, k in zip(files, m) if k) + "\n")
                lv = F / f"pos_train_{r}.npy.levels.npy"
                if lv.exists():
                    save_npy(lv, np.load(lv)[m])
        if self.apply:
            save_npy(F / "pos_train.npy", np.concatenate(parts))
            write_atomic(F / "pos_train_r1.kept.txt", "\n".join(f for f in kept if not bad(f)) + "\n")
        self._heldout(F, ho, bad, variants)
        for name in ("ctxp_syn_pos.npy", "ctxp_syn_negpart.npy"):
            src = [s.strip() for s in open(F / f"{name}.sources.txt") if s.strip()]
            m = np.array([not bad(s) for s in src])
            self.log["features"][f"v7/p3/feat/{name}"] = int((~m).sum())
            if self.apply and (~m).any():
                save_npy(F / name, np.load(F / name)[m])
                write_atomic(F / f"{name}.sources.txt", "\n".join(s for s, k in zip(src, m) if k) + "\n")
        if self.apply:      # p3c was the filtered copy: now the same as p3
            C = KH / "v7/p3c/feat"
            for name in ("pos_train.npy", "pos_heldout.npy", "ctxp_syn_pos.npy", "ctxp_syn_negpart.npy"):
                a, b = np.load(F / name, mmap_mode="r"), np.load(C / name, mmap_mode="r")
                if a.shape != b.shape or not np.array_equal(a, b):
                    raise SystemExit(f"{name}: cleaned p3 differs from p3c; stop before linking")
                (C / name).unlink()
                (C / name).symlink_to(F / name)

    def _heldout(self, F, ho_before, bad, variants):
        got = [x.strip() for x in open(F / "pos_heldout.npy.files.txt") if x.strip()]
        files = list(ho_before)
        np.random.default_rng(611).shuffle(files)
        if len(files) != len(got) or any(os.path.basename(a) != b for a, b in zip(files, got)):
            raise SystemExit("pos_heldout: row order does not reproduce; stop")
        m = np.array([not bad(f) for f in files])
        self.log["features"]["v7/p3/feat/pos_heldout.npy"] = int((~m).sum())
        if self.apply:
            save_npy(F / "pos_heldout.npy", np.load(F / "pos_heldout.npy")[m])
            write_atomic(F / "pos_heldout.npy.files.txt",
                         "\n".join(os.path.basename(f) for f, k in zip(files, m) if k) + "\n")
            lv = F / "pos_heldout.npy.levels.npy"
            if lv.exists():
                save_npy(lv, np.load(lv)[m])

    # ---- v4 -----------------------------------------------------------------------------------------------------
    def v4(self):
        c = KH / "v4/clips"
        for split in ("positive_train", "positive_test", "eval_pos"):
            names = set()
            for m in (c / f"{split}.manifest.csv", c / f"{split}.manifest.all.csv"):
                if m.exists():
                    for r in (self.csv_table(m, (c / split,)) or []):
                        names.add(r["file"])
            self.v4n[split] = names
        f = KH / "v4/feat"
        for feat, split in (("pos_train", "positive_train"), ("pos_test", "positive_test")):
            files = [x.strip() for x in open(f / f"{feat}.npy.files.txt") if x.strip()]
            m = np.array([x not in self.v4n[split] for x in files])
            self.log["features"][f"v4/feat/{feat}.npy"] = int((~m).sum())
            if self.apply and (~m).any():
                save_npy(f / f"{feat}.npy", np.load(f / f"{feat}.npy")[m])
                save_npy(f / f"{feat}.npy.levels.npy", np.load(f / f"{feat}.npy.levels.npy")[m])
                write_atomic(f / f"{feat}.npy.files.txt", "\n".join(x for x, k in zip(files, m) if k) + "\n")
        for z in sorted(f.glob("eval_pos_*.npz")):
            d = dict(np.load(z, allow_pickle=True))
            keep = np.array([str(n).split("|")[0] not in self.v4n["eval_pos"] for n in d["names"]])
            self.log["features"][f"v4/feat/{z.name}"] = int((~keep).sum())
            if self.apply and (~keep).any():
                ends = np.cumsum(d["lengths"])
                starts = ends - d["lengths"]
                rows = np.concatenate([np.arange(s, e) for s, e, k in zip(starts, ends, keep) if k])
                d["data"], d["names"], d["lengths"] = d["data"][rows], d["names"][keep], d["lengths"][keep]
                tmp = z.with_name(z.name + ".purge.tmp.npz")
                np.savez(tmp, **d)
                os.chmod(tmp, 0o600)
                os.replace(tmp, z)

    def delete_wavs(self):
        for p in sorted(self.wavs):
            if self.apply:
                p.unlink()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    P = Purge(a.apply)
    variants = {}
    for n in ("pos", "pos_heldout", "ctx_pos"):
        for r in csv.DictReader(open(KH / f"v7/p3/manifests/{n}.manifest.csv", encoding="utf-8")):
            variants[r["file"]] = r["variant"]
    ho = [r["file"] for r in csv.DictReader(open(KH / "v7/p3/manifests/pos_heldout.manifest.csv", encoding="utf-8"))
          if float(r["duration_s"]) <= 1.5]
    P.v7_features(variants, ho)     # first, while the manifests still hold the original row order
    P.v7_tables()
    P.v7_jsonl()
    P.v4()
    P.delete_wavs()
    P.log["wavs_deleted" if a.apply else "wavs_to_delete"] = {
        "v7": sum("v7/gen" in str(p) for p in P.wavs), "v4": sum("v4/clips" in str(p) for p in P.wavs),
        "bytes": sum(p.stat().st_size for p in P.wavs if p.exists()) if not a.apply else None}
    print(json.dumps({k: v for k, v in P.log.items() if k != "files_rewritten"}, indent=1))
    print("tables rewritten:", len(P.log["files_rewritten"]), "rows:", sum(P.log["files_rewritten"].values()))
    if a.apply:
        P.log["deleted"] = sorted(str(p.relative_to(KH)) for p in P.wavs)
        out = KH / f"purge_oiga.{datetime.date.today()}.json"
        out.write_text(json.dumps(P.log, indent=1))
        os.chmod(out, 0o600)
        print("log:", out)


if __name__ == "__main__":
    main()
