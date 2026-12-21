#!/bin/bash
# shellcheck disable=SC2086  # flag lists are split on purpose
# v7 E1e (plan section 10 "E1e", owner 2026-12-21): E1d's H with a 50-150 ms silent tail after each v7 positive
# (the cut left 0 ms, Piper has about 70 ms; K-014). New features v7/p3t/feat (same seeds and row order as v7/p3,
# v4_augment.py --tail-ms 50,150), arm T = H's recipe on them. A2-4 (E1b) and H2-4 (E1d) are linked.
# Run: systemd-run --user --unit=kivi-v7-e1e -p MemoryMax=12G -p MemoryHigh=8G -p IOWeight=50 -p CPUQuota=800% \
#        -p Nice=10 /bin/bash $HOME/kivi-models/data/v7/run/e1e.sh        (K-416)
set -eu
export KH=$HOME/kivi-models/data W=$HOME/homelab/scripts/voice-assistant/wakeword
PY="$KH/.venv/bin/python -I"; LOCK=$KH/v6p3r/heavy.lock
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8
heavy() { flock "$LOCK" "$@"; }
cd "$KH"
B=v7/e1b; O=v7/e1e; RU=$O/runs; mkdir -p $RU; chmod 700 $O $RU
for n in A2 A3 A4; do [ -e $RU/$n ] || ln -s "$KH/$B/runs/$n" $RU/$n; done
for n in H2 H3 H4; do [ -e $RU/$n ] || ln -s "$KH/v7/e1d/runs/$n" $RU/$n; done
echo "E1e start $(date +%T)"
[ -s $B/heldout/pos_calls.npy ] || { echo "E1b data missing"; exit 1; }
echo "data: $(tr -d "\n " < $B/heldout/summary.json)"
F=v6/feat; Q=v6p2/feat; RQ=v6p2/real; P=$B/cut/feat; V=v7/p3t/feat
# features with the tail (P3's synth flags, v7/run/stages/20_p3feats.sh, plus --tail-ms)
mkdir -p $V v7/p3t/tmp; chmod 700 v7/p3t $V v7/p3t/tmp
for f in near_heldout.npy; do [ -e $V/$f ] || ln -s "$KH/v7/p3/feat/$f" $V/$f; done
export V2_FE_TMP=$KH/v7/p3t/tmp
SO=emb_s_melrow.onnx,src/openWakeWord/openwakeword/resources/models/embedding_model.onnx
SY="$PY $W/v6_augment.py synth --floor-db=-62,-40 --level-db=-23,5 --stream-onnx $SO --frontend v2/fe_build/release/examples/aec_offline \
 --jobs 7 --bg data/bg_tv:3 --bg data/bg_mls_es:2 --snr 10,30 --p-bg 0.5 --rir-dir data/mit_rirs --tail-ms 50,150"
syn() {  # out manifest seed [extra flags]
  local out=$1 man=$2 seed=$3; shift 3
  [ -f $V/$out ] && { echo "have $V/$out"; return 0; }
  echo "feat $out (seed $seed) $(date +%T)"
  OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 heavy $SY --clips-dir v7/gen --manifest v7/p3/manifests/$man.manifest.csv --out $V/$out --seed $seed "$@"
}
syn pos_train_r1.npy pos 613 --max-dur 1.5 --report-levels --keep-list $V/pos_train_r1.kept.txt
syn pos_train_r2.npy pos 615 --max-dur 1.5
syn pos_heldout.npy pos_heldout 611 --max-dur 1.5 --report-levels
[ -f $V/pos_train.npy ] || $PY -c "import numpy as np, os, sys; o=sys.argv[1]; x=np.concatenate([np.load(f) for f in sys.argv[2:]]); np.save(o, x); os.chmod(o, 0o600); print(o, x.shape)" \
  $V/pos_train.npy $V/pos_train_r1.npy $V/pos_train_r2.npy
# same clips as v7/p3 (the order differs: p3 was shuffled before the oiga purge filtered it)
for f in pos_train_r1 pos_heldout; do
  cmp -s <(sort $V/$f.npy.files.txt) <(sort v7/p3/feat/$f.npy.files.txt) || { echo "$f clips differ from p3"; exit 1; }
done
chmod 600 $V/*.npy $V/*.txt 2>/dev/null || true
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
core() {     # E1d's H: A's core with half the Piper pos rows given to v7 pos (here with the tail)
  case $1 in
    T) echo "--pos-train $Q/pos_train.npy --n-pos 96 --extra-pos $V/pos_train.npy:96 --neg-train $Q/near_train.npy \
 --adv 128 --extra-pos $Q/ctxp_syn_pos_tr.npy:32 --extra-neg $Q/ctxp_syn_negpart.npy:32:3 --extra-neg $Q/ctxn_syn_conf.npy:64:6" ;;
  esac
}
for s in 2 3 4; do
  for a in T; do
    n=$a$s
    [ -f $RU/$n/kivi.onnx ] && { echo "have $n"; continue; }
    echo "train $n $(date +%T)"
    heavy $PY $W/train_simple.py $(common $s) $(core $a) $POS $NEG $MINED $DECOY $HOUSE --out $RU/$n > $RU/$n.log 2>&1 \
      || { echo "train $n FAILED (see $RU/$n.log)"; exit 1; }
  done
done
echo "eval $(date +%T)"
heavy $PY $W/v7_e1b.py eval --runs $RU --arms AHT --p3 $V --out $O/e1e.json --md $O/e1e.md
echo "E1e done $(date +%T)"
