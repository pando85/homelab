#!/bin/bash
# shellcheck disable=SC2086  # flag lists are split on purpose
# v7 E1f (plan section 10 "E1f", owner 2026-12-22): E1d's A and H again with nine fresh seeds each (5-13), to see
# whether H's +2.9 points is real or seed luck. No data or recipe change. Seeds 2-4 (E1b, E1d) are linked, context only.
# Run: systemd-run --user --unit=kivi-v7-e1f -p MemoryMax=12G -p MemoryHigh=8G -p IOWeight=50 -p CPUQuota=800% \
#        -p Nice=10 /bin/bash $HOME/kivi-models/data/v7/run/e1f.sh        (K-416)
set -eu
export KH=$HOME/kivi-models/data W=$HOME/homelab/scripts/voice-assistant/wakeword
PY="$KH/.venv/bin/python -I"; LOCK=$KH/v6p3r/heavy.lock
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8
heavy() { flock "$LOCK" "$@"; }
cd "$KH"
B=v7/e1b; O=v7/e1f; RU=$O/runs; mkdir -p $RU; chmod 700 $O $RU
for n in A2 A3 A4; do [ -e $RU/$n ] || ln -s "$KH/$B/runs/$n" $RU/$n; done
for n in H2 H3 H4; do [ -e $RU/$n ] || ln -s "$KH/v7/e1d/runs/$n" $RU/$n; done
echo "E1f start $(date +%T)"
[ -s $B/heldout/pos_calls.npy ] || { echo "E1b data missing"; exit 1; }
echo "data: $(tr -d "\n " < $B/heldout/summary.json)"
F=v6/feat; Q=v6p2/feat; RQ=v6p2/real; P=$B/cut/feat; V=v7/p3/feat
common() {   # $1 seed, as v6p5_train.sh (pos/near sets come from the arm)
  echo "--work $KH --pos-test $F/pos_test.npy --neg-test $F/near_test.npy --acav data/acav/acav_sub400k.npy \
 --mls v2/feat/T_mls_train0_w8.npy --layer 64 --lr 2e-4 --steps 4000 --seed $1 --init v6p4/runs/s2/kivi.onnx"
}
NEG="--extra-neg v2/feat/hard_r1.npy:128 --extra-neg $P/room_w8.npy:128 --extra-neg $P/room_new.npy:64 \
 --extra-neg v4/feat/mls_hard4.npy:128 --extra-neg v6/real/neg_kivi.npy:64:6 --extra-neg v6/real/neg_near.npy:32:6 \
 --extra-neg v6/real/neg_bg.npy:32"
POS="--extra-pos $RQ/real_tv_train.npy:96 --extra-pos $RQ/real_pc_train.npy:48 --extra-pos $RQ/real_webcam_train.npy:16 \
 --extra-pos v6p4/real/take1116_kivi_tv_train.npy:16"
MINED="--extra-neg $P/mined_v6x_day.npy:48:12 --extra-neg $P/mined_v6x_eve.npy:32:24 --extra-neg $P/mined_v5.npy:128:6"
DECOY="--extra-neg v6p3r/decoys/feat/v6p3r_decoy_conf.npy:32:6"
HOUSE="--extra-pos $P/pos_live.npy:40 --extra-pos $P/pos_att.npy:8 --extra-neg $P/negpart.npy:16:3 \
 --extra-neg $P/hard.npy:96:24 --extra-neg $P/conv.npy:64:12 --extra-neg $P/winneg.npy:16:12 \
 --extra-neg $P/hwin_eve.npy:64:48 --extra-neg $P/hwin_day.npy:64:24"
core() {     # A = E1b's A (v6.5 recipe), H = E1d's H (half the Piper pos rows given to v7 pos)
  local q=$Q
  case $1 in
    A) echo "--pos-train $q/pos_train.npy --n-pos 192 --neg-train $q/near_train.npy --adv 128 \
 --extra-pos $q/ctxp_syn_pos_tr.npy:32 --extra-neg $q/ctxp_syn_negpart.npy:32:3 --extra-neg $q/ctxn_syn_conf.npy:64:6" ;;
    H) echo "--pos-train $q/pos_train.npy --n-pos 96 --extra-pos $V/pos_train.npy:96 --neg-train $q/near_train.npy \
 --adv 128 --extra-pos $q/ctxp_syn_pos_tr.npy:32 --extra-neg $q/ctxp_syn_negpart.npy:32:3 --extra-neg $q/ctxn_syn_conf.npy:64:6" ;;
  esac
}
for s in 5 6 7 8 9 10 11 12 13; do
  for a in A H; do
    n=$a$s
    [ -f $RU/$n/kivi.onnx ] && { echo "have $n"; continue; }
    echo "train $n $(date +%T)"
    heavy $PY $W/train_simple.py $(common $s) $(core $a) $POS $NEG $MINED $DECOY $HOUSE --out $RU/$n > $RU/$n.log 2>&1 \
      || { echo "train $n FAILED (see $RU/$n.log)"; exit 1; }
  done
done
echo "eval $(date +%T)"
heavy $PY $W/v7_e1b.py eval --runs $RU --arms AH --p3 $V --out $O/e1f.json --md $O/e1f.md
$PY $W/v7_run/e1f_stats.py $O/e1f.json | tee $O/e1f_stats.md
echo "E1f done $(date +%T)"
