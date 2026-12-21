#!/bin/bash
# P1b bake-off: 100 invented + 100 blended train voices x the P1 bake's 6 texts per voice (pos 2, ctx_pos 2, near 2),
# plus the x-vector-only control on P1's 50 corpus voices. Then voice diversity (numbers only).
# run under: flock heavy.lock systemd-run --user --scope -p MemoryMax=12G -p CPUQuota=800% nice -n 10
set -u
W=$HOME/homelab/scripts/voice-assistant/wakeword
PY=$HOME/kivi-models/data/.venv/bin/python
R=$HOME/kivi-models/data/v7/run
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
$PY -I $W/v7_gen.py plan --set bakeinv --shares invented:1 --speakers 100 --texts-from bake
$PY -I $W/v7_gen.py plan --set bakeblend --shares blended:1 --speakers 100 --texts-from bake
$PY -I $W/v7_gen.py plan --set bakexv --shares corpus:1 --speakers 50 --texts-from bake
$R/gen_sets.sh bakeinv ${INV_ENGINES:-qwen3 cb-eses}
$R/gen_sets.sh bakeblend qwen3
$R/gen_sets.sh bakexv qwen3-xv
$PY -I $W/v7_gen.py diversity --sets qwen3/bake,cb-eses/bake,qwen3-xv/bakexv,qwen3/bakeinv,cb-eses/bakeinv,qwen3/bakeblend,qwen3/dtest,qwen3-design/dtest
echo "== done $(date +%T)"
