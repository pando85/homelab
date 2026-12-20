# cz-taw1b — Hardware Reference

Panasonic **CZ-TAW1B** Wi-Fi module for the Aquarea heat pump, repurposed as the GoHeishaMon
MQTT bridge (`cz-taw1b.iot.grigri`). Production device — **read-only access policy** for
experiments: no command writes, no destructive update tests, no firmware flashes without
explicit owner approval. All measurements below taken 2026-12-01 over SSH (read-only).

Related: [GoHeishaMon hang incident](../troubleshooting/goheishamon-hang-climate-telemetry.md),
[heat-pump user guide](../user-guide/heat-pump-water-temperature.md),
upstream migration design: `pando85/GoHeishaMon` PR #14 (`docs/zig-migration.md`).

## System Overview

| Component | Specification |
|-----------|---------------|
| **SoC** | Qualcomm Atheros QCA9533 rev 2 (CUS531 reference board) |
| **CPU** | MIPS 24Kc V7.4, mips32r2 ISA, mips16 ASE, **no FPU (soft-float)**, BogoMIPS 432.53 |
| **RAM** | 64 MB (`mem=64M`, 60900 KB usable), **no swap** |
| **Flash** | 16 MiB SPI NOR, 64 KiB erase blocks |
| **OS** | QSDK `NHSS.ILQ` r40838 (Qualcomm OpenWrt fork), **Linux 3.14.0** #133 (2022-06-27) |
| **Init** | procd; GoHeishaMon runs as a respawned procd service |
| **RTC** | **None** (`/dev/rtc*` absent) — wall-clock untrusted at cold boot until NTP |
| **HWRNG** | **None exposed** (`/dev/hwrng` absent) |
| **Serial** | `/dev/ttyUSB0` — Prolific PL2303 (`067b:23a3`) behind Alcor hub (`058f:6254`), CN-CNT connector |
| **Role** | Heat-pump serial ↔ MQTT bridge (GoHeishaMon); Home Assistant entities come from `apps/home-assistant/config/integrations/heishamon.yaml` (`HAAutoDiscover=false` since 2026-12-20) |

## Flash Layout (measured)

`/proc/mtd` (10 entries) vs. kernel cmdline `mtdparts` (9 entries): **`rootfs_data` is not a
real partition** — the OpenWrt mtdsplitter carves the JFFS2 overlay dynamically from the tail
of the *active* rootfs side. The u-boot `bootargs` env is stale but matches the running cmdline.

| mtd | Name | Size | Notes |
|-----|------|-----:|-------|
| 0 | u-boot | 256 KiB | read-only |
| 1 | u-boot-env | 64 KiB | `bootcmd=bootm 0x9fE80000` |
| 2 | rootfs1 | 6464 KiB | firmware side A (SquashFS + overlay tail) |
| 3 | rootfs | 6464 KiB | firmware side B — **active** (`/dev/root` → `/rom`) |
| 4 | rootfs_data | 512 KiB | **dynamic** JFFS2 overlay inside the active rootfs side |
| 5 | apl | 64 KiB | vendor |
| 6 | config | 64 KiB | vendor |
| 7 | kernel1 | 1472 KiB | kernel side A |
| 8 | kernel2 | 1472 KiB | kernel side B |
| 9 | art | 64 KiB | radio calibration — do not touch |

Measured filesystems:

- `/rom`: SquashFS **5.9 MiB**, XZ-compressed, read-only, 100 % full (normal for SquashFS).
- `/overlay`: JFFS2 **512 KiB total, 244 KiB available** (52 % used).
- `/tmp`: tmpfs 29.7 MiB (RAM-backed — does not survive reboot, counts against 64 MB RAM).

**Consequences for updates (GoHeishaMon 2.0 planning):**

