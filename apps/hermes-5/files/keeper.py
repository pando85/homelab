#!/usr/bin/env python3
"""Keeps the Forkline event subscription of hermes-5 alive.

A Forkline subscription made with a personal access token lives at most 7 days and has to be
renewed before its ``refresh_before`` time by sending the same request again (same key: it
extends the subscription and keeps the id and the position). Hermes Agent's webhook runs have
no terminal, so this small container does it, on a schedule, with no LLM involved.

It is the only component that holds both the Forkline token and the signing secret. It is
rendered only when ``app-template.controllers.hermes-5.containers.forkline-keeper.enabled`` is true
in values.yaml.

Environment: FORKLINE_TOKEN, FORKLINE_WEBHOOK_SECRET (``whsec_...``), and optional
FORKLINE_API_URL, DELIVERY_URL, EVENT_TYPES, TTL_MS, REFRESH_SECONDS. Nothing secret is logged.
Standard library only.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

LOG = logging.getLogger("forkline-keeper")

DEFAULT_TYPES = "task.completed,task.failed,task.cancelled,task.suspended"
SEVEN_DAYS_MS = 7 * 24 * 3600 * 1000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102
        return None


def build_request(env) -> dict:
    types = [t.strip() for t in env.get("EVENT_TYPES", DEFAULT_TYPES).split(",") if t.strip()]
    return {
        "name": types[0],
        "arguments": {"types": types},
        "delivery": {"url": env["DELIVERY_URL"], "secret": env["FORKLINE_WEBHOOK_SECRET"]},
        "ttl_ms": int(env.get("TTL_MS", str(SEVEN_DAYS_MS))),
    }


def subscribe(env, body: dict, timeout: float = 20.0):
    """POST the subscription. Returns ``(status, parsed_json_or_None)``; status 0 on I/O error."""
    api = env.get("FORKLINE_API_URL", "https://api.staging.forkline.dev").rstrip("/")
    request = urllib.request.Request(
        api + "/v1/event-subscriptions",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": "Bearer " + env["FORKLINE_TOKEN"],
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(65536)
            status = response.status
    except urllib.error.HTTPError as error:
        raw, status = error.read(4096), error.code
        error.close()
    except (OSError, ValueError):
        return 0, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def seconds_until(timestamp: str, now: float) -> float | None:
    try:
        return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).astimezone(
            timezone.utc).timestamp() - now
    except (ValueError, AttributeError):
        return None


def next_delay(status: int, answer, refresh_seconds: int, retry_seconds: int, now: float) -> int:
    """Seconds to sleep after an attempt."""
    if not 200 <= status < 300 or not isinstance(answer, dict):
        return retry_seconds
    left = seconds_until(str(answer.get("refresh_before", "")), now)
    if left is None:
        return refresh_seconds
    # renew at half of what is left before refresh_before, never faster than the retry delay
    return int(max(retry_seconds, min(refresh_seconds, left / 2)))


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    env = os.environ
    try:
        body = build_request(env)
        env["FORKLINE_TOKEN"]
    except KeyError as exc:
        LOG.error("missing environment variable %s", exc)
        return 1
    refresh = int(env.get("REFRESH_SECONDS", "21600"))
    retry = int(env.get("RETRY_SECONDS", "120"))
    while True:
        status, answer = subscribe(env, body)
        if 200 <= status < 300 and isinstance(answer, dict):
            LOG.info("subscription ok: id=%s status=%s expires_at=%s refresh_before=%s",
                     answer.get("id"), answer.get("status"), answer.get("expires_at"),
                     answer.get("refresh_before"))
        else:
            code = answer.get("code") if isinstance(answer, dict) else None
            LOG.error("subscribe failed: http=%s code=%s", status, code)
        time.sleep(next_delay(status, answer, refresh, retry, time.time()))


if __name__ == "__main__":
    sys.exit(main())
