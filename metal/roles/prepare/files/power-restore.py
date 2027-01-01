#!/usr/bin/python3 -I
"""Make an ASUS PN51-E1 power on by itself when AC returns.

Sets the AC power loss policy in AMD FCH PM register 0x5B (RtcShadow) through the PM
index/data ports 0xCD6/0xCD7. Register layout: AMD Bolton Register Reference Guide
(51192), PM_Reg 5Bh, and coreboot src/soc/amd/common/block/pm/pmlib.c.

Index/data race: the kernel serialises its own users of 0xCD6/0xCD7 with a muxed I/O
region that /dev/port cannot take. On SMBus revision 0x51 and later, piix4_smbus (and
sp5100_tco) use MMIO instead of these ports, which leaves firmware (ACPI/SMM) as the
likely other user. To narrow the window, index and data are written by one write(2),
and a value is trusted only if several reads, each selecting the index again, agree.

Exit status: 0 always on, 1 not always on (--check, or failed read back), 2 refused.
"""

import argparse
import os
import sys
import time
from pathlib import Path

SYSFS = Path("/sys")
DEV_PORT = "/dev/port"

BOARD = "PN51-E1"
FCH = ("0x1022", "0x790b", "0x51")  # PCI vendor, device, revision

INDEX_PORT = 0xCD6
DATA_PORT = 0xCD7
REGISTER = 0x5B  # the only PM register this script ever selects

# Bits 1:0 are the policy (01 = always on) and bit 2 (PowerState) must be written as 1.
# Bit 3 (ForcePwrOn) is left alone. Bits 7:4 are the hardware's read-only copy of 3:0.
MASK = 0x07
ALWAYS_ON = 0x05
POLICIES = {0: "stay off", 1: "always on", 2: "stay off", 3: "previous state"}

SAMPLES = 5
ATTEMPTS = 10
DELAY = 0.2


class Refused(Exception):
    """The hardware or the register is not what this script expects."""


def check_hardware():
    board = (SYSFS / "class/dmi/id/board_name").read_text().strip()
    if board != BOARD:
        raise Refused(f"DMI board is {board!r}, not {BOARD!r}")
    for device in (SYSFS / "bus/pci/devices").iterdir():
        ids = tuple((device / name).read_text().strip() for name in ("vendor", "device", "revision"))
        if ids == FCH:
            return
    raise Refused("no AMD FCH SMBus 1022:790b revision 0x51")


def read_once(port):
    os.pwrite(port, bytes([REGISTER]), INDEX_PORT)
    return os.pread(port, 1, DATA_PORT)[0]


def read_stable(port):
    for _ in range(ATTEMPTS):
        samples = [read_once(port) for _ in range(SAMPLES)]
        if len(set(samples)) == 1 and samples[0] not in (0x00, 0xFF):
            return samples[0]
        time.sleep(DELAY)
    seen = " ".join(f"0x{sample:02x}" for sample in samples)
    raise Refused(f"register 0x{REGISTER:02x} reads as {seen}")


def write(port, value):
    # /dev/port stores consecutive bytes to consecutive ports: index, then data.
    os.pwrite(port, bytes([REGISTER, value]), INDEX_PORT)


def is_always_on(value):
    # Both the written bits and the hardware's copy of them.
    return value & MASK == ALWAYS_ON and (value >> 4) & MASK == ALWAYS_ON


def describe(value):
    return f"register 0x{REGISTER:02x} = 0x{value:02x} (AC loss policy: {POLICIES[value & 0x03]})"


def run(port, check):
    before = read_stable(port)
    if check:
        print(describe(before))
        return 0 if is_always_on(before) else 1
    if is_always_on(before):
        print(f"nothing written, {describe(before)}")
        return 0

    write(port, (before & ~MASK) | ALWAYS_ON)
    for _ in range(ATTEMPTS):
        after = read_stable(port)
        if is_always_on(after):
            print(f"was 0x{before:02x}, now {describe(after)}")
            return 0
        time.sleep(DELAY)
    print(f"read back mismatch: was 0x{before:02x}, now {describe(after)}", file=sys.stderr)
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Power on when AC returns (ASUS PN51-E1).")
    parser.add_argument("--check", action="store_true", help="only read the register and report it")
    args = parser.parse_args(argv)
    try:
        check_hardware()
        port = os.open(DEV_PORT, os.O_RDWR)  # selecting the register is a port write
        try:
            return run(port, args.check)
        finally:
            os.close(port)
    except (Refused, OSError) as error:
        print(f"refusing: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
