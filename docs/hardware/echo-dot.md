# echo-dot — Hardware Reference

Amazon **Echo Dot 5th gen** (codename **cannoli**, factory-2022 unit), hacked by a friend with
the **hassmic** port of [Gamer92000/echo-dot-assist](https://github.com/Gamer92000/echo-dot-assist):
the stock firmware is replaced by an ESPHome-based Home Assistant voice satellite. Rooted on
slot A, TWRP recovery in slot B. The eFuse anti-rollback door was crossed knowingly during the
install, so older firmware can no longer boot (see the backup note below).

Install report and upstream runbook:
[issue #213](https://github.com/Gamer92000/echo-dot-assist/issues/213) (2026-11-20/21, closed
2026-11-24; most notes merged into the cannoli README via PR #212). The README is the place
the steps live; this doc records only our device's specifics.

## Identity and secrets

Values live in `pass`, never in git:

| What | Where |
|------|-------|
| Device serial | `pass personal/iot/echo-dot/serial` (also in `backup.json`, below) |
| Device MAC | `pass personal/iot/echo-dot/mac` |
| **OTA update key** (base64) | `pass personal/iot/echo-dot/update-key-base64` |

## Network

| Property | Value |
|----------|-------|
| VLAN | IoT (501, `igb1.501`, 192.168.86.0/24) — has internet, unlike the ESPHome devices on IoT Offline (502) |
| IP | **192.168.86.210** — static DHCP reservation at pfSense (owner, 2026-12-03; before: 192.168.86.32) |
| ESPHome API | TCP **26053** — not the ESPHome default 6053 |
| Web settings | TCP **28931** — `http://192.168.86.210:28931` |
| OTA push / adb-wifi | TCP **28929** — signed updates from the PC, and adb over Wi-Fi opened with the OTA key |

Firewall directions needed (from the install report; reachability of 26053/28931 verified
2026-12-03 from the LAN): HA → Echo TCP 26053 + 28931; Echo → HA TCP 8123.

## Management page

`http://192.168.86.210:28931` — the first visit per browser waits for a press of the physical
**Action button** on the Dot (one press approves the browser for about a minute). Wi-Fi
("Switch network…") and port settings live there.

## Home Assistant

No mDNS across VLANs, so discovery finds nothing — add it manually:
**Settings → Devices & services → Add integration → ESPHome → host `192.168.86.210`,
port `26053`**. Then assign an area and select the "Kiwi" pipeline (wake word, STT and TTS
are server-side in the cluster, as for the TV satellites).

**Adopted 2026-12-03** via the REST flow API (`POST /api/config/config_entries/flow`,
HA 2026.11 moved config flows from websocket to REST). Entry "Echo Dot 5 6cea3d"
(`01M8Y2KM9S643YAKZ7AZWDZJ91`), 37 entities (`assist_satellite.echo_dot_5_6cea3d_assist_satellite`,
media player, light ring, buttons, timers, equalizer, firmware update…). The assistant
select ships on `preferred` (follows the household pipeline, Kiwi); the on-device wake
word select ships on `no_wake_word` (server-side detection, as the TV satellites).
HA's bluetooth integration also auto-discovered the Dot's Bluetooth presence as a
second entry — harmless. Area: **Living Room** (owner decision 2026-12-03; the hall/kitchen
space is filed under Living Room in the registry, with the dishwasher and the hall/kitchen
thermostat — there is no separate Kitchen area; the washing machine is on Terrace).

**Adoption gotcha (observed 2026-12-03):** right after the entry is created HA may log
`Connection requires encryption` / `Connection reset by peer` and fail to add the
assist_satellite entity — the noise-key exchange settles as HA adopts the Echo, and the
esphome manager recovers on retry (connection ESTABLISHED, entities present minutes
later). Before concluding the pairing is broken, check the entity registry (the field
is `config_entry_id`, not `entry_id`) and the live pfSense state for
`192.168.192.x ↔ 192.168.86.210:26053`. The upstream "invalid encryption key" fix
(adb over Wi-Fi with the OTA key, remove `/data/local/hassmic/state/api_key`, reboot,
re-adopt) is only needed when a *previous* HA's key persists on the device.

Debug over adb (USB soldered to the J9 test pads): `tail /data/local/hassmic/boot.log` —
`client connected` / `voice assistant: subscribed` confirms the HA connection.

**False-wake button**: `input_button.kivi_false_wake_echo_dot` on the voice assistant
dashboard (same pattern as the TVs: press within 60 s of a mistaken wake; the automation in
`config/integrations/kivi_false_wake.yaml` appends `<UTC time> echo_dot` to
`/config/false_wake_labels.log`). Scoring-tool support is pending: `kivi_devices.json` has
no echo-dot entry yet, and `kivi_real_common.source_label` would class it as `tv-*` — adding
it needs a non-TV device class first (owner rule 2026-11-11: other devices are informational,
never pooled with the TV gate).

## Updates

The **OTA key** in pass (`update-key-base64`) is the setup-generated `secrets/update.key`:
it signs updates and opens adb over Wi-Fi. Two update paths (upstream README):

- **Online, from HA**: "Online updates" channel on the settings page — `release`, `beta` or
  `off` (default). The `update.echo_dot_5_6cea3d_firmware` entity installs them; the Echo
  downloads from GitHub itself (it has internet on VLAN 501).
- **From the PC**: upstream `scripts/ota-push.sh <echo-ip>` (TCP 28929), signed with the key.
  `scripts/adb-wifi.sh <echo-ip>` uses the same key to open adb for 30 minutes.

**Installed: stable 2026.12.08.160405** (owner, 2026-12-22; before: 2026.11.19.221549). The old version asked for a failed wake
word run again with no pause; on 2026-12-22 that took down `openwakeword` and Home Assistant. Since upstream PR #195 it
waits 1 s, doubling to 30 s. Keep it at this version or newer.

A failed update falls back to the last working copy (A/B self-test). The port firewalls the
Amazon cloud on the device itself: stock Amazon programs reach only the local network.

## Privacy

With the server-side wake word the Dot streams continuously to HA, and its wake-stage audio
is recorded under **dataset 5** of the [data register](../voice-assistant/data-register.md)
(same policy as the TV satellites: 90 days, cluster storage only, owner-only access).

## Stock firmware backup (restore path)

Workstation only, outside git: `~/echo-dot/backups/echo_amigo-original/` — six volume dumps
plus `backup.json` (product `cannoli`, serial, bundle hash, SHA-256 and size per volume):

| File | Size |
|------|-----:|
| `system_a.bin` | 131088384 |
| `boot_a.bin` / `boot_b.bin` | 13676544 each |
| `uboot_a.bin` / `uboot_b.bin` | 1032192 each |
| `misc.bin` | 258048 |

**Caution:** the install crossed the eFuse anti-rollback door. Whether this stock backup
still boots depends on the burned anti-rollback versions versus the backup's; verify before
relying on it as a restore path.

## Port gotchas (from issue #213)

- Run `firebreak` from its git checkout (`uv run firebreak ...`), **never from PyPI**: the
  1.4.x releases contain no cannoli support despite the "outdated" banner.
- Keep **exactly one Wi-Fi profile** on the device; repeated joins used to leave duplicates
  (fixed upstream in `14ec8a2`). `secrets/wifi.conf` needs exactly two lines (SSID, PSK).
- UBI volumes (`tee1`/`tee2`/`scp`/`mcupm`) dump via `adb exec-out cat /dev/ubi0_*`, not TWRP
  `dump_image` (which only works for the raw-MTD `brhgptlk_*`).
- Force a fresh DHCP lease: `stop dhcpcd-wlan0` → `ifconfig wlan0 0.0.0.0` (repeat) →
  `setprop dhcp.wlan0.result x` → `start dhcpcd-wlan0`. Do not use `dhcpcd -n`.
- Hardware access: J9 3×3 test pads — GND center, D− below it, D+ bottom-left; +5V left
  unconnected, power via the 15V barrel adapter. ACTION button held at power-on → fastboot.
