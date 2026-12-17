#!/usr/bin/env python3
"""Kivi v7 P2: adaptive sharded generation bookkeeping for the unattended runner (`$KH/v7/run/p2run.sh`).

The runner asks `next` for the next shard, makes its plan (`v7_gen.py plan`), renders and post-processes it
(`v7_gen.py gen`, resumable through `<set>.raw/render.jsonl`) and then calls `record`, which counts the shard's
renders and kept clips from disk. Counts only (K-407): nothing here reads audio.

Cells are kind x voice kind x engine (plan section 2, owner decision D7). A cell stops when its kept clips reach the
target or its renders reach CAP_FACTOR x the estimate (target / prior yield; for a cell without a prior yield, the
yield measured on its first shard). Shards are about SHARD items (a whole number of items per voice), each with its
own set name and seed, so no shard repeats another's texts, styles or seeds.

    v7_p2.py next   [--state DIR]        # prints KEY=VALUE lines of the next shard, or DONE=1
    v7_p2.py record --state DIR --set S  # counts renders and kept clips of shard S, writes its done marker
    v7_p2.py status --state DIR --out F  # STATUS file: per cell target, kept, renders, shards, stop reason
    v7_p2.py manifests --state DIR --out-dir D   # P3 inputs: one manifest per set, file = <engine>/<set>/<clip>
"""
import argparse
import csv
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import v7_gen as g  # noqa: E402

SHARD = 2000
MIN_SHARD = 100
CAP_FACTOR = 1.6
SLACK = 1.1
SEED0 = 7100
PREFIX = "p2"

# P1 / P1b kept-clip yields (strict ASR pass) per (voice kind, engine, kind); ctx_neg was never baked (None)
PRIOR = {
    ("corpus", "cb-eses"): {"pos": 0.47, "ctx_pos": 0.32, "near": 0.66},
    ("corpus", "qwen3"): {"pos": 0.33, "ctx_pos": 0.18, "near": 0.66},
    ("blended", "qwen3"): {"pos": 0.31, "ctx_pos": 0.175, "near": 0.705},
    ("invented", "qwen3"): {"pos": 0.155, "ctx_pos": 0.105, "near": 0.70},
}
# kept-clip targets (owner brief 2026-12-15, D7 voice mix); held-out cells come from held-out voices only
TARGETS = {
    "train": {"pos": 20000, "ctx_pos": 10000, "near": 20000, "ctx_neg": 8000},
    "heldout": {"pos": 1000, "near": 1000},
}
MIX_POS = {("corpus", "cb-eses"): 0.2, ("corpus", "qwen3"): 0.2, ("blended", "qwen3"): 0.4, ("invented", "qwen3"): 0.2}
MIX_NEG = {("corpus", "cb-eses"): 1 / 6, ("corpus", "qwen3"): 1 / 6, ("blended", "qwen3"): 1 / 3,
           ("invented", "qwen3"): 1 / 3}


def cells():
    """Every cell in run order: train cells first (pos, ctx_pos, near, ctx_neg), then the held-out ones."""
    out = []
    for split, tg in TARGETS.items():
        for kind, total in tg.items():
            mix = MIX_POS if kind in ("pos", "ctx_pos") else MIX_NEG
            for (vk, eng), share in mix.items():
                name = f"{kind}_{vk}_{eng}" + ("_ho" if split == "heldout" else "")
                out.append({"name": name, "kind": kind, "voice_kind": vk, "engine": eng, "split": split,
                            "target": int(round(total * share)), "prior": PRIOR[(vk, eng)].get(kind)})
    return out


def voices_and_per(n, pool):
    """(speakers, items per speaker) for about n items over a pool of voices: all voices while n allows."""
    k = max(1, min(pool, n))
    return k, max(1, math.ceil(n / k))


