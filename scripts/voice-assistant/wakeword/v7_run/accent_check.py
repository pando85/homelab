#!/usr/bin/env python3
"""Play N random v7 "oye Kivi" sentences per voice group (synthetic voices only) so the owner can say which groups sound
Latin American. Prints only the group name before each clip. Usage: accent_check.py [N=4]"""
import csv, glob, random, subprocess, sys, os
KH = os.path.expanduser("~/kivi-models/data/v7")
N = int(sys.argv[1]) if len(sys.argv) > 1 else 4
reg = {r["voice_id"]: r["region"] for r in csv.DictReader(open(f"{KH}/refs/voices.csv"))}
groups = {}
for m in glob.glob(f"{KH}/gen/*/p2_ctx_pos_*.manifest.csv"):
    d = os.path.join(os.path.dirname(m), os.path.basename(m)[:-len(".manifest.csv")])
    for r in csv.DictReader(open(m)):
        if r["variant"] != "oye Kivi":
            continue
        g = r["voice_kind"] + (f" {r['engine']}" if r["voice_kind"] == "corpus" else "")
        if r["voice_kind"] == "invented":
            g += " " + reg.get(r["speaker_id"], "?")
        groups.setdefault(g, []).append(os.path.join(d, r["file"]))
random.seed()
for g in sorted(groups):
    files = [f for f in groups[g] if os.path.exists(f)]
    print(f"\n=== {g} ({len(files)} clips) ===", flush=True)
    for f in random.sample(files, min(N, len(files))):
        subprocess.run(["mpv", "--really-quiet", f])
