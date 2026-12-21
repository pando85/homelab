#!/bin/bash
# P1b: design one reference per invented voice (Qwen3-TTS VoiceDesign + faster-whisper check).
# run under: flock heavy.lock systemd-run --user --scope -p MemoryMax=12G -p CPUQuota=800% nice -n 10
set -eu
W=$HOME/homelab/scripts/voice-assistant/wakeword
PY=$HOME/kivi-models/data/.venv/bin/python
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
echo "== design $(date +%T)"
$PY -I $W/v7_gen.py design --split all
nvidia-smi --query-gpu=memory.used --format=csv,noheader
echo "== done $(date +%T)"