def cell_progress(cell, shards):
    """renders, kept, first-shard yield and the frozen estimate of a cell from its done shards (in order)."""
    mine = [s for s in shards if s["cell"] == cell["name"]]
    renders = sum(s["renders"] for s in mine)
    kept = sum(s["kept"] for s in mine)
    y = cell["prior"]
    if y is None and mine and mine[0]["renders"]:
        y = mine[0]["kept"] / mine[0]["renders"]
    est = cell["target"] / y if y else None
    return {"renders": renders, "kept": kept, "shards": len(mine), "yield_prior": y,
            "yield_now": kept / renders if renders else None, "estimate": est}


def stop_reason(cell, prog):
    if prog["kept"] >= cell["target"]:
        return "target"
    if prog["estimate"] is not None and prog["renders"] >= CAP_FACTOR * prog["estimate"]:
        return "cap"
    if prog["yield_now"] is not None and prog["shards"] and prog["yield_now"] == 0 and prog["renders"] >= SHARD:
        return "zero_yield"
    return ""


def shard_size(cell, prog, shard=SHARD):
    """Items for the cell's next shard (0: the cell is done). The need is sized by the measured yield once the cell
    has rendered at least one shard, else by the prior; the first shard of a cell without a prior is a full shard."""
    if stop_reason(cell, prog):
        return 0
    y = prog["yield_now"] if prog["renders"] >= 500 and prog["yield_now"] else prog["yield_prior"]
    if y is None:
        return shard
    need = math.ceil((cell["target"] - prog["kept"]) / y * SLACK)
    room = math.ceil(CAP_FACTOR * prog["estimate"] - prog["renders"])
    return max(MIN_SHARD, min(shard, need, room))


def load_shards(state):
    """Done shards in the order they finished."""
    d = Path(state) / "p2"
    if not d.exists():
        return []
    out = [json.loads(p.read_text()) for p in d.glob("*.done")]
    return sorted(out, key=lambda s: s["n"])


def pending(state):
    d = Path(state) / "p2"
    if not d.exists():
        return None
    for p in sorted(d.glob("*.planned")):
        if not (d / (p.stem + ".done")).exists():
            return json.loads(p.read_text())
    return None


def next_shard(state, pools, shard=SHARD, prefix=PREFIX):
    """The pending shard (a crash mid-shard resumes it), else a new one for the active cell least done (kept /
    target), else None. pools: {(voice kind, split): voices available}."""
    p = pending(state)
    if p:
        return p
    shards = load_shards(state)
    best = None
    for c in cells():
        prog = cell_progress(c, shards)
        n = shard_size(c, prog, shard)
        if n and (best is None or prog["kept"] / c["target"] < best[0]):
            best = (prog["kept"] / c["target"], c, n, prog)
    if best is None:
        return None
    _, c, n, prog = best
    k = len([p for p in Path(state, "p2").glob("*.planned")]) if Path(state, "p2").exists() else 0
    speakers, per = voices_and_per(n, pools[(c["voice_kind"], c["split"])])
    spec = {"n": k, "cell": c["name"], "set": f"{prefix}_{c['name']}_s{prog['shards']:02d}".replace("-", ""),
            "kind": c["kind"], "voice_kind": c["voice_kind"], "engine": c["engine"], "split": c["split"],
            "speakers": speakers, "per": per, "items": speakers * per, "seed": SEED0 + k}
    d = Path(state) / "p2"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{spec['set']}.planned").write_text(json.dumps(spec) + "\n")
    return spec


def count_shard(engine, set_name, kind):
    """(renders, kept) of a shard from its render log and manifest (rows of the shard's kind)."""
    raw = g.GEN / engine / f"{set_name}.raw" / "render.jsonl"
    idx = {json.loads(ln)["idx"] for ln in open(raw, encoding="utf-8")} if raw.exists() else set()
    man = g.GEN / engine / f"{set_name}.manifest.csv"
    kept = sum(1 for r in csv.DictReader(open(man, encoding="utf-8")) if r["kind"] == kind) if man.exists() else 0
    return len(idx), kept