1. **No app-only overlay updates with the *current* image.** The Go binary (1.69 MB UPX)
   lives in `/rom/usr/bin/goheishamon` (SquashFS); the overlay cannot hold even one copy
   (244 KiB free). The only current update path is `fwupdate fw-write` of kernel + rootfs
   images (`/usr/sbin/fwupdate`, 11814 B), i.e. a full firmware-side rewrite.
   **The overlay is not fixed at 512 KiB**: mtdsplit sizes it as *side − squashfs*. The 2.0
   strategy is one cutover flash of a Go-free factory image with a small immutable Zig
   fallback (~4 MiB squashfs → ~2.4 MiB overlay), then signed live app updates staged in
   the overlay — no further firmware rewrites.
2. **Rewriting a rootfs side destroys its overlay tail** — config, dropbear keys and
   `authorized_keys` live there. Any update flow must back up and restore `/etc/config`
   (a backup job already exists: `metal/playbooks/install/backups.yml`, nightly scp to
   `/datasets/backups/cz-taw1b/`).
3. Per-side budget: 6464 KiB − 512 KiB overlay ≈ **5952 KiB max SquashFS**; current image
   5.9 MiB leaves ~0 headroom. The PR #14 exploratory ≤5 MiB target would free ~0.9 MiB.
4. A/B *firmware-side* switching exists (rootfs1/kernel1 vs rootfs/kernel2), but the
   u-boot env side-selection mechanism is unverified — treat "atomic rollback" claims as
   open until tested on spare hardware.

## Deployed Software (2026-12-01)

