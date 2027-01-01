# Router wedge and battery failsafe deadlock (2027-01-01)

Wiring, failure effects and the status of the improvements are in
[Power topology](../hardware/power-topology.md).

## Problem

The router stopped routing, and about four hours later the servers, the GS724T switch and the AP
`cerezo` lost power. Times are local (UTC+1), on 2027-01-01.

| Time | Event | Confidence |
|------|-------|------------|
| 03:10 | Router stops routing WAN and inter-VLAN traffic, while powered (previous boot 2026-07-02) | observed |
| ~03:18 | The battery plug's ESPHome failsafe opens its relay | inferred from the firmware logic and the plug energy counter; there is no plug log |
| 07:04 | Servers, GS724T and `cerezo` lose power together | observed |
| 18:03 | Manual router reboot; routing works again, PPPoE up at 18:04 | observed |
| 18:18:52 | GS724T boots (web UI uptime), on a different outlet from now on | observed |
| 18:19 | Servers boot | observed |
| 18:21 | Home Assistant back | observed |
| 18:23 | Battery charging | observed |

House mains did not fail: the Shelly EM had 15.8 days of uptime. The heat pump drew a steady 600-800 W
and the contracted power was not exceeded.

## Root Cause

1. The router wedged. A packet filter or network stack hang fits best (inferred). Its root cause cannot
   be recovered, because `/var` is a RAM disk.
2. Home Assistant lost the "Battery" smart plug, in another VLAN, and after 5 minutes the plug cut the
   battery's AC input. This was the firmware before 1.2; for the current behaviour see
   [AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe).
3. The battery was at its 20 % floor and now fed a ~255 W load from its backup outlet. The estimated
   run-out, 06:40-07:20, matches the 07:04 power loss.
4. Deadlock: the relay closed again only when Home Assistant returned, and Home Assistant ran on the
   servers that the battery fed.

Unresolved:

- Why the router wedged.
- The battery reported 11 % SOC afterwards, although the run-out fits about 0 %.
- A backup output off/on at about 18:26, of unknown origin.

## How to Diagnose

- **Router:** powered but not routing, with devices in other VLANs unreachable from Home Assistant.
  Before rebooting it, save whatever `/var/log` holds: the RAM disk does not survive.
- **Power or only network:** compare uptimes. GS724T web UI, Shelly EM status page, and
  `node_boot_time_seconds` in Prometheus for the servers.
- **Failsafe trip:** the plug energy counter stops growing while the battery keeps serving its backup
  load (`sensor.venus_ac_offgrid_power`, `sensor.venus_battery_soc`). These histories have a gap once
  Home Assistant is down.

## Fix / Workaround

- Reboot the router.
- If the servers are on the backup outlet and the battery is empty, restore the battery's AC input by
  hand (power-cycle the plug, then press its button), or move the servers to another outlet.
- Provisional state: the servers and the GS724T were moved off the backup outlet. They may return to it;
  the [failsafe tests](../deployment/battery-optimizer.md#failsafe-test) are deferred by the owner, so the
  plug's trip and re-close are untested on the real battery.
- [Fixes](../hardware/power-topology.md#proposed-improvements): plug firmware 1.2 is on the plug; the
  [router watchdog](../network/router-watchdog.md) is prepared, not installed; the hourly router log
  backup is planned, not applied; the outside alert was rejected.
