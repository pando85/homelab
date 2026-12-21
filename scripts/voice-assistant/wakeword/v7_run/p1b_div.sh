#!/bin/bash
# P1b: voice diversity only (rerun after the speechbrain loader fix).
set -u
W=$HOME/homelab/scripts/voice-assistant/wakeword
PY=$HOME/kivi-models/data/.venv/bin/python
R=$HOME/kivi-models/data/v7/run
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
$PY -I $W/v7_gen.py diversity --sets qwen3/bake,cb-eses/bake,qwen3-xv/bakexv,qwen3/bakeinv,cb-eses/bakeinv,qwen3/bakeblend,qwen3/dtest,qwen3-design/dtest
