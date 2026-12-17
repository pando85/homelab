#!/usr/bin/env python3
"""Sync Kanidm admin passwords from the k8s secret to pass.

Reads the `kanidm-admin-passwords` secret in the `kanidm` namespace and
overwrites the corresponding `pass` entries. Passwords never touch the
terminal.

Usage:
    scripts/sync-kanidm-admin-passwords.py
"""

import base64
import json
import subprocess
import sys

SECRET = "kanidm-admin-passwords"
NAMESPACE = "kanidm"

ENTRIES = {
    "k8s.grigri/kanidmd/admin": ("ADMIN_USERNAME", "ADMIN_PASSWORD"),
    "k8s.grigri/kanidmd/idm_admin": ("IDM_ADMIN_USERNAME", "IDM_ADMIN_PASSWORD"),
}


def main() -> None:
    result = subprocess.run(
        ["kubectl", "--context=grigri", "get", "secret", "-n", NAMESPACE, SECRET, "-o", "json"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"Failed to read secret: {result.stderr}", file=sys.stderr)
        sys.exit(1)

    data = json.loads(result.stdout)

    for path, (ukey, pkey) in ENTRIES.items():
        user = base64.b64decode(data["data"][ukey]).decode()
        password = base64.b64decode(data["data"][pkey]).decode()
        content = f"{password}\nlogin: {user}\n"
        proc = subprocess.run(
            ["pass", "insert", "--force", "--multiline", path],
            input=content,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            print(f"FAIL {path}: {proc.stderr}", file=sys.stderr)
            sys.exit(1)
        print(f"OK   {path}")


if __name__ == "__main__":
    main()