| Item | Value |
|------|-------|
| GoHeishaMon binary | `/rom/usr/bin/goheishamon`, **1,687,140 B** (UPX-packed **1.2.0**, built 2025-11-05) |
| Process footprint | VmRSS **8652 KB**, VmSize 537968 KB (Go virtual reservation), 5 threads |
| Init script | procd, respawn 600/10/40, pipes stdout to `logger -t goheishamon` |
| **Stale vs main** | init script **lacks `GODEBUG=asyncpreemptoff=1`** (fix #13) and the binary predates all 17 serial-reliability/race-fix commits now on main |
| Log ring | `logd -S 16` = 16 KB; USB config-update noise floods it in ~3 h |

Live config (`/etc/config/goheishamon.toml`, credentials redacted):

```toml
Readonly=false            # not enforced by the code anyway (dead config, see PR #14)
Device="/dev/ttyUSB0"
ReadInterval=1
ForceRefreshTime=300
MqttServer="192.168.193.9"  MqttPort="1883"
MqttUseTLS=false          # plaintext MQTT
MqttTLSInsecure=false
EnableCommand=true        # !! OSCommand MQTT root shell is ENABLED
HAAutoDiscover=true
Aquarea2mqttCompatible=false
```

Since 2026-12-20 (GoHeishaMon v2.2.4) `HAAutoDiscover=false`: GoHeishaMon publishes its discovery
documents under `panasonic_heat_pump/main/<type>/TEST-<name>/config` (the Go original's layout),
which Home Assistant's `homeassistant/` discovery prefix never sees, and every entity is defined in
`heishamon.yaml`.

**Live security findings (owner decision pending, no changes applied):**

- `EnableCommand=true` exposes `panasonic_heat_pump/commands/OSCommand` — arbitrary root
  command execution for anyone who can publish to the broker. Broker auth + IoT VLAN are
  the only barriers. Recommend `EnableCommand=false` (config edit + service restart,
  owner-approved) — nothing in the homelab uses OSCommand.
- Plaintext MQTT with credentials on the wire (port 1883). TLS is a 2.0 goal; the broker
  side would need a TLS listener first.
- Listening services: uhttpd on `0.0.0.0:80`, dropbear on `0.0.0.0:22` (with a **DSS host
  key** still present). Exposure depends on upstream pfSense IoT-VLAN firewalling.

## Entropy and Time (TLS cold-boot inputs)

- Kernel 3.14 **predates `getrandom(2)`** (3.17) — TLS libraries must use `/dev/urandom`
  with a verified blocking/init path, never a silent PRNG fallback.
- `entropy_avail` = **843** bits at 2 h 05 uptime; poolsize 4096. No hwrng. Cold-boot
  entropy budget is unmeasured — needs a boot-time capture (read-only) before TLS design.
- **No RTC**: after power loss the clock is wrong until NTP. Certificate validity checks
  must gate on trusted time (PR #14 requirement) or TLS will fail/mis-validate at boot.

## Access

```bash
ssh cz-taw1b.iot.grigri   # root; ~/.ssh/config sets ssh-rsa + diffie-hellman-group1-sha1
```

Read-only inspection is pre-approved; anything mutating (config edits, restarts, reboots,
flashes) needs explicit owner approval per change. MQTT credentials:
`pass iot/panasonic_cz-taw1b/goheishamon`. Release-signing key (GoHeishaMon 2.0 update
flow, ed25519, algorithm provisional until the on-device verifier is chosen):
`pass iot/panasonic_cz-taw1b/goheishamon-release-signing`
(entry: passphrase on line 1, OpenSSH private key, public key on the last line;
fingerprint `SHA256:dnfvWMIApqkeSqFnEjK7c8ZsK9jo7uydaNMvB4ZOHGM`).

## Physical Recovery and Provisioning (measured 2026-12-01)

Button combos (`/usr/bin/check_buttons.sh`, GPIO 0/1/16; press levels per script):

| Reset | WPS | Check | LED | Action |
|-------|-----|-------|-----|--------|
| pressed | – | pressed | yellow | restart GoHeishaMon |
| – | pressed | pressed | blue | mount USB, connect Wi-Fi from `settings.txt` |
| pressed | pressed | pressed | green | **restore root password to factory default** (`/root/pass.sh`, public in the repo) |
| pressed | pressed | – | red | **firmware side switch** (`fwupdate sw`) + reboot |

- `fwupdate` (no args) prints status incl. active side; `fwupdate sw` switches; physical A/B
  recovery exists independent of the OS. UART `ttyS0` 115200 + u-boot TFTP is the last resort.
- USB provisioning: `usb_mount.sh` powers GPIO 11, mounts `/dev/sda1`, reads `settings.txt`;
  polled every 5 min by the Go config-update loop (the log-flood source).
- **Security findings**: dropbear has `PasswordAuth on` + `RootPasswordAuth on` and the root
  password is set — likely the shared factory default restorable by the green combo.
  uhttpd listens on 0.0.0.0:80/:443 (LuCI, 1024-bit self-signed cert). Device firewall:
  lan input ACCEPT / wan REJECT — exposure is controlled upstream by pfSense IoT-VLAN rules.
- GPIO gesture durations/polarities and AP support are provisional in the management plan
  until validated on the actual board. **Read-only check 2026-12-01: ath9k advertises AP /
  AP/VLAN modes (`iw phy phy0 info`), so the recovery AP is driver-feasible; `hostapd` is
  NOT installed in the current image** — the 2.0 factory image must bundle it (or an
  equivalent) and validate AP+DHCP isolation on spare hardware.
- Replacement design (embedded HTTPS manager, signed GitHub OTA, recovery AP/USB, key-only
  opt-in SSH, OSCommand removal sequencing): `pando85/GoHeishaMon` `docs/device-management.md`
  (PR #18, merged); measured inventory and removal contract in `docs/recovery-access.md`
  (PRs #17/#19).

## Testing Policy for the Migration

- This unit is **production and read-only**: telemetry observation, soak monitoring
  (RSS/CPU/uptime via SSH), syscall/entropy measurement and frame capture are fine.
- **Never** send heat-pump commands, OSCommand, or test firmware to this unit. Active-command
  and destructive update tests need the Python PTY simulator, QEMU system-mode MIPS, or a
  spare module.
- The 168 h soak gate can run against this unit *as an observer* of the existing Go daemon;
  a Zig candidate soak needs spare hardware.