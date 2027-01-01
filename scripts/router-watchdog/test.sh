#!/bin/sh
# Local tests for router-watchdog.sh with stubbed router commands. Scenarios run in parallel.
# Usage: scripts/router-watchdog/test.sh   (TEST_SH=<shell> to run the watchdog with another sh)

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
WD=$HERE/router-watchdog.sh
TEST_SH=${TEST_SH:-sh}
ROOT=$(mktemp -d "${TMPDIR:-/tmp}/router-watchdog-test.XXXXXX")

cleanup() {
    # Hung stubs record their PID so that none outlives the test.
    for p in "$ROOT"/*/pids; do
        [ -r "$p" ] || continue
        while read -r pid; do kill -9 "$pid" 2>/dev/null; done <"$p"
    done
    rm -rf "$ROOT"
}
trap cleanup EXIT

stub() { # name, body
    {
        echo '#!/bin/sh'
        echo "echo \"$1 \$*\" >>\"$T/calls\""
        printf '%s\n' "$2"
    } >"$T/bin/$1"
    chmod +x "$T/bin/$1"
}

hang() { echo "echo \$\$ >>\"$T/pids\"; exec sleep 60"; }

setup() { # scenario name
    T=$ROOT/$1
    mkdir -p "$T/bin" "$T/persist" "$T/state" "$T/log"
    : >"$T/calls"
    stub pfctl 'exit 0'
    stub ping 'exit 0'
    stub ifconfig 'echo "	status: active"'
    stub netstat 'echo "	1000 packets forwarded (0 packets fast forwarded)"'
    stub sysctl "case \"\$*\" in *boottime*) echo \"{ sec = $(($(date +%s) - 100000)), usec = 0 } x\" ;; esac"
    stub reboot 'exit 0'
    stub rc.reboot 'exit 0'
    stub watchdog 'exit 0'
    stub pgrep 'exit 1'
    stub logger 'exit 0'
    for c in procstat vmstat top dmesg arp; do stub "$c" 'echo ok'; done
    ARMED_FLAG=yes
}

run() { # [VAR=value...]
    env WD_PATH="$T/bin:$PATH" PERSIST_DIR="$T/persist" STATE_DIR="$T/state" LOG_DIR="$T/log" \
        ARMED="$ARMED_FLAG" TARGETS="t1 t2" RC_REBOOT="$T/bin/rc.reboot" TICK=0.05 PF_TIMEOUT=2 \
        PING_TIMEOUT=1 CMD_TIMEOUT=5 DIAG_TIMEOUT=3 RC_REBOOT_WAIT=0.3 REBOOT_WAIT=0.3 \
        FORCE_WAIT=0.3 FWD_MIN_INTERVAL=0 "$@" "$TEST_SH" "$WD" >>"$T/out" 2>&1
    rc=$?
    codes="${codes:-}$rc "
}

runs() { # count, [VAR=value...]
    n=$1
    shift
    while [ "$n" -gt 0 ]; do
        run "$@"
        n=$((n - 1))
    done
}

ok=1
expect() { # description, command...
    d=$1
    shift
    if ! "$@" >/dev/null 2>&1; then
        ok=0
        echo "    FAILED: $d" >>"$T/result"
    fi
}
codes_are() { [ "$codes" = "$1 " ]; }
calls() { grep -c "^$1" "$T/calls"; }
count_is() { [ "$(calls "$1")" -eq "$2" ]; }
no_reboot() { ! grep -qE '^(reboot|rc\.reboot|sysctl debug)' "$T/calls"; }
history_lines() { [ "$(cat "$T/persist/reboots" 2>/dev/null | wc -l)" -eq "$1" ]; }
diags() {
    set -- "$T"/persist/diag-*.txt
    if [ -e "$1" ]; then echo $#; else echo 0; fi
}
diags_are() { [ "$(diags)" -eq "$1" ]; }
events_have() { grep -q "$1" "$T/persist/events.log"; }
nothing_persisted() { [ -z "$(ls -A "$T/persist")" ]; }

s_healthy() {
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    expect "no reboot" no_reboot
    expect "no persistent writes" nothing_persisted
}

s_pfctl_hangs() {
    stub pfctl "$(hang)"
    runs 5
    expect "exit codes" codes_are "1 1 1 1 4"
    expect "rc.reboot called" count_is rc.reboot 1
    expect "all reboot forms" count_is "reboot" 3
    expect "panic last" count_is "sysctl debug.kdb.panic=1" 1
    expect "kernel watchdog armed twice" count_is "watchdog -t 512" 2
    expect "recorded" history_lines 1
    expect "diagnostics" diags_are 1
    expect "stacks collected" grep -q 'kernel-stacks' "$T"/persist/diag-*.txt
    expect "hung probe noted" grep -q "hung.pf-info" "$T"/persist/diag-*.txt
    expect "reason" events_have 'rebooting: pf'
}

s_pfctl_unkillable() {
    stub pfctl "$(hang)"
    runs 3 KILL9=true
    expect "exit codes" codes_are "1 1 1"
    expect "only one pfctl left behind" count_is pfctl 1
}

s_targets_down() {
    stub ping 'exit 2'
    runs 5
    expect "exit codes" codes_are "1 1 1 1 4"
    expect "reason" events_have 'rebooting: targets'
    expect "recorded" history_lines 1
}

s_one_target_down() {
    stub ping 'case "$*" in *t1) exit 2 ;; esac; exit 0'
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    expect "no reboot" no_reboot
}

s_single_target_configured() {
    stub ping 'exit 2'
    runs 6 TARGETS=t1
    expect "exit codes" codes_are "0 0 0 0 0 0"
}

s_link_down() {
    stub ping 'exit 2'
    stub ifconfig 'echo "	status: no carrier"'
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    expect "no reboot" no_reboot
}

s_flapping() {
    i=0
    while [ $i -lt 4 ]; do
        stub ping 'exit 2'
        runs 4
        stub ping 'exit 0'
        run
        i=$((i + 1))
    done
    expect "exit codes" codes_are "1 1 1 1 0 1 1 1 1 0 1 1 1 1 0 1 1 1 1 0"
    expect "no reboot" no_reboot
    expect "near misses logged" events_have 'recovered after 4 failed runs'
}

s_stale_streak() {
    stub ping 'exit 2'
    echo "4 $(($(date +%s) - 900))" >"$T/state/fails"
    run
    expect "exit code" codes_are "1"
}

s_overlap() {
    stub pfctl "$(hang)"
    (run PF_TIMEOUT=4) &
    sleep 1
    run PF_TIMEOUT=4
    expect "second run refused" codes_are "75"
    wait
    expect "one pfctl only" count_is pfctl 1
}

s_stale_lock() {
    mkdir "$T/state/lock"
    echo "999999 0" >"$T/state/lock/owner"
    run
    expect "exit code" codes_are "0"
    expect "probed" count_is "pfctl -si" 1
}

s_reboot_limit() {
    stub pfctl "$(hang)"
    now=$(date +%s)
    printf '%s a\n%s b\n' $((now - 7200)) $((now - 3600)) >"$T/persist/reboots"
    runs 6
    expect "exit codes" codes_are "1 1 1 1 3 3"
    expect "no reboot" no_reboot
    expect "no new record" history_lines 2
    expect "one diagnostics" diags_are 1
    expect "event" events_have 'reboot limit reached'
}

s_limit_expired() {
    stub ping 'exit 2'
    now=$(date +%s)
    printf '%s a\n%s b\n' $((now - 90000)) $((now - 87000)) >"$T/persist/reboots"
    runs 5
    expect "exit codes" codes_are "1 1 1 1 4"
    expect "recorded" history_lines 3
}

s_limit_counts_across_reboots() {
    stub ping 'exit 2'
    i=0
    while [ $i -lt 3 ]; do
        rm -rf "$T/state" # the RAM disk after a reboot
        mkdir "$T/state"
        runs 5
        i=$((i + 1))
        sleep 1
    done
    expect "exit codes" codes_are "1 1 1 1 4 1 1 1 1 4 1 1 1 1 3"
    expect "two records" history_lines 2
}

s_disabled() {
    stub pfctl "$(hang)"
    : >"$T/persist/disabled"
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    expect "nothing probed" count_is pfctl 0
    expect "no reboot" no_reboot
}

s_log_only() {
    stub ping 'exit 2'
    ARMED_FLAG=no
    runs 7
    expect "exit codes" codes_are "1 1 1 1 2 2 2"
    expect "no reboot" no_reboot
    expect "no record" history_lines 0
    expect "kernel watchdog untouched" count_is watchdog 0
    expect "one diagnostics" diags_are 1
    expect "event" events_have 'LOG-ONLY, would reboot: targets'
}

s_armed_by_file() {
    stub ping 'exit 2'
    ARMED_FLAG=no
    : >"$T/persist/armed"
    runs 5
    expect "exit codes" codes_are "1 1 1 1 4"
}

s_reboot_hangs() {
    stub pfctl "$(hang)"
    stub rc.reboot "$(hang)"
    stub reboot "$(hang)"
    runs 5
    expect "exit codes" codes_are "1 1 1 1 4"
    expect "rc.reboot tried" count_is rc.reboot 1
    expect "reboot, -q, -qn tried" count_is "reboot" 3
    expect "-qn tried" grep -qx 'reboot -qn' "$T/calls"
    expect "panic tried" count_is "sysctl debug.kdb.panic=1" 1
    expect "reported" events_have 'still running after every reboot step'
}

s_reboot_kills_with_sigterm() {
    stub ping 'exit 2'
    # reboot(8) signals every process: the script must survive to escalate.
    # shellcheck disable=SC2016
    stub rc.reboot 'kill -TERM "$PPID"'
    runs 5
    expect "exit codes" codes_are "1 1 1 1 4"
    expect "escalated" count_is "reboot" 3
}

s_diagnostics_hang() {
    stub ping 'exit 2'
    stub procstat "$(hang)"
    stub dmesg "$(hang)"
    runs 5 DIAG_TIMEOUT=1
    expect "exit codes" codes_are "1 1 1 1 4"
    expect "timeouts noted" grep -q 'dmesg (exit 124)' "$T"/persist/diag-*.txt
    expect "later sections collected" grep -q 'interrupts (exit 0)' "$T"/persist/diag-*.txt
}

s_cannot_record() {
    stub ping 'exit 2'
    mkdir "$T/persist/reboots" # unreadable as a history: counts as limit reached
    runs 5
    expect "exit codes" codes_are "1 1 1 1 3"
    expect "no reboot" no_reboot
}

s_write_fails() {
    stub ping 'exit 2'
    ln -s /nonexistent/dir/file "$T/persist/reboots"
    runs 5
    expect "exit codes" codes_are "1 1 1 1 5"
    expect "no reboot" no_reboot
}

s_boot_grace() {
    stub pfctl "$(hang)"
    stub sysctl "echo \"{ sec = $(($(date +%s) - 60)), usec = 0 } x\""
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    expect "no reboot" no_reboot
}

s_upgrade_running() {
    stub ping 'exit 2'
    stub pgrep 'exit 0'
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    echo "$(($(date +%s) - 7200))" >"$T/state/upgrade"
    codes=
    run
    expect "hung upgrade no longer blocks" codes_are "1"
}

s_pfctl_error_not_counted() {
    stub pfctl 'exit 1'
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
}

s_forward_recorded_only() {
    runs 6
    expect "exit codes" codes_are "0 0 0 0 0 0"
    expect "samples" grep -q ' 0$' "$T/state/fwd.log"
}

s_forward_stalled() {
    runs 6 FWD_MIN=10
    expect "exit codes" codes_are "0 1 1 1 1 4"
    expect "reason" events_have 'rebooting: forward'
}

s_broken_conf() {
    echo 'TARGETS="unterminated' >"$T/persist/watchdog.conf"
    stub ping 'exit 2'
    run
    expect "still runs" codes_are "1"
}

s_conf_applies() {
    echo 'FAIL_THRESHOLD=2' >"$T/persist/watchdog.conf"
    stub ping 'exit 2'
    runs 2
    expect "exit codes" codes_are "1 4"
}

# The settings in use on the router, armed by the flag file as there.
s_deployed_conf() {
    cp "$HERE/watchdog.conf" "$T/persist/watchdog.conf"
    : >"$T/persist/armed"
    ARMED_FLAG=no
    stub ping 'exit 2'
    runs 14
    expect "no reboot before 15 failures" no_reboot
    stub ping 'exit 0'
    run
    stub ping 'exit 2'
    runs 14
    expect "one healthy run starts the count again" no_reboot
    run
    expect "rebooted at 15" count_is rc.reboot 1
    sleep 1
    rm -rf "$T/state"
    mkdir "$T/state"
    runs 15
    expect "no second reboot in 24 h" count_is rc.reboot 1
    expect "recorded" history_lines 1
    m14="1 1 1 1 1 1 1 1 1 1 1 1 1 1"
    expect "exit codes" codes_are "$m14 0 $m14 4 $m14 3"
}

SCENARIOS=$(sed -n 's/^s_\([a-z_]*\)() {$/\1/p' "$0")
start=$(date +%s)
for s in $SCENARIOS; do
    (
        setup "$s"
        codes=
        "s_$s"
        if [ "$ok" -eq 1 ]; then verdict=PASS; else verdict=FAIL; fi
        printf '%s  %-30s exit: %s\n' "$verdict" "$s" "$codes" >"$T/summary"
    ) &
done
wait

failed=0
total=0
for s in $SCENARIOS; do
    total=$((total + 1))
    if [ -r "$ROOT/$s/summary" ]; then cat "$ROOT/$s/summary"; else echo "FAIL  $s (no summary)"; fi
    if ! grep -q '^PASS' "$ROOT/$s/summary" 2>/dev/null; then
        failed=$((failed + 1))
        cat "$ROOT/$s/result" 2>/dev/null
        tail -n 5 "$ROOT/$s/out" 2>/dev/null
    fi
done
echo "$((total - failed))/$total passed in $(($(date +%s) - start)) s"
[ "$failed" -eq 0 ]
