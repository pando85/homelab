#!/bin/bash
# P3: features of the kept v7 clips with v6.5's augmentation unchanged (owner decision D1): the modes and flags of
# v6/feats.sh (synth: RIR, bg_tv / bg_mls_es at 10-30 dB SNR p 0.5, level -23..5 dB, floor -62..-40 dB, the aec_offline
# frontend and the server-exact streaming embedding). Plan section 4: pos and near get 2 rounds with new draws (seeds
# 613/615 and 614/616, concatenated); held-out pos / near 1 round (611 / 612, as v6's test sets); ctx_pos / ctx_neg
# through v6_cuts (601 / 602) and v6_augment ctx (621 / 622), as v6. CPU work, under heavy.lock per step.
set -eu
cd "$KH"
O=v7/p3/feat; M=v7/p3/manifests; CU=v7/p3/cuts; C=v7/gen
mkdir -p $O $M $CU v7/p3/tmp; chmod 700 v7/p3 $O $M $CU v7/p3/tmp
export V2_FE_TMP=$KH/v7/p3/tmp OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
FE=v2/fe_build/release/examples/aec_offline
SO=emb_s_melrow.onnx,src/openWakeWord/openwakeword/resources/models/embedding_model.onnx
J=${JOBS:-7}
BG="--bg data/bg_tv:3 --bg data/bg_mls_es:2 --snr 10,30 --p-bg 0.5 --rir-dir data/mit_rirs"
SY="$PY $W/v6_augment.py synth --floor-db=-62,-40 --level-db=-23,5 --stream-onnx $SO --frontend $FE --jobs $J $BG"
CX="$PY $W/v6_augment.py ctx --floor-db=-62,-40 --stream-onnx $SO --frontend $FE --jobs $J --bg data/bg_tv:3 --bg data/bg_mls_es:2 --snr 10,30 --rir-dir data/mit_rirs"
echo "P3 manifests $(date +%T)"
$PY $W/v7_p2.py manifests --state "$STATE" --out-dir $M
syn() {  # out manifest seed [extra flags]
  local out=$1 man=$2 seed=$3; shift 3
  [ -f $O/$out ] && { echo "have $O/$out"; return 0; }
  echo "P3 synth $out (seed $seed) $(date +%T)"
  heavy $SY --clips-dir $C --manifest $M/$man.manifest.csv --out $O/$out --seed $seed "$@"
}
syn pos_train_r1.npy pos 613 --max-dur 1.5 --report-levels --keep-list $O/pos_train_r1.kept.txt
syn pos_train_r2.npy pos 615 --max-dur 1.5
syn near_train_r1.npy near 614
syn near_train_r2.npy near 616
syn pos_heldout.npy pos_heldout 611 --max-dur 1.5 --report-levels
syn near_heldout.npy near_heldout 612
for k in pos near; do
  [ -f $O/${k}_train.npy ] || $PY -c "import numpy as np, os, sys; o=sys.argv[1]; x=np.concatenate([np.load(f) for f in sys.argv[2:]]); np.save(o, x); os.chmod(o, 0o600); print(o, x.shape, x.dtype)" \
    $O/${k}_train.npy $O/${k}_train_r1.npy $O/${k}_train_r2.npy
done
[ -s $CU/syn_pos.jsonl ] || $PY $W/v6_cuts.py synth --manifest $M/ctx_pos.manifest.csv --clips-dir $C --out $CU/syn_pos.jsonl --seed 601
[ -s $CU/syn_neg.jsonl ] || $PY $W/v6_cuts.py synth --manifest $M/ctx_neg.manifest.csv --clips-dir $C --out $CU/syn_neg.jsonl --seed 602
[ -f $O/ctxp_syn_pos.npy ] || { echo "P3 ctx pos $(date +%T)"; heavy $CX --table $CU/syn_pos.jsonl --out-prefix $O/ctxp --seed 621; }
[ -f $O/ctxn_syn_conf.npy ] || { echo "P3 ctx neg $(date +%T)"; heavy $CX --table $CU/syn_neg.jsonl --out-prefix $O/ctxn --seed 622; }
chmod 600 $O/*.npy $O/*.txt 2>/dev/null || true
$PY -c "import numpy as np, glob; [print(f, np.load(f, mmap_mode='r').shape) for f in sorted(glob.glob('$O/*.npy'))]"
echo "P3 done $(date +%T)"
