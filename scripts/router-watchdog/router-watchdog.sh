#!/bin/sh
# Watchdog for the pfSense router. Runs on the router (FreeBSD /bin/sh), once a minute from cron.
# Runbook: docs/network/router-watchdog.md
#
# A run fails when one of these holds:
#   pf       a pfctl query does not finish within PF_TIMEOUT
#   targets  every local target is unreachable while LINK_IF has carrier
#   forward  fewer than FWD_MIN packets were forwarded since the last run (off unless FWD_MIN is set)
# After FAIL_THRESHOLD consecutive failed runs it saves diagnostics and reboots. It only logs until
# it is armed. Neither the WAN nor anything that may lose power on its own belongs in TARGETS.
#
# Exit status: 0 healthy or skipped, 1 failed run, 2 would reboot (log-only), 3 reboot limit,
# 4 reboot started but still running, 5 reboot not recorded, 75 another run holds the lock.

set -u
PATH=${WD_PATH:-/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin}
export PATH
umask 077

PERSIST_DIR=${PERSIST_DIR:-/cf/conf/router-watchdog}
CONF_FILE=${CONF_FILE:-$PERSIST_DIR/watchdog.conf}
STATE_DIR=${STATE_DIR:-/var/run/router-watchdog}
LOG_DIR=${LOG_DIR:-/var/log}

ARMED=${ARMED:-no}
TARGETS=${TARGETS-"192.168.76.8 192.168.86.100 192.168.86.130"}
LINK_IF=${LINK_IF-igb1}
FWD_MIN=${FWD_MIN-}
FWD_MIN_INTERVAL=${FWD_MIN_INTERVAL:-30}

FAIL_THRESHOLD=${FAIL_THRESHOLD:-5}
MAX_GAP=${MAX_GAP:-300}
MAX_REBOOTS=${MAX_REBOOTS:-2}
GRACE=${GRACE:-600}
NEAR_MISS=${NEAR_MISS:-3}

TICK=${TICK:-1}
PF_TIMEOUT=${PF_TIMEOUT:-20}
PING_TIMEOUT=${PING_TIMEOUT:-5}
PING_COUNT=${PING_COUNT:-3}
CMD_TIMEOUT=${CMD_TIMEOUT:-10}
DIAG_TIMEOUT=${DIAG_TIMEOUT:-20}
DIAG_BUDGET=${DIAG_BUDGET:-120}
DIAG_COOLDOWN=${DIAG_COOLDOWN:-3600}
DIAG_KEEP=${DIAG_KEEP:-5}
SECT_LINES=${SECT_LINES:-500}
LOCK_STALE=${LOCK_STALE:-1200}
UPGRADE_PATTERN=${UPGRADE_PATTERN-pfSense-upgrade}
UPGRADE_MAX=${UPGRADE_MAX:-3600}

RC_REBOOT=${RC_REBOOT-/etc/rc.reboot}
RC_REBOOT_WAIT=${RC_REBOOT_WAIT:-120}
REBOOT_WAIT=${REBOOT_WAIT:-90}
FORCE_WAIT=${FORCE_WAIT:-30}
KERNEL_WD_SECS=${KERNEL_WD_SECS-512}
KILL9=${KILL9:-kill -9}

log() {
    logger -t router-watchdog -- "$*" 2>/dev/null
    if [ -n "${DEBUG:-}" ]; then echo "router-watchdog: $*" >&2; fi
}

if [ -r "$CONF_FILE" ]; then
    if sh -n "$CONF_FILE" 2>/dev/null; then
        # shellcheck source=/dev/null
        . "$CONF_FILE"
    else
        log "syntax error in $CONF_FILE, ignoring it"
    fi
fi

HISTORY=$PERSIST_DIR/reboots
EVENTS=$PERSIST_DIR/events.log
LOCK_DIR=$STATE_DIR/lock

now() { date +%s; }

# probe NAME SECONDS OUTFILE COMMAND...
# Runs COMMAND in the background and never waits for it longer than SECONDS: a process in
# uninterruptible sleep cannot be killed, so it is remembered and not started again while it lives.
# Returns the command's status, or 124 if it did not finish.
probe() {
    p_name=$1
    p_secs=$2
    p_out=$3
    shift 3
    p_stuck=$STATE_DIR/stuck.$p_name
    if [ -f "$p_stuck" ]; then
        read -r p_old p_comm <"$p_stuck"
        if [ -n "$p_old" ] && kill -0 "$p_old" 2>/dev/null &&
            [ "$(ps -o comm= -p "$p_old" 2>/dev/null)" = "$p_comm" ]; then
            return 124
        fi
        rm -f "$p_stuck"
    fi
    "$@" </dev/null >"$p_out" 2>&1 &
    p_pid=$!
    p_end=$(($(now) + p_secs))
    while kill -0 "$p_pid" 2>/dev/null; do
        if [ "$(now)" -ge "$p_end" ]; then
            # Where it hangs is the best clue to the root cause. Never wait for these either.
            ps -o state= -o mwchan= -p "$p_pid" >"$STATE_DIR/hung.$p_name" 2>&1
            procstat -kk "$p_pid" >>"$STATE_DIR/hung.$p_name" 2>&1 &
            sleep "$TICK"
            $KILL9 "$p_pid" 2>/dev/null
            sleep "$TICK"
            if kill -0 "$p_pid" 2>/dev/null; then
                echo "$p_pid $(ps -o comm= -p "$p_pid" 2>/dev/null)" >"$p_stuck"
            fi
            return 124
        fi
        sleep "$TICK"
    done
    wait "$p_pid"
}

