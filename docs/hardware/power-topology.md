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

In the power diagram, boxes are power feeds and devices, and arrows are power.
State since the evening of 2027-01-01, the same wiring as before that day's outage: for about an hour and a
half in between, the servers and the GS724T ran from another outlet.

```mermaid
flowchart TD
    grid["Grid"] --> meter["Smart meter<br/>cuts on over-consumption"]
    meter --> panel["Electrical panel"]
    panel --> iot["IoT breaker<br/>C20"]
    iot --> ont["Fibre ONT"]
    iot --> router["Router (pfSense)"]
    iot --> usw["Small switch"]
    iot --> limonero["AP limonero"]
    panel --> aero["Aerotherm breaker<br/>C20"]
    aero --> taw["cz-taw1b<br/>heat pump controller"]
    panel --> sock["Sockets breaker<br/>C25"]
    sock --> home["All the sockets<br/>in the house"]
    sock --> plug["Smart plug 'Battery'"]
    plug --> venus["Marstek Venus battery<br/>~5.12 kWh"]
    venus --> eps["Battery BACKUP outlet<br/>~250 W"]
    eps --> prusik["prusik"]
    eps --> grigri["grigri"]
    eps --> sw["GS724T switch"]
    eps --> amd["k8s-amd64-1"]
    eps --> cerezo["AP cerezo"]
```

Breaker ratings are from the owner's memory. The battery shares the sockets breaker with every socket in the
house, so a fault at any socket also cuts the battery's input. Overload is less likely: at 240 V, C25 carries
about 6 kW, above the contracted power (about 5 kW), and the battery charging at 2.5 kW plus the servers
draws about 11.5 A, which leaves about 13 A for the rest. C25 is high for a general sockets circuit (usually
C16 with 2.5 mm² cable): it is only right if the cable is thick enough, normally 6 mm². Not checked.

