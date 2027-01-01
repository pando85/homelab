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

The owner moved the servers and the GS724T off the backup outlet after the outage.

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
| Smart plug "Battery" | Mains | Circuit 1 feed; breaker unknown | documented | Restores the last relay state, on if none was saved; see [AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe) |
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
| Servers down (any of the above) | Home Assistant, battery optimizer, Mosquitto and every cluster service | Same | Router, APs, `cz-taw1b` (powered, but without its MQTT broker). The battery keeps its last command until the plug failsafe trips |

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
- The "Battery" smart plug turns its relay off after 5 minutes without a Home Assistant API client.
  The battery then stops taking AC and powers only its backup outlet. It also trips on a 5 minute
  Wi-Fi loss. Home Assistant is in a different VLAN, so a router that stops routing cuts that
  connection too.
- The relay closes again only when Home Assistant is back. If Home Assistant runs on servers fed by
  the backup outlet and does not return before the battery empties, this is a deadlock: the plug has to
  be switched on by hand, or the servers moved. This is what happened in the
  [outage of 2027-01-01](../troubleshooting/router-wedge-battery-failsafe-outage.md).

## Proposed improvements

None of these is implemented. "Git" means the change is committed to this repository (and may still
need a manual step to take effect); "manual" means it lives outside git.

### 1. Battery plug failsafe that cannot deadlock

**Proposed, not implemented.** Open the relay only during real active charge or discharge, and close it
again by itself after a bounded time, without needing Home Assistant.

- **Prevents:** an idle battery being cut from mains, and a trip lasting until the battery is empty.
- **Configured in:** `apps/esphome/config/smart-plug-v2-battery.yaml`.
- **Git or manual:** git, then a manual OTA flash
  ([AC failsafe](../deployment/battery-optimizer.md#esphome-ac-failsafe)).
- **Main risk:** the failsafe exists because the battery holds its last command while Home Assistant
  is gone. A conditional trip or a timed re-close lets a held command run again or go unnoticed. The
  power threshold must allow for the backup load passing through the plug: in Bypass an idle battery
  draws that load (~255 W with the servers on it), and a discharge smaller than the load looks like a
  lower load. Whether the plug reports the direction of power is not verified.
- **Test:** with the servers off the backup outlet, stop Home Assistant as in the
  [failsafe test](../deployment/battery-optimizer.md#failsafe-test). Idle battery: the relay stays
  closed. Commanded charge and discharge: it opens, then closes again after the bound with Home
  Assistant still stopped. Check what the battery does with the held command when AC returns.

### 2. Larger battery reserve

**Proposed, not implemented.** Raise `number.venus_discharging_cutoff_capacity` to 30-40 % (it was 20 %
in the outage). Each 10 % is about 0.5 kWh, about 1.7 h at 300 W.

- **Prevents:** a short run-out when the battery is islanded after ordinary discharging. The outage
  estimate implies the backup output keeps discharging below this floor (inferred), so the floor is
  the energy kept for it.
- **Configured in:** the Home Assistant entity provided by Omnibattery.
- **Git or manual:** manual.
- **Main risk:** less capacity for price arbitrage; the optimizer may plan energy it cannot use. It
  delays a deadlock, it does not remove it.
- **Test:** verify that the optimizer respects the new floor (plan and actual SOC never below it over
  several days) and that the battery stops discharging to the house there.

### 3. Backup outlet with a mains fallback

**Proposed, not implemented.** Keep the servers and the GS724T off the backup outlet until improvement 1
is done. Then use either an automatic transfer switch or a UPS, so that mains is used when the backup
output dies.

- **Prevents:** an empty, faulty or switched-off backup output taking the servers down.
- **Configured in:** physical wiring.
- **Git or manual:** manual.
- **Main risk:** a transfer too slow for the server power supplies, or a new single point of failure (a
  UPS also has a battery to maintain). Until then a grid outage takes the servers down at once.
- **Test:** first with a non-critical computer: switch the backup output off and check that it does not
  reboot, then switch it on again.

### 4. External dead-man alert

**Proposed, not implemented.** Send the Alertmanager `Watchdog` alert to an external service, with the
URL in Vault, and add a ping from a router cron job as a second check.

- **Prevents:** an outage going unnoticed. It detects, it does not prevent.
- **Configured in:** `system/monitoring/resources/alertmanager-secret.yaml` and Vault; a cron job on
  pfSense.
- **Git or manual:** the Alertmanager route is git; the Vault secret, the external service and the
  router cron job are manual.
- **Main risk:** false alarms on short WAN drops; the ping URL is a secret.
- **Test:** stop each ping on purpose, one at a time, and check that the external notification arrives
  and clears.

### 5. Router logs that survive a reboot

**Proposed, not implemented.** Enable the hourly pfSense RAM disk "Log Directory" backup, and send remote
syslog to a Vector `syslog` source on the DMZ address of `prusik`. Not a BGP address: those depend on
routing on the router itself.

- **Prevents:** losing the evidence of a router failure, as in this outage.
- **Configured in:** `system/loki/vector-agent.yaml` and the pfSense log settings.
- **Git or manual:** the Vector source is git; pfSense is manual.
- **Main risk:** extra writes to the router's storage; a new listening port in the DMZ, to be limited to
  the router; up to an hour of local logs lost, and remote logs lost while `prusik` is down.
- **Test:** find a test message from the router in Loki; after a planned router reboot, check that the
  earlier logs are still on the router.

### 6. Router watchdog

**Proposed, not implemented.** A cron script on the router that reboots it when local targets stop
answering. It wraps `pfctl` calls in a timeout, uses only local mains-powered targets (never the WAN,
the servers, the GS724T or `cerezo`), saves diagnostics first, reboots at most twice a day, and runs
log-only for the first two weeks.

- **Prevents:** a wedged router staying wedged until someone reboots it.
- **Configured in:** pfSense.
- **Git or manual:** manual.
- **Main risk:** false positives that reboot a healthy router; a soft reboot may hang as well. The
  hardware watchdog driver is not present in the installed kernel. The alternative is an external plug
  that power-cycles the router, which risks its filesystem.
- **Test:** review the two log-only weeks for false positives, then make the targets unreachable at a
  chosen time and check the saved diagnostics and the reboot limit.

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