# One line to syslog and to the bounded persistent event log. Only for state changes.
event() {
    log "$*"
    # shellcheck disable=SC2016
    probe event "$CMD_TIMEOUT" /dev/null sh -c '
        mkdir -p "$1" && echo "$2" >>"$3" || exit 1
        if [ "$(wc -l <"$3")" -gt 200 ]; then tail -n 150 "$3" >"$3.tmp" && mv "$3.tmp" "$3"; fi
    ' sh "$PERSIST_DIR" "$(date '+%Y-%m-%d %H:%M:%S') $*" "$EVENTS"
}

lock_held() {
    l_pid=
    l_ts=0
    if [ ! -r "$LOCK_DIR/owner" ]; then sleep "$TICK"; fi
    if [ -r "$LOCK_DIR/owner" ]; then read -r l_pid l_ts <"$LOCK_DIR/owner"; fi
    [ -n "$l_pid" ] && kill -0 "$l_pid" 2>/dev/null || return 1
    case $(ps -o command= -p "$l_pid" 2>/dev/null) in
    *router-watchdog*) ;;
    *) return 1 ;; # the PID was reused
    esac
    if [ $(($(now) - ${l_ts:-0})) -lt "$LOCK_STALE" ]; then return 0; fi
    log "run $l_pid is stuck, taking over its lock"
    $KILL9 "$l_pid" 2>/dev/null
    return 1
}

take_lock() {
    if ! mkdir "$LOCK_DIR" 2>/dev/null; then
        if lock_held; then return 1; fi
        rm -rf "$LOCK_DIR"
        mkdir "$LOCK_DIR" 2>/dev/null || return 1
    fi
    echo "$$ $(now)" >"$LOCK_DIR/owner"
    trap 'rm -rf "$LOCK_DIR"' EXIT
}

reset_fails() { rm -f "$STATE_DIR/fails" "$STATE_DIR"/hung.*; }

pf_probe() {
    if [ "$pf_state" = hung ]; then return; fi
    q_name=$1
    shift
    probe "$q_name" "$PF_TIMEOUT" /dev/null pfctl "$@"
    q_rc=$?
    if [ "$q_rc" -eq 124 ]; then
        pf_state=hung
    elif [ "$q_rc" -ne 0 ]; then
        log "pfctl $* exited $q_rc (not counted)"
    fi
}

# The same queries the pfSense graph updater makes.
check_pf() {
    pf_state=ok
    pf_probe pf-info -si
    pf_probe pf-states -ss
    if [ -n "$LINK_IF" ]; then pf_probe pf-iface -vvsI -i "$LINK_IF"; fi
}

check_targets() {
    tg_state=off
    # shellcheck disable=SC2086
    set -- $TARGETS
    if [ $# -lt 2 ]; then
        log "fewer than two targets configured, target check is off"
        return
    fi
    for t in "$@"; do
        probe "ping-$t" $((PING_TIMEOUT + 2)) /dev/null ping -n -q -c "$PING_COUNT" -t "$PING_TIMEOUT" "$t"
        case $? in
        0)
            tg_state=ok
            return
            ;;
        126 | 127)
            log "cannot run ping"
            return
            ;;
        esac
    done
    tg_state=down
    # A dead switch or cable is not something a router reboot fixes.
    if [ -n "$LINK_IF" ] && probe link "$CMD_TIMEOUT" "$STATE_DIR/link" ifconfig "$LINK_IF"; then
        if grep -q 'status:' "$STATE_DIR/link" && ! grep -q 'status: active' "$STATE_DIR/link"; then
            tg_state=link-down
            log "all targets down but $LINK_IF has no carrier (not counted)"
        fi
    fi
}

