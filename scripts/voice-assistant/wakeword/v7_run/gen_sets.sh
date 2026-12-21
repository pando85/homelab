#!/bin/bash
# usage: gen_sets.sh SET ENGINE... ; run under: flock heavy.lock systemd-run --user --scope ... nice -n 10
set -u
W=$HOME/homelab/scripts/voice-assistant/wakeword
PY=$HOME/kivi-models/data/.venv/bin/python
S=$1; shift
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
for E in "$@"; do
  echo "== $E $(date +%T)"
  $PY -I $W/v7_gen.py gen --engine $E --set $S ${LIMIT:+--limit $LIMIT} && $PY -I $W/v7_gen.py score --engine $E --set $S
  nvidia-smi --query-gpu=memory.used --format=csv,noheader
done
$PY -I $W/v7_gen.py report --set $S --engines $(IFS=,; echo "$*")
