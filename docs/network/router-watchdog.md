# Router watchdog

[`scripts/router-watchdog/router-watchdog.sh`](../../scripts/router-watchdog/router-watchdog.sh) runs
on the pfSense router every minute and reboots it when it has stopped working, as in the
[outage of 2027-01-01](../troubleshooting/router-wedge-battery-failsafe-outage.md). It is installed by
hand: pfSense is not managed in git. It only logs until it is armed.

**Status:** installed and armed on 2027-01-01 with the conservative settings in
[`watchdog.conf`](../../scripts/router-watchdog/watchdog.conf): 15 failed runs in a row (about 15 minutes) and
at most one reboot in 24 h. The simulated failure passed in log-only mode; a real watchdog reboot has not
happened yet.

## Detection

A run fails when one of these holds. Consecutive failed runs trigger the action: 15 as deployed, 5 by
default. One healthy run starts the count again.

| Signal | Fails when | Would it have caught 2027-01-01? |
|--------|------------|----------------------------------|
| `pf` | `pfctl -si`, `pfctl -ss` or `pfctl -vvsI -i igb1` does not finish in 20 s (the queries of the graph updater) | Yes, if the graph updater was stuck on `pfctl`, which is inferred |
| `targets` | All local targets fail to answer ping while `igb1` has carrier | Unknown. Routing between VLANs failed, but nothing shows whether the router could still ping an attached device. Renewed DHCP leases prove nothing: Kea bypasses `pf` |
| `forward` | Fewer than `FWD_MIN` packets forwarded since the last run | Yes in principle, as routing had stopped. Off until `FWD_MIN` is set: the samples are only recorded |

The third signal covers a router that answers `pfctl` and ping but no longer routes. Enable it after
reviewing the samples.

Default targets are AP `limonero` (LAN), `cz-taw1b` and the Shelly EM (IoT VLAN). Never add the WAN,
a server, the GS724T, AP `cerezo` or anything behind them: they can lose power on their own. All
targets hang from the small switch on `igb1`. If it loses power the carrier check stops the reboot;
if it stays powered but stops forwarding, the router reboots, at most once a day.

Checked on 2027-01-01: with the GS724T off all morning, the three targets still renewed their DHCP leases.
They are not independent, though: `cz-taw1b` and the Shelly EM use the Wi-Fi of `limonero`. If `limonero`
dies they should roam to `cerezo` (not tested); if they do not, the router reboots needlessly, at most
once a day.

## Action

1. Record the reboot in `/cf/conf/router-watchdog/reboots`. No record means no reboot. At most
   `MAX_REBOOTS` in 24 h (1 as deployed).
2. Arm the FreeBSD software watchdog (`watchdog -t 512`), so the kernel resets even if nothing below
   finishes.
3. Save diagnostics to `/cf/conf/router-watchdog/diag-*.txt` (last five), including kernel stacks.
4. Try `/etc/rc.reboot` (which also saves logs, RRD and DHCP leases), `reboot`, `reboot -q`,
   `reboot -qn`, then a forced panic. The last two skip cleanup. The root filesystem is ZFS, so this is
   comparable to the manual power cycle: the last seconds of writes can be lost, not consistency.

Nothing happens in the first 10 minutes after boot, while `pfSense-upgrade` runs (up to 1 h), or while
the disable file exists. Opening the pfSense dashboard also starts a short `pfSense-upgrade` version check,
which resets the failure count: close the dashboard during tests and while diagnosing a hang.

## Install

1. System > Package Manager > Available Packages: install **Filer**. **Cron** is already installed.
   Both keep their settings in `config.xml`, so they survive upgrades and come back with a config
   restore.
2. In Filer, add a file: path `/usr/local/bin/router-watchdog.sh`, permissions `0755`, content of the
   script, no command to run. pfSense trims the final newline, which is harmless, so compare with the
   script without it:

   ```sh
   printf %s "$(cat scripts/router-watchdog/router-watchdog.sh)" | sha256sum
   ssh pfsense.grigri 'sha256 -q /usr/local/bin/router-watchdog.sh'
   ```

3. Run it once by hand. Expected: exit status 0 and `pf=ok targets=ok`.

   ```sh
   ssh pfsense.grigri '/usr/local/bin/router-watchdog.sh; echo $?; cat /var/run/router-watchdog/last'
   ```

4. Services > Cron > Add: minute, hour, day, month and weekday `*`, user `root`, command
   `/usr/local/bin/router-watchdog.sh >/dev/null 2>&1`.

Optional settings go in `/cf/conf/router-watchdog/watchdog.conf` as shell assignments, for example
`TARGETS="192.168.76.8 192.168.86.100"` or `FWD_MIN=100`. This file and the `armed` flag are not part
of `config.xml`: after a reinstall the watchdog is back in log-only mode with the defaults.

After every upgrade or restore, check that the script and the cron job are still there.

## Test in log-only mode

**Disarm first** (`rm /cf/conf/router-watchdog/armed`), or this reboots the router. Point it at two unused
addresses, wait seven minutes, then restore the deployed settings and arm it again (see [Arm](#arm)):

```sh
ssh pfsense.grigri 'mkdir -p /cf/conf/router-watchdog
  echo "TARGETS=\"192.168.76.253 192.168.86.253\"" > /cf/conf/router-watchdog/watchdog.conf'
# after seven minutes
ssh pfsense.grigri 'cd /cf/conf/router-watchdog && cat events.log && ls diag-*; rm watchdog.conf'
```

Expected: `LOG-ONLY, would reboot: targets`, one diagnostics file and no reboot.

Optional, in a maintenance window, because it **resets the router**: `ssh pfsense.grigri watchdog -t 64`
checks that the kernel watchdog works. Expect a reset after about a minute and a crash report in the web
UI. `watchdog -t 0` cancels it before it fires.

## Arm

Copy the deployed settings, then create the flag. Nothing reboots at that moment:

```sh
ssh pfsense.grigri 'mkdir -p /cf/conf/router-watchdog && cat > /cf/conf/router-watchdog/watchdog.conf' \
  < scripts/router-watchdog/watchdog.conf
ssh pfsense.grigri 'touch /cf/conf/router-watchdog/armed'   # disarm: rm the file
```

Review false alarms and the forwarded-packet samples from time to time, first around 2027-01-15, and then
decide on `FWD_MIN`:

```sh
ssh pfsense.grigri 'cat /cf/conf/router-watchdog/events.log
  grep router-watchdog /var/log/system.log | tail -n 30
  sort -k2n /var/run/router-watchdog/fwd.log | head'
```

The forwarded-packet samples and the system log are on the RAM disk and start again at each boot.

## Maintenance

Before a pfSense upgrade, or any work that stops routing or cuts the targets, such as unplugging AP
`limonero` or the small switch (not needed for the servers or the GS724T):

```sh
ssh pfsense.grigri 'mkdir -p /cf/conf/router-watchdog && touch /cf/conf/router-watchdog/disabled'   # afterwards: rm the file
```

## After a watchdog reboot

Read `events.log` and the newest `diag-*.txt` in `/cf/conf/router-watchdog/`. The sections `timed-out`
and `kernel-stacks` show where a process was stuck. A forced panic also leaves a crash report. These
files contain public addresses and MAC addresses: do not commit or paste them.

## Uninstall

Delete the cron job and the Filer entry, then:

```sh
ssh pfsense.grigri 'rm -rf /usr/local/bin/router-watchdog.sh /cf/conf/router-watchdog /var/run/router-watchdog'
```

## Tests

`scripts/router-watchdog/test.sh` runs the script with stubbed router commands, scenarios in parallel.
