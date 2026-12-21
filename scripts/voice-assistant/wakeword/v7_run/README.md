# v7 runners (copies)

The shell runners of the Kivi v7 experiments, as run from `$KH/v7/run/` (kivi-models `data/`, not in git). Kept here
so every experiment is recorded; plan, results and verdicts are in kivi-models `docs/plan/2026-12-15-v7-plan.md`
(sections P0-P2, E1, E1b, E1c) and knowledge entries K-013, K-309, K-310.

| file | what |
|---|---|
| `gen_sets.sh`, `p1b_*.sh` | P1 / P1b voice bake-off, invented and blended voices |
| `p2run.sh`, `stages/10_p2gen.sh`, `stages/20_p3feats.sh`, `stages/30_e1.sh` | unattended P2 generation, P3 features, E1 (cold) |
| `resume_after_moveback.sh` | E1 restart after the data moved back to `/home` (K-417) |
| `e1b.sh` | E1b: warm v6.5 recipe, Piper core vs MIX |
| `e1c.sh` | E1c: E1b without "oiga Kivi" (`v7_clean_oiga.py`), v7-only and MIX arms |
| `accent_check.py` | plays random v7 synthetic clips per voice group (owner listening; synthetic only) |
| `queue_prep.sh` | label-queue preparation after the 2026-12-21 collect |

Run them as their headers say (K-416 limits). They expect `KH=$HOME/kivi-models/data`.
