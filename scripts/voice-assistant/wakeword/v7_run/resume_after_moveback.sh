#!/bin/bash
# 2026-12-20: start the v7 run once kivi-move-back ends successfully (K-416 limits).
while systemctl --user is-active -q kivi-move-back; do sleep 30; done
r=$(systemctl --user show kivi-move-back -p Result --value)
[ "$r" = success ] || { echo "move-back result $r; not starting the run"; exit 1; }
systemctl --user reset-failed kivi-v7-p2 2>/dev/null
systemd-run --user --unit=kivi-v7-p2 -p MemoryMax=12G -p MemoryHigh=8G -p IOWeight=50 -p CPUQuota=800% -p Nice=10 \
  /bin/bash "$HOME/kivi-models/data/v7/run/p2run.sh"
