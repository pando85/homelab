"""E1f: H against A on the fresh seeds (5-13), the test fixed in the v7 plan section 10 "E1f". Counts and scores only.

Usage: e1f_stats.py e1f.json
"""
import itertools
import json
import random
import statistics as st
import sys

FRESH = range(5, 14)
METRICS = [("real-call recall at t* (primary)", lambda r: r["live_row_recall"]),
           ("calls caught of 52 at t*", lambda r: r["live_calls_caught"]),
           ("real-call recall at 1 fire per 24 h", lambda r: r["at_1_per_day"]["live_row_recall"]),
           ("calls caught at 1 fire per 24 h", lambda r: r["at_1_per_day"]["live_calls_caught"]),
           ("C5 clean at t*", lambda r: r["c5_clean"])]


def perm_p(a, h):
    """Exact one-sided permutation p-value of mean(h) - mean(a)."""
    x, n, obs = a + h, len(h), sum(h)
    hits = tot = 0
    for c in itertools.combinations(x, n):
        tot += 1
        hits += sum(c) >= obs - 1e-9
    return hits / tot


def boot_ci(a, h, n=20000):
    rng = random.Random(0)
    d = sorted(st.mean(rng.choices(h, k=len(h))) - st.mean(rng.choices(a, k=len(a))) for _ in range(n))
    return d[int(0.025 * n)], d[int(0.975 * n)]


def main():
    runs = json.load(open(sys.argv[1]))["runs"].values()
    for title, seeds in (("Fresh seeds 5-13 (the test)", FRESH), ("All seeds 2-13 (context)", range(2, 14))):
        print(f"\n{title}\n\n| metric | A median (min-max) | H median (min-max) | H - A mean | 95 % CI | p (one-sided) |")
        print("|---|---|---|---|---|---|")
        for name, f in METRICS:
            a, h = ([f(r) for r in runs if r["arm"] == k and r["seed"] in seeds] for k in "AH")
            if len(a) != len(seeds) or len(h) != len(seeds):
                sys.exit(f"missing runs: A {len(a)}, H {len(h)}, want {len(seeds)}")
            lo, hi = boot_ci(a, h)
            print(f"| {name} | {st.median(a):.2f} ({min(a)}-{max(a)}) | {st.median(h):.2f} ({min(h)}-{max(h)}) "
                  f"| {st.mean(h) - st.mean(a):+.2f} | {lo:+.2f} to {hi:+.2f} | {perm_p(a, h):.4f} |")


if __name__ == "__main__":
    main()
