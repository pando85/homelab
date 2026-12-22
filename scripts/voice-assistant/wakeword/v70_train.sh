#!/bin/bash
# shellcheck disable=SC2086,SC2046  # flag lists are split on purpose
# Kivi v7.0 (kivi-models docs/plan/2026-12-22-v70-plan.md): E1f's recipe H (v6.5 arm A with half the Piper positive
# rows given to v7 positives) on every labelled clip and every collected day (v70/full). Seeds 5-13, then v70.py pick.
# Run: systemd-run --user --unit=kivi-v70-train -p MemoryMax=12G -p MemoryHigh=8G -p IOWeight=50 -p CPUQuota=800% \
#        -p Nice=10 /bin/bash v70_train.sh        (K-416)
set -eu
KH=${KIVI_HOME:-$HOME/kivi-models/data}; W=$HOME/homelab/scripts/voice-assistant/wakeword
PY="$KH/.venv/bin/python -I"; LOCK=$KH/v6p3r/heavy.lock
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8
cd "$KH"
while systemctl --user is-active -q kivi-v70-data; do sleep 5; done
[ -s v70/full/data_summary.json ] || { echo "v70/full missing"; exit 1; }
RU=v70/runs; mkdir -p $RU; chmod 700 $RU
F=v6/feat; Q=v6p2/feat; RQ=v6p2/real; P=v70/full/feat; V=v7/p3/feat
common() {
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
CORE="--pos-train $Q/pos_train.npy --n-pos 96 --extra-pos $V/pos_train.npy:96 --neg-train $Q/near_train.npy --adv 128 \
 --extra-pos $Q/ctxp_syn_pos_tr.npy:32 --extra-neg $Q/ctxp_syn_negpart.npy:32:3 --extra-neg $Q/ctxn_syn_conf.npy:64:6"
[ "${1:-}" = args ] && { echo $(common 5) $CORE $POS $NEG $MINED $DECOY $HOUSE; exit 0; }
for s in 5 6 7 8 9 10 11 12 13; do
  n=H$s
  [ -f $RU/$n/kivi.onnx ] || { echo "train $n $(date +%T)"
    flock "$LOCK" $PY $W/train_simple.py $(common $s) $CORE $POS $NEG $MINED $DECOY $HOUSE --out $RU/$n > $RU/$n.log 2>&1; }
done
echo "pick $(date +%T)"
flock "$LOCK" $PY $W/v70.py pick
echo "TRAIN_DONE $(date +%T)"
