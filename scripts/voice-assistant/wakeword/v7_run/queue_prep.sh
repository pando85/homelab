#!/bin/bash
# Queue preparation after collect (skill "collect", K-111): button labels, room embeddings, scan, build, quiet-noise, reorder.
set -eu
KH=$HOME/kivi-models/data; T=$HOME/homelab/scripts/voice-assistant/wakeword; PY="$KH/.venv/bin/python"
cd "$KH"; export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8
echo "== import-button-labels $(date +%T)"; $PY $T/kivi_live_wakes.py import-button-labels
echo "== embed $(date +%T)"; flock v6p3r/heavy.lock $PY $T/v6_room.py embed \
  --manifest $KH/datasets/real/negatives-daily/manifest.jsonl --out-dir $KH/labelq/room_emb
cp -p labelq/moments.json labelq/moments.json.bak-$(date +%Y%m%dT%H%M)
for s in scan build quiet-noise reorder; do echo "== $s $(date +%T)"; flock v6p3r/heavy.lock $PY $T/kivi_label_queue.py $s; done
echo "== report $(date +%T)"; $PY $T/kivi_label_queue.py report
echo "queue prep done $(date +%T)"
