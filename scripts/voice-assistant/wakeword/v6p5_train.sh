#!/bin/bash
# shellcheck disable=SC2086,SC2046  # flag lists in variables and $(house) are split on purpose
# Kivi v6.5 (pre-registered 2026-12-15, kivi-models docs/plan/2026-12-15-v6p5-plan.md): the v6.4 recipe (arm s2: warm
# start, household negatives x2) on the v6p5 data (every collected day, K-010). Two arms x three seeds, warm start v6.4:
#   A   the v6.4 recipe on the new data                                             [lever: data only]
#   B   A + real household calls 110 of 448 positive rows per step (synthetic 192 -> 122) + spk02 "kivi" takes at
#       weight 1 instead of 6                                                       [lever: real-call share, spk02]
# Seeds 2, 3, 4. Usage:
#   v6p5_train.sh sel                 # the six runs on v6p5/sel (selection days 11-20 and -24 left out) -> v6p5/runs
#   v6p5_train.sh final ARM SEED      # the chosen arm and seed on v6p5/full (every day) -> v6p5/final/<ARM><SEED>
# Run under `flock $KIVI_HOME/v6p3r/heavy.lock` in a systemd scope (GPU).
set -e
cd "${KIVI_HOME:-$HOME/kivi-models/data}"
H=$HOME/homelab/scripts/voice-assistant/wakeword
PY=".venv/bin/python -I"
WHAT=${1:-sel}
case $WHAT in
  sel) DATA=sel; RU=v6p5/runs ;;
  final) DATA=full; RU=v6p5/final ;;
  *) echo "usage: $0 sel | final ARM SEED" >&2; exit 2 ;;
esac
mkdir -p $RU; chmod 700 $RU
F=v6/feat; Q=v6p2/feat; RQ=v6p2/real; P=v6p5/$DATA/feat
V64=v6p4/runs/s2/kivi.onnx
common() {   # $1 = seed, $2 = synthetic positives per step
  echo "--work $PWD --pos-train $Q/pos_train.npy --neg-train $Q/near_train.npy --pos-test $F/pos_test.npy \
 --neg-test $F/near_test.npy --acav data/acav/acav_sub400k.npy --mls v2/feat/T_mls_train0_w8.npy --layer 64 --lr 2e-4 \
 --steps 4000 --adv 128 --seed $1 --n-pos $2 --init $V64"
}
neg() {      # $1 = weight of spk02's "kivi" takes
  echo "--extra-neg v2/feat/hard_r1.npy:128 --extra-neg $P/room_w8.npy:128 --extra-neg $P/room_new.npy:64 \
 --extra-neg v4/feat/mls_hard4.npy:128 --extra-neg v6/real/neg_kivi.npy:64:$1 --extra-neg v6/real/neg_near.npy:32:6 \
 --extra-neg v6/real/neg_bg.npy:32"
}
POS="--extra-pos $RQ/real_tv_train.npy:96 --extra-pos $RQ/real_pc_train.npy:48 --extra-pos $RQ/real_webcam_train.npy:16 --extra-pos v6p4/real/take1116_kivi_tv_train.npy:16"
CTX="--extra-pos $Q/ctxp_syn_pos_tr.npy:32 --extra-neg $Q/ctxp_syn_negpart.npy:32:3 --extra-neg $Q/ctxn_syn_conf.npy:64:6"
MINED="--extra-neg $P/mined_v6x_day.npy:48:12 --extra-neg $P/mined_v6x_eve.npy:32:24 --extra-neg $P/mined_v5.npy:128:6"
DECOY="--extra-neg v6p3r/decoys/feat/v6p3r_decoy_conf.npy:32:6"
house() {    # $1 = real household calls per step (household negatives x2, as v6.4 s2)
  echo "--extra-pos $P/pos_live.npy:$1 --extra-pos $P/pos_att.npy:8 --extra-neg $P/negpart.npy:16:3 \
 --extra-neg $P/hard.npy:96:24 --extra-neg $P/conv.npy:64:12 --extra-neg $P/winneg.npy:16:12 \
 --extra-neg $P/hwin_eve.npy:64:48 --extra-neg $P/hwin_day.npy:64:24"
}
arm() {      # $1 = arm, $2 = seed: the flags of that run
  case $1 in
    A) echo "$(common $2 192) $POS $(neg 6) $CTX $MINED $DECOY $(house 40)" ;;
    B) echo "$(common $2 122) $POS $(neg 1) $CTX $MINED $DECOY $(house 110)" ;;
    *) echo "unknown arm $1" >&2; exit 2 ;;
  esac
}
run() {      # $1 = run name, $2 = arm, $3 = seed
  date +%T; echo "$1"
  if [ ! -f "$RU/$1/kivi.onnx" ]; then
    $PY $H/train_simple.py $(arm $2 $3) --out "$RU/$1" > "$RU/$1.log" 2>&1 || { echo "FAIL $1"; return; }
  fi
  .venv-tf/bin/python $H/export_tflite.py $RU/$1/kivi.onnx $RU/$1/oye_kivi_uncalibrated.tflite \
    --check-features $F/pos_test.npy 2>&1 | tail -1
}
if [ "$WHAT" = sel ]; then
  for a in A B; do for s in 2 3 4; do run "$a$s" $a $s; done; done
else
  [ -n "$2" ] && [ -n "$3" ] || { echo "usage: $0 final ARM SEED" >&2; exit 2; }
  run "$2$3" "$2" "$3"
fi
date +%T; echo TRAIN_DONE