def record(state, set_name):
    d = Path(state) / "p2"
    spec = json.loads((d / f"{set_name}.planned").read_text())
    renders, kept = count_shard(spec["engine"], spec["set"], spec["kind"])
    done = {**spec, "renders": renders, "kept": kept, "finished": datetime.now().isoformat(timespec="seconds")}
    (d / f"{set_name}.done").write_text(json.dumps(done) + "\n")
    return done


def status_text(state, stage=""):
    shards = load_shards(state)
    lines = [f"updated {datetime.now().isoformat(timespec='seconds')}  stage {stage}  shards done {len(shards)}",
             f"{'cell':32s} {'target':>7s} {'kept':>7s} {'renders':>8s} {'shards':>6s} {'yield':>6s} {'cap':>7s} stop"]
    tot = {"target": 0, "kept": 0, "renders": 0}
    for c in cells():
        p = cell_progress(c, shards)
        cap = str(round(CAP_FACTOR * p["estimate"])) if p["estimate"] else "tbd"  # no prior: set by the first shard
        y = f"{p['yield_now']:.3f}" if p["yield_now"] is not None else "-"
        r = stop_reason(c, p)
        short = f" short {c['target'] - p['kept']}" if r in ("cap", "zero_yield") else ""
        lines.append(f"{c['name']:32s} {c['target']:7d} {p['kept']:7d} {p['renders']:8d} {p['shards']:6d} {y:>6s} "
                     f"{cap:>7s} {r}{short}")
        for k in tot:
            tot[k] += c[k] if k == "target" else p[k]
    lines.append(f"{'total':32s} {tot['target']:7d} {tot['kept']:7d} {tot['renders']:8d}")
    pend = pending(state)
    if pend:
        lines.append(f"current shard: {pend['set']} ({pend['engine']}, {pend['items']} items)")
    return "\n".join(lines) + "\n"


def write_manifests(state, out_dir):
    """One manifest per (split, kind) over the done shards, file relative to GEN (the P3 --clips-dir)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    groups = {}
    for s in load_shards(state):
        man = g.GEN / s["engine"] / f"{s['set']}.manifest.csv"
        if not man.exists():
            continue
        name = s["kind"] + ("_heldout" if s["split"] == "heldout" else "")
        for r in csv.DictReader(open(man, encoding="utf-8")):
            if r["kind"] != s["kind"]:
                continue
            r["file"] = f"{s['engine']}/{s['set']}/{r['file']}"
            groups.setdefault(name, []).append(r)
    counts = {}
    for name, rows in groups.items():
        cols = list(rows[0].keys())
        p = out_dir / f"{name}.manifest.csv"
        with open(p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        os.chmod(p, 0o600)
        counts[name] = len(rows)
    return counts


def pools():
    return {(vk, sp): len(g.load_voices(sp, (vk,))) for vk in g.VOICE_KINDS for sp in ("train", "heldout")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("next", "record", "status", "manifests"):
        s = sub.add_parser(c)
        s.add_argument("--state", required=True)
        if c == "next":
            s.add_argument("--shard", type=int, default=SHARD)
            s.add_argument("--prefix", default=PREFIX)
        if c == "record":
            s.add_argument("--set", required=True)
        if c == "status":
            s.add_argument("--out", required=True)
            s.add_argument("--stage", default="")
        if c == "manifests":
            s.add_argument("--out-dir", required=True)
    a = ap.parse_args()
    if a.cmd == "next":
        spec = next_shard(a.state, pools(), a.shard, a.prefix)
        if spec is None:
            print("DONE=1")
        else:
            for k in ("set", "cell", "kind", "voice_kind", "engine", "split", "speakers", "per", "items", "seed"):
                print(f"{k.upper()}={spec[k]}")
    elif a.cmd == "record":
        print(json.dumps(record(a.state, a.set)))
    elif a.cmd == "status":
        tmp = Path(a.out + ".tmp")
        tmp.write_text(status_text(a.state, a.stage))
        tmp.replace(a.out)
    elif a.cmd == "manifests":
        print(json.dumps(write_manifests(a.state, a.out_dir)))


if __name__ == "__main__":
    main()