"Circuit 1" in other pages is an energy-metering group (everything that is not on the
second Shelly EM channel), not a breaker, see
[Battery and circuit 1](../troubleshooting/home-assistant-dashboards.md#battery-and-circuit-1).

### Network path

```mermaid
flowchart LR
    ont["Fibre ONT"] --- router["Router (pfSense)"]
    router --- usw["Small switch"]
    usw --- sw["GS724T"]
    usw --- limonero["AP limonero"]
    sw --- servers["Servers, battery"]
```

The small switch is supported by LLDP, DHCP leases and the
[network diagram](../network/configuration.md).

## Devices

| Device | Power source | Confidence | When power returns |
|--------|--------------|------------|--------------------|
| Fibre ONT | IoT breaker | owner | unknown |
| Router (pfSense) | IoT breaker | owner | unknown |
| Small switch (between router and GS724T) | IoT breaker | owner | Starts by itself (inferred) |
| AP `limonero` (on the small switch) | IoT breaker | owner | Starts by itself (inferred) |
| `cz-taw1b` (heat pump controller) | Aerotherm breaker | owner | Boots by itself, clock wrong until NTP, see [cz-taw1b](cz-taw1b.md) |
| Smart plug "Battery" | Sockets breaker, shared with all the sockets in the house | owner | Restores the last relay state, on if none was saved; a failsafe trip ends with the relay on; see [AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe) |
| Marstek Venus battery | AC input through the "Battery" smart plug | documented | Inverter returns to Bypass (documented, with the plug relay on) |
| `prusik` | Backup outlet | owner | Powers on by itself, also after a clean shutdown (owner, 2027-01-01) |
| `grigri` | Backup outlet | owner | IPMI power restore policy "always on" since 2027-01-01; not tested yet |
| `k8s-amd64-1` | Backup outlet | owner | Set to "always on" by a [workaround](k8s-amd64-1.md#power-on-when-ac-returns); unplug test pending |
| GS724T switch | Backup outlet | owner | Starts by itself (inferred) |
| AP `cerezo` | Backup outlet | owner | Starts by itself (inferred) |
| Shelly EM (house meter) | Mains (it measures at the panel) | inferred | unknown |
| PiKVM `prusik-ipmi` | unknown | unknown | unknown |

## Failures

Effects are expected from the topology unless marked otherwise. Most have not been tested. The outage
of 2027-01-01 exercised "Router fails" followed by "Battery empty".

| If this fails | Goes down | Still works |
|---------------|-----------|-------------|
| Grid outage | IoT breaker devices (internet, routing, small switch, `limonero`), the heat pump and its controller, mains-only devices | Servers, GS724T and `cerezo` on battery until it empties, without internet. From the 20 % floor that was about 4 h (2027-01-01) |
| Smart meter cut (over-consumption) | Same as a grid outage | Same as a grid outage. The meter may re-arm later, so what comes back depends on each device's power-on behaviour |
| IoT breaker trips | Internet, routing between VLANs, `limonero`, and the link between the router and the GS724T | Servers, connected to each other. Home Assistant loses the devices in other VLANs |
| Aerotherm breaker trips | Heat pump and `cz-taw1b` | Everything else |
| Sockets breaker trips | Everything plugged into the house sockets; servers, GS724T and `cerezo` once the battery empties | Internet and `limonero`. Servers from the battery: about 8 h from 50 % charge (documented estimate), about 4 h from the 20 % floor (2027-01-01) |
| Battery loses AC input only (plug relay off) | Nothing at first; servers, GS724T and `cerezo` once the battery empties | Same as above |
| Battery empty | With AC input off: servers, GS724T, `cerezo` (observed). With AC input present the backup outlet passes the grid through at the 20 % floor (observed); at 0 % it is unknown | IoT breaker devices, `cz-taw1b` |
| Backup outlet stops delivering (battery fault or protection) | Servers, GS724T, `cerezo` | Internet, over the Wi-Fi of `limonero`; `cz-taw1b` |
| Router fails (off, or powered but not routing) | Internet, DNS from the router, routing between VLANs, access to cluster LoadBalancer addresses from other VLANs. Home Assistant loses the devices in other VLANs | Servers stay up and connected to each other through the GS724T. The battery keeps its last command; see [Dependency loop](#dependency-loop). The [router watchdog](../network/router-watchdog.md) reboots a wedged router after about 15 minutes |
| Small switch fails | GS724T, servers and `limonero` cut off from the router | Router; servers connected to each other |
| GS724T fails | Servers cut off from the router and from each other, so the cluster and Home Assistant stop working as a service | Router, internet and `limonero`, which hangs from the small switch |
| Servers down (any of the above) | Home Assistant, battery optimizer, Mosquitto and every cluster service | Internet, `limonero`, `cz-taw1b` (powered, but without its MQTT broker). The battery keeps its last command; the plug failsafe opens only while the battery is active |

Alerting runs inside the cluster (Alertmanager, then Telegram), and the `Watchdog` alert is routed to
`null`. No external dead man's switch is recorded in this repository, so a dead cluster or a router
without internet sends no alert.

## Dependency loop

The servers that control the battery are powered by it, and they reach it through the router, so a failure
of either one affects the other.

```mermaid
flowchart LR
    venus["Venus battery<br/>backup outlet"] -->|"power"| servers["Servers<br/>Home Assistant + battery optimizer"]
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

**Applied on 2027-01-01.** Hourly pfSense log backup: System > Advanced > Miscellaneous > RAM Disk
Settings > Periodic Logs Backup = 1 hour. It preserves evidence and prevents nothing.

- **Before:** off, while RRD and DHCP leases were backed up every 12 h. The last `logs.tgz` dated from
  2026-02-26 (6.4 MB); 46 GB are free.
- **Cost:** about 155 MB written per day.
- **Limits:** a single copy, overwritten each hour. Firewall logs rotate after roughly 8 h at the current
  rate.
- **Complement:** the [router watchdog](#6-router-watchdog) saves diagnostics to `/cf/conf` about 15
  minutes into a hang, before it reboots.
- **Git or manual:** manual, in the pfSense web UI.
- **Verify:** within an hour of saving, the timestamp is less than 1 h old and the archive lists:

  ```sh
  ssh pfsense.grigri 'ls -l /cf/conf/RAM_Disk_Store/logs.tgz && tar -tzf /cf/conf/RAM_Disk_Store/logs.tgz'
  ```

- **Rollback:** disable Periodic Logs Backup (clear the field or set 0) and save.

### 6. Router watchdog

**Installed and armed on 2027-01-01**, with conservative settings: it reboots a wedged router after about
15 minutes of failures, at most once in 24 h. See
[Router watchdog](../network/router-watchdog.md).

## To confirm

Only the owner can check these, at the panel or at the device. All are currently **unknown**.

1. The sockets breaker's rating on its label, and the cross-section of the cable behind it (an electrician's
   check). Any other breakers.
2. Anything else on the backup outlet, including power strips.
3. What powers the PiKVM (`prusik-ipmi`).
4. Whether the ONT and the router start by themselves when power returns.
5. Whether `k8s-amd64-1` powers on after the unplug test.
6. Contracted power (about 5 kW in all periods, from memory) and whether the meter re-arms by itself.
