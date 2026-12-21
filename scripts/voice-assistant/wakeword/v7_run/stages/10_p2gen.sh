#!/bin/bash
# P2: adaptive sharded generation over the v7_p2 cells until each cell reaches its target or its render cap.
# A shard: plan (own set name and seed) -> v7_gen gen under heavy.lock (render resumes via render.jsonl) -> record.
set -u
P2="$PY $W/v7_p2.py"
G="$PY $W/v7_gen.py"
MAX=${P2_MAX_SHARDS:-0}
cnt=0
while :; do
  unset DONE SET CELL KIND VOICE_KIND ENGINE SPLIT SPEAKERS PER ITEMS SEED
  spec=$($P2 next --state "$STATE" ${P2_PREFIX:+--prefix $P2_PREFIX}) || exit 1
  eval "$spec"
  [ "${DONE:-0}" = 1 ] && { echo "P2: every cell done"; break; }
  free=$(df -BG --output=avail /home | tail -1 | tr -dc 0-9)
  if [ "$free" -lt 30 ]; then
    echo "P2 disk guard: ${free}G free on /home < 30G; stopping before $SET"
    status "10_p2gen STOPPED disk ${free}G"
    exit 3
  fi
  echo "== shard $SET cell $CELL engine $ENGINE split $SPLIT voices $SPEAKERS x $PER = $ITEMS seed $SEED" \
       "disk ${free}G gpu $(nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader | tr -d '\n') $(date +%T)"
  if [ ! -s "$KH/v7/gen/$SET.plan.jsonl" ]; then
    $G plan --set "$SET" --shares "$VOICE_KIND:1" --speakers "$SPEAKERS" --per "$KIND:$PER" --seed "$SEED" \
      --split "$SPLIT" || exit 1
  fi
  ok=0
  for try in 1 2 3; do
    if heavy $G gen --engine "$ENGINE" --set "$SET" ${P2_LIMIT:+--limit $P2_LIMIT}; then ok=1; break; fi
    echo "gen $SET failed (try $try)"; sleep 120
  done
  [ $ok = 1 ] || exit 1
  $P2 record --state "$STATE" --set "$SET" || exit 1
  # owner 2026-12-18: drop the shard's raw renders once recorded (kept clips and render.jsonl stay)
  find "$KH/v7/gen/$ENGINE/$SET.raw" -maxdepth 1 -name '*.wav' -delete
  status "10_p2gen"
  echo "gpu after: $(nvidia-smi --query-gpu=memory.used --format=csv,noheader) $(date +%T)"
  cnt=$((cnt + 1))
  [ "$MAX" -gt 0 ] && [ "$cnt" -ge "$MAX" ] && { echo "P2: shard limit $MAX reached (dry run)"; exit 0; }
done
