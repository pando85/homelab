#!/bin/bash
# Kivi v7 unattended runner: P2 generation, P3 features, P4 E1 (plan 2026-12-15-v7-plan.md, handover "Run status").
# Runs every stages/[0-9]*.sh in name order that has no state/<stage>.done marker; the stage list is re-read after
# each stage, so a stage added later is picked up. Re-running this script resumes (done stages and shards skip).
# Start (transient user service, caps on the unit):
#   systemd-run --user --unit=kivi-v7-p2 -p MemoryMax=12G -p CPUQuota=800% -p Nice=10 /bin/bash $0
# Heavy (GPU) steps take $KH/v6p3r/heavy.lock through `heavy` (per shard in P2, per step in P3 and E1).
# Env for dry runs: P2_STATE, P2_STATUS, P2_ONLY (stage name prefix), P2_PREFIX, P2_LIMIT, P2_MAX_SHARDS.
set -u
R=$HOME/kivi-models/data/v7/run
export KH=$HOME/kivi-models/data
export W=$HOME/homelab/scripts/voice-assistant/wakeword
export PY="$KH/.venv/bin/python -I"
export STATE=${P2_STATE:-$R/state}
export STATUS=${P2_STATUS:-$R/STATUS}
export LOCK=$KH/v6p3r/heavy.lock
export HF_HOME=$HOME/kivi-models/data/hf  # moved out of ~/.cache (wiped 2026-12-16 by a cleanup)
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false
heavy() { echo "[$(date +%T)] waiting for heavy.lock"; flock "$LOCK" "$@"; }
status() { $PY $W/v7_p2.py status --state "$STATE" --out "$STATUS" --stage "$1"; }
export -f heavy status
umask 077
mkdir -p "$STATE" "$R/logs"
cd "$KH" || exit 1
echo "== p2run start $(date -Is) pid $$ state $STATE"
while :; do
  next=""
  for s in $(ls "$R"/stages/[0-9]*.sh 2>/dev/null | sort); do
    n=$(basename "$s" .sh)
    [ -n "${P2_ONLY:-}" ] && [[ $n != ${P2_ONLY}* ]] && continue
    [ -f "$STATE/$n.done" ] && continue
    next=$s; break
  done
  [ -z "$next" ] && break
  n=$(basename "$next" .sh)
  echo "== stage $n start $(date -Is)"
  status "$n running"
  if bash "$next"; then
    date -Is > "$STATE/$n.done"
    echo "== stage $n done $(date -Is)"
  else
    rc=$?
    echo "== stage $n FAILED rc=$rc $(date -Is); fix and re-run p2run.sh to resume"
    status "$n FAILED rc=$rc"
    exit $rc
  fi
done
status "all stages done"
echo "== p2run finished $(date -Is)"
