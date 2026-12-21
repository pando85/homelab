#!/bin/bash
# P1b render-route test: 10 invented train voices x the P1 bake's texts, VoiceDesign direct vs design-then-clone.
# run under: flock heavy.lock systemd-run --user --scope -p MemoryMax=12G -p CPUQuota=800% nice -n 10
set -u
W=$HOME/homelab/scripts/voice-assistant/wakeword
PY=$HOME/kivi-models/data/.venv/bin/python
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
$PY -I $W/v7_gen.py plan --set dtest --shares invented:1 --speakers 10 --texts-from bake
$HOME/kivi-models/data/v7/run/gen_sets.sh dtest qwen3-design qwen3