# Forwarded packets between runs: sees a router that answers ping but no longer routes.
check_forward() {
    fwd_state=ok
    fwd_delta=-
    probe ipstat "$CMD_TIMEOUT" "$STATE_DIR/ipstat" netstat -s -p ip || return 0
    f_cur=$(awk '/packets forwarded/ { print $1; exit }' "$STATE_DIR/ipstat")
    case $f_cur in '' | *[!0-9]*) return 0 ;; esac
    f_prev=
    f_ts=0
    if [ -r "$STATE_DIR/fwd" ]; then read -r f_prev f_ts <"$STATE_DIR/fwd"; fi
    echo "$f_cur $NOW" >"$STATE_DIR/fwd"
    if [ -n "$f_prev" ] && [ "$f_cur" -ge "$f_prev" ] &&
        [ $((NOW - f_ts)) -ge "$FWD_MIN_INTERVAL" ] && [ $((NOW - f_ts)) -le "$MAX_GAP" ]; then
        fwd_delta=$((f_cur - f_prev))
        echo "$NOW $fwd_delta" >>"$STATE_DIR/fwd.log"
        # Two weeks of samples, on the RAM disk.
        if [ "$(wc -l <"$STATE_DIR/fwd.log")" -gt 21000 ]; then
            tail -n 20160 "$STATE_DIR/fwd.log" >"$STATE_DIR/fwd.tmp" && mv "$STATE_DIR/fwd.tmp" "$STATE_DIR/fwd.log"
        fi
        if [ -n "$FWD_MIN" ] && [ "$fwd_delta" -lt "$FWD_MIN" ]; then fwd_state=stalled; fi
    fi
}

sect() {
    x_name=$1
    shift
    if [ "$(now)" -ge "$d_end" ]; then return; fi
    x_tmp=$STATE_DIR/sect.$x_name
    probe "diag-$x_name" "$DIAG_TIMEOUT" "$x_tmp" "$@"
    x_rc=$?
    {
        printf '\n===== %s (exit %s) =====\n' "$x_name" "$x_rc"
        tail -n "$SECT_LINES" "$x_tmp"
    } >"$STATE_DIR/sect.out" 2>/dev/null
    rm -f "$x_tmp"
    # Appended one by one, so that a reset half way keeps what was already collected.
    # shellcheck disable=SC2016
    probe append "$CMD_TIMEOUT" /dev/null sh -c 'mkdir -p "$3" && cat "$1" >>"$2"' \
        sh "$STATE_DIR/sect.out" "$d_file" "$PERSIST_DIR"
}

diagnostics() {
    echo "$NOW" >"$STATE_DIR/last_diag"
    d_file=$PERSIST_DIR/diag-$(date +%Y%m%d-%H%M%S).txt
    d_end=$(($(now) + DIAG_BUDGET))
    sect summary echo "reason: $reason; forwarded since last run: $fwd_delta"
    sect uptime uptime
    # shellcheck disable=SC2016
    sect timed-out sh -c 'for f in "$1"/hung.*; do echo "-- ${f##*/}"; tail -n 20 "$f"; done' sh "$STATE_DIR"
    sect ps ps -axHo pid,ppid,state,mwchan,time,command
    sect kernel-stacks procstat -kk -a
    sect dmesg dmesg
    if [ "$pf_state" = ok ]; then sect pfctl-si pfctl -si; fi
    sect mbufs netstat -m
    sect ip-stats netstat -s -p ip
    sect netisr netstat -Q
    sect interrupts vmstat -i
    sect top top -b -a -S -H -d 1 60
    sect ifconfig ifconfig -a
    sect routes netstat -rn
    sect arp arp -an
    for f in system gateways ppp routing resolver; do
        sect "log-$f" tail -n 100 "$LOG_DIR/$f.log"
    done
    sect zones vmstat -z
    # shellcheck disable=SC2016
    probe prune "$CMD_TIMEOUT" /dev/null sh -c '
        keep=$2
        set -- "$1"/diag-*.txt
        while [ $# -gt "$keep" ]; do rm -f "$1"; shift; done
    ' sh "$PERSIST_DIR" "$DIAG_KEEP"
}

# Reboots recorded within 24 h of now, on either side in case the clock was wrong.
recent_reboots() {
    r_count=0
    if [ ! -e "$HISTORY" ]; then return; fi
    if [ ! -f "$HISTORY" ] || [ ! -r "$HISTORY" ]; then
        r_count=$MAX_REBOOTS
        return
    fi
    while read -r r_ts _; do
        case $r_ts in '' | *[!0-9]*) continue ;; esac
        r_age=$((NOW - r_ts))
        if [ "$r_age" -lt 0 ]; then r_age=$((-r_age)); fi
        if [ "$r_age" -lt 86400 ]; then r_count=$((r_count + 1)); fi
    done <"$HISTORY"
}

record_reboot() {
    # shellcheck disable=SC2016
    probe record "$CMD_TIMEOUT" /dev/null sh -c 'mkdir -p "$1" && echo "$2" >>"$3"' \
        sh "$PERSIST_DIR" "$NOW $reason" "$HISTORY" || return 1
    probe sync "$CMD_TIMEOUT" /dev/null sync
    grep -q "^$NOW " "$HISTORY" 2>/dev/null
}

