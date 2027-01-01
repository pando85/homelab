# Power topology

What powers what in the homelab, what fails when each element fails, and what is proposed to improve
it. Written after the
[outage of 2027-01-01](../troubleshooting/router-wedge-battery-failsafe-outage.md), which has the
timeline and root cause.

Confidence levels used on this page:

- **owner**: confirmed by the owner.
- **documented**: already recorded elsewhere in this repository.
- **observed**: seen in logs, metrics or device uptimes.
- **inferred**: deduced from logs, metrics or documentation, not checked physically.
- **unknown**: nobody has checked; see [To confirm](#to-confirm).

## Topology

In the two power diagrams, boxes are power feeds and devices, arrows are power, and dotted arrows are
inferred or unknown. Network cabling is shown separately under [Network path](#network-path).

### Before the outage of 2027-01-01

```mermaid
flowchart TD
    grid["Grid"] --> meter["Smart meter<br/>cuts on over-consumption"]
    meter --> panel["Electrical panel"]
    panel --> brr["Router's own breaker"]
    brr --> router["Router (pfSense)"]
    panel --> c1["Circuit 1 feed<br/>breaker unknown"]
    c1 --> plug["Smart plug 'Battery'"]
    plug --> venus["Marstek Venus battery<br/>~5.12 kWh"]
    venus --> eps["Battery BACKUP outlet"]
    eps --> prusik["prusik"]
    eps --> grigri["grigri"]
    eps --> sw["GS724T switch"]
    eps -.-> amd["k8s-amd64-1"]
    eps -.-> cerezo["AP cerezo"]
    panel -.-> unk["Mains<br/>outlet and breaker unknown"]
    unk -.-> limonero["AP limonero"]
    unk -.-> taw["cz-taw1b<br/>heat pump controller"]
    unk -.-> usw["Small switch<br/>power source unknown"]
```

### Network path

```mermaid
flowchart LR
    router["Router (pfSense)"] --- usw["Small switch"]
    usw --- sw["GS724T"]
    usw --- limonero["AP limonero"]
    sw --- servers["Servers"]
```

The small switch is supported by LLDP, DHCP leases and the
[network diagram](../network/configuration.md). It exists; its power source is unknown.

### Current state (provisional)

The owner moved the servers and the GS724T off the backup outlet after the outage. They may return to it:
the owner has deferred the [failsafe tests](../deployment/battery-optimizer.md#failsafe-test), so the
plug failsafe's trip and re-close are untested on the real battery.

```mermaid
flowchart TD
    grid["Grid"] --> meter["Smart meter<br/>cuts on over-consumption"]
    meter --> panel["Electrical panel"]
    panel --> brr["Router's own breaker"]
    brr --> router["Router (pfSense)"]
    panel --> c1["Circuit 1 feed<br/>breaker unknown"]
    c1 --> plug["Smart plug 'Battery'"]
    plug --> venus["Marstek Venus battery<br/>~5.12 kWh"]
    venus --> eps["Battery BACKUP outlet<br/>servers and switch removed"]
    panel -.-> new["Provisional outlet<br/>breaker unknown"]
    new --> prusik["prusik"]
    new --> grigri["grigri"]
    new --> sw["GS724T switch"]
    new -.-> amd["k8s-amd64-1"]
    new -.-> cerezo["AP cerezo"]
    panel -.-> unk["Mains<br/>outlet and breaker unknown"]
    unk -.-> limonero["AP limonero"]
    unk -.-> taw["cz-taw1b<br/>heat pump controller"]
    unk -.-> usw["Small switch<br/>power source unknown"]
```

"Circuit 1" is an energy-metering group (everything that is not on the second Shelly EM channel), not
necessarily a single breaker, see
[Battery and circuit 1](../troubleshooting/home-assistant-dashboards.md#battery-and-circuit-1).

## Devices

"Before" is the state before the outage, "now" the provisional one.

| Device | Power source | Circuit / breaker | Confidence | When power returns |
|--------|--------------|-------------------|------------|--------------------|
| Router (pfSense) | Mains, not through the battery | Its own breaker | owner | unknown |
| Marstek Venus battery | AC input through the "Battery" smart plug | Circuit 1 feed; breaker unknown | documented | Inverter returns to Bypass (documented, with the plug relay on) |
| Smart plug "Battery" | Mains | Circuit 1 feed; breaker unknown | documented | Restores the last relay state, on if none was saved; a failsafe trip ends with the relay on; see [AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe) |
| `prusik` | Before: backup outlet. Now: provisional outlet | Before: behind the battery. Now: unknown | owner | Auto power-on unknown |
| `grigri` | Before: backup outlet. Now: provisional outlet | Before: behind the battery. Now: unknown | owner | Auto power-on unknown |
| `k8s-amd64-1` | Same as the other servers (it lost power with them) | unknown | inferred | Auto power-on unknown |
| GS724T switch | Before: backup outlet. Now: provisional outlet | Before: behind the battery. Now: unknown | owner | Starts by itself (inferred) |
| Small switch (between router and GS724T) | Exists; power source unknown | unknown | inferred (LLDP, DHCP leases, network diagram) | Starts by itself (inferred) |
| AP `cerezo` | Appears to share the servers' supply (it lost power with them) | unknown | power loss observed, supply inferred | Starts by itself (inferred) |
| AP `limonero` (on the small switch) | Did not lose power in the outage; source unknown | unknown | observed (no power loss) | Starts by itself (inferred) |
| `cz-taw1b` (heat pump controller) | Did not lose power in the outage; source unknown | unknown | observed (no power loss) | Boots by itself, clock wrong until NTP, see [cz-taw1b](cz-taw1b.md) |
| Shelly EM (house meter) | Mains (it measures at the panel) | unknown | inferred | unknown |
| PiKVM `prusik-ipmi` | unknown | unknown | unknown | unknown |

## Failures

Effects are expected from the topology unless marked otherwise. Most have not been tested. The outage
of 2027-01-01 exercised "Router fails" followed by "Battery empty".

| If this fails | Down before the outage | Down now | Still works |
|---------------|------------------------|----------|-------------|
| Grid outage | Router (so internet and routing between VLANs), mains-only devices | Router, servers, GS724T, `cerezo` (inferred), mains-only devices | Before: servers, GS724T and `cerezo` on battery, until it empties. This has not been tested with the servers. Now: nothing listed on this page, except the battery itself |
| Smart meter cut (over-consumption) | Same as a grid outage | Same as a grid outage | Same as a grid outage. The meter may re-arm later, so what comes back depends on each device's power-on behaviour |
| Router breaker trips | Router | Router | Everything else stays powered; effects as "Router fails" |
| Battery loses AC input only (plug relay off, or its breaker) | Nothing at first; servers, GS724T and `cerezo` once the battery empties | Nothing among the servers | Before: about 8 h for the servers from 50 % charge (documented estimate) |
| Battery empty | With AC input off: servers, GS724T, `cerezo`. With AC input present: unknown whether the backup outlet passes the grid through at empty | Nothing among the servers | Router, `limonero`, `cz-taw1b` |
| Backup outlet stops delivering (battery fault or protection) | Servers, GS724T, `cerezo` (inferred) | Nothing among the servers | Router, small switch, `limonero` (internet over Wi-Fi), `cz-taw1b` |
| Router fails (off, or powered but not routing) | Internet, DNS from the router, routing between VLANs, access to cluster LoadBalancer addresses from other VLANs. Home Assistant loses the devices in other VLANs | Same | Servers stay up and connected to each other through the GS724T. The battery keeps its last command; see [Dependency loop](#dependency-loop) for the AC failsafe |
| Small switch fails | GS724T, servers and `limonero` cut off from the router | Same | Router; Wi-Fi through APs not behind the small switch, if any |
| GS724T fails | Servers cut off from the router and from each other, so the cluster and Home Assistant stop working as a service | Same | Router, internet and `limonero`, which hangs from the small switch |
| Servers down (any of the above) | Home Assistant, battery optimizer, Mosquitto and every cluster service | Same | Router, APs, `cz-taw1b` (powered, but without its MQTT broker). The battery keeps its last command; the plug failsafe opens only while the battery is active |

Alerting runs inside the cluster (Alertmanager, then Telegram), and the `Watchdog` alert is routed to
`null`. No external dead man's switch is recorded in this repository, so a dead cluster or a router
without internet sends no alert.

## Dependency loop

The servers that control the battery were powered by it, and they reach it through the router. The
servers are off the backup outlet now, so the power half of the loop is currently broken. The control
path through the router remains.

```mermaid
flowchart LR
    venus["Venus battery<br/>backup outlet"] -->|"power (before the outage)"| servers["Servers<br/>Home Assistant + battery optimizer"]
    servers -->|"control, via GS724T"| router["Router"]
    router -->|"Modbus TCP"| venus
    router -->|"ESPHome API"| plug["Smart plug 'Battery'"]
    plug -->|"AC input"| venus
    shelly["Shelly EM"] -->|"MQTT, via router"| servers
```

Documented behaviour that follows from this loop:

- The battery holds its last charge or discharge command while Home Assistant is gone
  ([AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe)).
- The Home Assistant watchdog and the optimizer's safe idle both need Home Assistant.
- Since firmware 1.2 the "Battery" smart plug opens its relay only when it has had no Home Assistant
  API client for 5 minutes **and** draws a power that only an active battery draws. It closes it again by
  itself after 15 minutes, at most three times per absence
  ([AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe)). A router or Wi-Fi loss looks
  the same to the plug as Home Assistant being down.
- Before firmware 1.2 the relay opened on the absence alone, even with an idle battery, and closed again
  only when Home Assistant returned. With Home Assistant on servers fed by the backup outlet that is a
  deadlock, which happened in the
  [outage of 2027-01-01](../troubleshooting/router-wedge-battery-failsafe-outage.md).

## Proposed improvements

Status as of 2027-01-01. "Git" means the change is committed to this repository (and may still need a
manual step to take effect); "manual" means it lives outside git.

### 1. Battery plug failsafe that cannot deadlock

**Implemented: firmware 1.2, on the plug since 2027-01-01** (OTA verified: version 1.2 running, relay
on). The owner has deferred the tests on the real device: the failsafe's trip and re-close are untested
on the real battery. See [AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe).

### 2. Larger battery reserve

**Rejected by the owner (2027-01-01):** raising the battery's discharge floor to 30-40 %.

### 3. Backup outlet with a mains fallback

**Rejected by the owner (2027-01-01):** an automatic transfer switch or a UPS on the backup outlet.

### 4. External dead-man alert

**Rejected by the owner (2027-01-01):** an external service fed by the `Watchdog` alert or a router ping.

### 5. Router logs that survive a reboot

**Planned, not applied.** Hourly pfSense log backup: System > Advanced > Miscellaneous > RAM Disk
Settings > Periodic Logs Backup = 1 hour. It preserves evidence and prevents nothing.

- **State (checked read-only on 2027-01-01):** it is off, while RRD and DHCP leases are backed up every
  12 h. The last `/cf/conf/RAM_Disk_Store/logs.tgz` dates from 2026-02-26 and is 6.4 MB; 46 GB are free.
- **Cost:** about 155 MB written per day.
- **Limits:** a single copy, overwritten each hour. Firewall logs rotate after roughly 8 h at the current
  rate.
- **Complement:** the [router watchdog](#6-router-watchdog) in log-only mode saves diagnostics to
  `/cf/conf` about 5 minutes into a hang.
- **Git or manual:** manual, in the pfSense web UI.
- **Verify:** within an hour of saving, the timestamp is less than 1 h old and the archive lists:

  ```sh
  ssh pfsense.grigri 'ls -l /cf/conf/RAM_Disk_Store/logs.tgz && tar -tzf /cf/conf/RAM_Disk_Store/logs.tgz'
  ```

- **Rollback:** disable Periodic Logs Backup (clear the field or set 0) and save.

### 6. Router watchdog

**Script prepared, not installed.** It reboots a wedged router, and only logs until it is armed. See
[Router watchdog](../network/router-watchdog.md).

## To confirm

Only the owner can check these, at the panel or at the device. All are currently **unknown**.

1. Breakers in the panel: how many there are, their labels and ratings, and what each one feeds.
2. Which breaker feeds the "Battery" smart plug and the battery.
3. Which outlet and breaker feed the servers and the GS724T now, and whether it is the router's or the
   battery's breaker.
4. Whether `k8s-amd64-1` was on the battery backup outlet before the outage and where it is now.
5. What feeds AP `cerezo`, before and now (directly, or through a PoE injector or switch).
6. What feeds AP `limonero` and `cz-taw1b`.
7. What powers the small switch between the router and the GS724T (it exists; power source unknown).
8. What else was, or still is, plugged into the battery backup outlet, including power strips.
9. What powers the PiKVM (`prusik-ipmi`), the fibre terminal (ONT) if separate, and whether any UPS
   exists.
10. The BIOS "restore on AC power loss" setting of `prusik`, `grigri` and `k8s-amd64-1`.
11. Whether the router starts by itself when power returns.
12. Contracted power (about 5 kW in all periods, from memory) and whether the meter re-arms by itself.
