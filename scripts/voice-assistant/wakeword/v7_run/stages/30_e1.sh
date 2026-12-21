#!/bin/bash
# shellcheck disable=SC2086  # flag lists are split on purpose
# P4 E1 (plan section 5; details fixed in plan section 10 "E1" before training): arms OLD (Piper core), NEW (v7 core)
# and MIX (half of each per step), from scratch (no --init), 12 000 steps, seeds 2, 3, 4, no household positives.
# Common to all arms: v6.5 arm A's general and household negatives, MINED and DECOY, on the v6p5 `sel` build (the
# held-out room days 2026-11-20 and -24 left out). Then v7_e1.py eval: t* at v6.5's room fires per hour on those days,
# real-call recall on v6p5/full pos_live, the rule, and the verdict appended to plan section 10 "E1".
set -eu
cd "$KH"
RU=${E1_RU:-v7/e1/runs}; mkdir -p v7/e1 $RU; chmod 700 v7/e1 $RU
F=v6/feat; Q=v6p2/feat; P=v6p5/sel/feat; V=${E1_V:-v7/p3/feat}
STEPS=${E1_STEPS:-12000}   # E1_* overrides are for dry runs only
for f in $V/pos_train.npy $V/near_train.npy $V/ctxp_syn_pos.npy $V/ctxp_syn_negpart.npy $V/ctxn_syn_conf.npy; do
  [ -s $f ] || { echo "E1: missing $f"; exit 1; }
done
common() {  # $1 seed
  echo "--work $KH --pos-test $F/pos_test.npy --neg-test $F/near_test.npy --acav data/acav/acav_sub400k.npy \
 --mls v2/feat/T_mls_train0_w8.npy --layer 64 --lr 2e-4 --steps $STEPS --seed $1"
}
NEG="--extra-neg v2/feat/hard_r1.npy:128 --extra-neg $P/room_w8.npy:128 --extra-neg $P/room_new.npy:64 \
 --extra-neg v4/feat/mls_hard4.npy:128 --extra-neg v6/real/neg_kivi.npy:64:6 --extra-neg v6/real/neg_near.npy:32:6 \
 --extra-neg v6/real/neg_bg.npy:32"
MINED="--extra-neg $P/mined_v6x_day.npy:48:12 --extra-neg $P/mined_v6x_eve.npy:32:24 --extra-neg $P/mined_v5.npy:128:6"
DECOY="--extra-neg v6p3r/decoys/feat/v6p3r_decoy_conf.npy:32:6"
HNEG="--extra-neg $P/negpart.npy:16:3 --extra-neg $P/hard.npy:96:24 --extra-neg $P/conv.npy:64:12 \
 --extra-neg $P/winneg.npy:16:12 --extra-neg $P/hwin_eve.npy:64:48 --extra-neg $P/hwin_day.npy:64:24"
arm() {  # $1 arm: the core flags (pos 192, near 128 at weight 3, ctx pos 32, negpart 32:3, conf 64:6 per step)
  case $1 in
    OLD) echo "--pos-train $Q/pos_train.npy --n-pos 192 --neg-train $Q/near_train.npy --adv 128 \
 --extra-pos $Q/ctxp_syn_pos_tr.npy:32 --extra-neg $Q/ctxp_syn_negpart.npy:32:3 --extra-neg $Q/ctxn_syn_conf.npy:64:6" ;;
    NEW) echo "--pos-train $V/pos_train.npy --n-pos 192 --neg-train $V/near_train.npy --adv 128 \
 --extra-pos $V/ctxp_syn_pos.npy:32 --extra-neg $V/ctxp_syn_negpart.npy:32:3 --extra-neg $V/ctxn_syn_conf.npy:64:6" ;;
    MIX) echo "--pos-train $Q/pos_train.npy --n-pos 96 --extra-pos $V/pos_train.npy:96 \
 --neg-train $Q/near_train.npy --adv 64 --extra-neg $V/near_train.npy:64:3 \
 --extra-pos $Q/ctxp_syn_pos_tr.npy:16 --extra-pos $V/ctxp_syn_pos.npy:16 \
 --extra-neg $Q/ctxp_syn_negpart.npy:16:3 --extra-neg $V/ctxp_syn_negpart.npy:16:3 \
 --extra-neg $Q/ctxn_syn_conf.npy:32:6 --extra-neg $V/ctxn_syn_conf.npy:32:6" ;;
  esac
}
for s in ${E1_SEEDS:-2 3 4}; do
  for a in ${E1_ARMS:-OLD NEW MIX}; do
    n=$a$s
    [ -f $RU/$n/kivi.onnx ] && { echo "have $n"; continue; }
    echo "E1 train $n $(date +%T)"
    heavy $PY $W/train_simple.py $(common $s) $(arm $a) $NEG $MINED $DECOY $HNEG --out $RU/$n > $RU/$n.log 2>&1 \
      || { echo "E1 train $n FAILED (see $RU/$n.log)"; exit 1; }
    tail -2 $RU/$n.log
  done
done
[ -n "${E1_DRY:-}" ] && { echo "E1 dry run: training only"; exit 0; }
echo "E1 eval $(date +%T)"
[ -s v7/e1/room_ref.json ] || heavy $PY $W/v7_e1.py room \
  --model v65=releases/v6-p5-oye-kivi-2026-12-15/model/oye_kivi_ctx5_uncalibrated.onnx:0.9895 --out v7/e1/room_ref.json
heavy $PY $W/v7_e1.py eval --runs $RU --ref v7/e1/room_ref.json --out v7/e1/e1.json --md v7/e1/e1.md --with-reference
PLAN=$HOME/kivi-models/docs/plan/2026-12-15-v7-plan.md
$PY -c "
import sys, datetime
p, md = sys.argv[1], open(sys.argv[2]).read()
s = open(p).read()
mark = '<!-- E1 result: written by the runner -->'
if mark not in s:
    s = s.rstrip('\n') + '\n\n' + mark + '\n'
s = s.replace(mark, '#### E1 result (runner, ' + datetime.date.today().isoformat() + ')\n\n' + md.strip() + '\n', 1)
open(p, 'w').write(s)
" $PLAN v7/e1/e1.md
echo "E1 done $(date +%T); verdict in plan section 10 E1 and v7/e1/e1.json"