# FreeBSD software watchdog: the kernel resets by itself if the reboot never happens. It needs no
# userland or filesystem, and reboot(8) killing this script does not disarm it.
arm_kernel_watchdog() {
    if [ -z "$KERNEL_WD_SECS" ]; then return; fi
    probe kernel-wd "$CMD_TIMEOUT" /dev/null watchdog -t "$KERNEL_WD_SECS" ||
        event "could not arm the kernel watchdog"
}

step() {
    s_wait=$1
    shift
    log "trying: $*"
    "$@" </dev/null >/dev/null 2>&1 &
    sleep "$s_wait"
}

do_reboot() {
    if ! record_reboot; then
        log "cannot record the reboot in $HISTORY, NOT rebooting"
        exit 5
    fi
    arm_kernel_watchdog
    # reboot(8) sends SIGTERM to everything; stay alive to escalate if it then hangs.
    trap '' HUP INT TERM
    event "rebooting: $reason"
    diagnostics
    arm_kernel_watchdog
    if [ -n "$RC_REBOOT" ] && [ -x "$RC_REBOOT" ]; then step "$RC_REBOOT_WAIT" "$RC_REBOOT"; fi
    step "$REBOOT_WAIT" reboot
    step "$FORCE_WAIT" reboot -q
    step "$FORCE_WAIT" reboot -qn
    step "$FORCE_WAIT" sysctl debug.kdb.panic=1
    event "still running after every reboot step, waiting for the kernel watchdog"
    exit 4
}

main() {
    mkdir -p "$STATE_DIR" || exit 1
    take_lock || exit 75

    if [ -e "$PERSIST_DIR/disabled" ]; then
        reset_fails
        exit 0
    fi

    NOW=$(now)
    boot=$(sysctl -n kern.boottime 2>/dev/null | sed -n 's/^{ sec = \([0-9]*\),.*/\1/p')
    if [ -z "$boot" ]; then
        log "cannot read the boot time, doing nothing"
        exit 0
    fi
    if [ $((NOW - boot)) -lt "$GRACE" ]; then
        reset_fails
        exit 0
    fi

    # Never reboot in the middle of a firmware upgrade, but do not wait for a hung one forever.
    if [ -n "$UPGRADE_PATTERN" ] && pgrep -f "$UPGRADE_PATTERN" >/dev/null 2>&1; then
        if [ ! -r "$STATE_DIR/upgrade" ]; then echo "$NOW" >"$STATE_DIR/upgrade"; fi
        read -r up_since <"$STATE_DIR/upgrade"
        if [ $((NOW - up_since)) -lt "$UPGRADE_MAX" ]; then
            reset_fails
            exit 0
        fi
    else
        rm -f "$STATE_DIR/upgrade"
    fi

    check_pf
    check_targets
    check_forward

    fails=0
    last=0
    if [ -r "$STATE_DIR/fails" ]; then read -r fails last <"$STATE_DIR/fails"; fi
    if [ $((NOW - last)) -gt "$MAX_GAP" ]; then fails=0; fi

    reason=
    if [ "$pf_state" = hung ]; then reason="pf"; fi
    if [ "$tg_state" = down ]; then reason="${reason:+$reason,}targets"; fi
    if [ "$fwd_state" = stalled ]; then reason="${reason:+$reason,}forward"; fi
    echo "time=$NOW pf=$pf_state targets=$tg_state forwarded=$fwd_delta" >"$STATE_DIR/last"

    if [ -z "$reason" ]; then
        if [ "$fails" -ge "$NEAR_MISS" ]; then event "recovered after $fails failed runs"; fi
        reset_fails
        exit 0
    fi

    fails=$((fails + 1))
    echo "$fails $NOW" >"$STATE_DIR/fails"
    log "failed run $fails/$FAIL_THRESHOLD: $reason"
    if [ "$fails" -lt "$FAIL_THRESHOLD" ]; then exit 1; fi

    last_diag=0
    if [ -r "$STATE_DIR/last_diag" ]; then read -r last_diag <"$STATE_DIR/last_diag"; fi

    if [ "$ARMED" != yes ] && [ ! -e "$PERSIST_DIR/armed" ]; then
        if [ $((NOW - last_diag)) -ge "$DIAG_COOLDOWN" ]; then
            event "LOG-ONLY, would reboot: $reason"
            diagnostics
        fi
        exit 2
    fi

    recent_reboots
    if [ "$r_count" -ge "$MAX_REBOOTS" ]; then
        if [ $((NOW - last_diag)) -ge "$DIAG_COOLDOWN" ]; then
            event "reboot limit reached ($r_count in 24 h), not rebooting: $reason"
            diagnostics
        fi
        exit 3
    fi

    do_reboot
}

main
