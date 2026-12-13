#!/usr/bin/env python3
"""Forkline -> Hermes Agent webhook receiver (sidecar of the hermes-5 pod).

Forkline signs deliveries with Standard Webhooks (``webhook-id``, ``webhook-timestamp``,
``webhook-signature``) and checks every new subscription with a signed
``{"type": "verification", "challenge": ...}`` request that must be answered with the
challenge within about 5 s. Hermes Agent's webhook platform verifies the same algorithm
under the Svix header names (``svix-id``, ``svix-timestamp``, ``svix-signature``), but it
cannot echo a challenge. This process sits in between:

  Forkline --(webhook-*, key A)--> receiver --(svix-*, key B, loopback)--> Hermes :8644

* answers the verification request (after checking its signature);
* verifies the signature and the timestamp of every event, with key A;
* deduplicates on ``webhook-id`` (Forkline delivers at least once);
* forwards the body unchanged, signed again with key B, and answers Forkline 2xx only when
  Hermes accepted it, so a Hermes that is down or busy makes Forkline retry (30 s, 2 min,
  5 min, 10 min) instead of losing the event;
* caps the body size, the connections, the time a client may take to send a request, the rate of
  FAILED verifications (a separate bucket: unsigned traffic can never make a signed delivery get
  429) and the rate of forwards to Hermes.

It holds the two signing keys and nothing else: never the Forkline API token.
Standard library only. Based on the receiver in the Forkline documentation
("Coordinate runners from an agent").
"""

from __future__ import annotations

import base64
import binascii
import collections
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = logging.getLogger("forkline-receiver")

EVENT_PATH = "/hooks/forkline"
HEALTH_PATH = "/healthz"
MSG_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")


# --------------------------------------------------------------------------- signing


def decode_secret(secret: str) -> bytes:
    """Decode a ``whsec_`` secret (base64 of 24 to 64 bytes); raise ValueError otherwise."""
    if not secret.startswith("whsec_"):
        raise ValueError("secret must start with whsec_")
    try:
        key = base64.b64decode(secret[len("whsec_"):], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("secret is not valid base64") from exc
    if not 24 <= len(key) <= 64:
        raise ValueError("secret must decode to 24 to 64 bytes")
    return key


def sign(key: bytes, msg_id: str, timestamp: str, body: bytes) -> str:
    """Standard Webhooks signature: ``v1,`` + base64 HMAC-SHA256 of ``id.timestamp.body``."""
    signed = msg_id.encode() + b"." + timestamp.encode() + b"." + body
    return "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()


def verify(key: bytes, msg_id: str, timestamp: str, signature_header: str, body: bytes,
           now: float, tolerance: int) -> bool:
    """True when one ``v1`` entry of the header matches and the timestamp is fresh."""
    if not (msg_id and timestamp and signature_header):
        return False
    try:
        if abs(now - int(timestamp)) > tolerance:
            return False
    except ValueError:
        return False
    expected = sign(key, msg_id, timestamp, body).encode()
    for entry in signature_header.split():
        version, _, _ = entry.partition(",")
        # bytes, not str: compare_digest raises TypeError on a non-ASCII str, and the header is
        # attacker-controlled. Several entries (key rotation) are space separated.
        if version == "v1" and hmac.compare_digest(entry.encode("utf-8", "replace"), expected):
            return True
    return False


# --------------------------------------------------------------------------- state


class RateLimiter:
    """Sliding window: at most ``limit`` calls in any ``window`` seconds."""

    def __init__(self, limit: int, window: float = 60.0):
        self.limit = limit
        self.window = window
        self._hits: collections.deque[float] = collections.deque()
        self._lock = threading.Lock()

    def allow(self, now: float) -> bool:
        with self._lock:
            while self._hits and now - self._hits[0] >= self.window:
                self._hits.popleft()
            if len(self._hits) >= self.limit:
                return False
            self._hits.append(now)
            return True


class Dedupe:
    """ids of events already accepted by Hermes, kept for ``ttl`` seconds, at most ``cap``."""

    def __init__(self, ttl: float = 3600.0, cap: int = 4096):
        self.ttl = ttl
        self.cap = cap
        self._ids: collections.OrderedDict[str, float] = collections.OrderedDict()
        self._inflight: set[str] = set()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        while self._ids:
            oldest, at = next(iter(self._ids.items()))
            if now - at >= self.ttl or len(self._ids) > self.cap:
                del self._ids[oldest]
            else:
                break

    def done(self, msg_id: str, now: float) -> bool:
        with self._lock:
            self._prune(now)
            return msg_id in self._ids

    def begin(self, msg_id: str) -> bool:
        """Claim an id for forwarding; False when another thread is already forwarding it."""
        with self._lock:
            if msg_id in self._inflight:
                return False
            self._inflight.add(msg_id)
            return True

    def finish(self, msg_id: str, now: float, ok: bool) -> None:
        with self._lock:
            self._inflight.discard(msg_id)
            if ok:
                self._ids[msg_id] = now
                self._prune(now)


# --------------------------------------------------------------------------- core


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102
        return None


class Config:
    def __init__(self, env):
        self.inbound_key = decode_secret(env["FORKLINE_WEBHOOK_SECRET"])
        self.outbound_key = decode_secret(env["HERMES_FORWARD_SECRET"])
        self.hermes_url = env.get("HERMES_ROUTE_URL", "http://127.0.0.1:8644/webhooks/forkline")
        self.port = int(env.get("LISTEN_PORT", "8080"))
        self.max_body = int(env.get("MAX_BODY_BYTES", str(128 * 1024)))
        self.tolerance = int(env.get("TIMESTAMP_TOLERANCE_SECONDS", "300"))
        self.forward_timeout = float(env.get("FORWARD_TIMEOUT_SECONDS", "8"))
        self.failed_per_minute = int(env.get("FAILED_VERIFICATIONS_PER_MINUTE", "30"))
        self.read_deadline = float(env.get("READ_DEADLINE_SECONDS", "10"))
        self.forward_per_minute = int(env.get("FORWARD_PER_MINUTE", "50"))
        self.max_connections = int(env.get("MAX_CONNECTIONS", "32"))


def forward_to_hermes(config: Config, msg_id: str, body: bytes, now: float) -> int:
    """POST the event to Hermes, re-signed. Returns the HTTP status, 0 when unreachable."""
    timestamp = str(int(now))
    request = urllib.request.Request(
        config.hermes_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "svix-id": msg_id,
            "svix-timestamp": timestamp,
            "svix-signature": sign(config.outbound_key, msg_id, timestamp, body),
        },
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=config.forward_timeout) as response:
            response.read(4096)
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code
    except (OSError, ValueError):
        return 0


class Receiver:
    """Request logic without any socket handling, so tests can drive it directly."""

    def __init__(self, config: Config, forward=forward_to_hermes, clock=time.time):
        self.config = config
        self.forward = forward
        self.clock = clock
        self.failures = RateLimiter(config.failed_per_minute)
        self.forwards = RateLimiter(config.forward_per_minute)
        self.dedupe = Dedupe()

    def process(self, headers, body: bytes):
        """Return ``(status, json_body, extra_headers)`` for a POST to the event path."""
        now = self.clock()
        msg_id = headers.get("webhook-id", "")
        if not verify(self.config.inbound_key, msg_id, headers.get("webhook-timestamp", ""),
                      headers.get("webhook-signature", ""), body, now, self.config.tolerance):
            # Only failures are limited, in their own bucket: a signed delivery never reaches this
            # line, so an unsigned flood cannot push Forkline into 429s (20 consecutive failures
            # suspend a subscription).
            if not self.failures.allow(now):
                return 429, {"error": "too many failed requests"}, {"Retry-After": "30"}
            LOG.warning("rejected request: invalid signature or timestamp")
            return 401, {"error": "invalid signature"}, {}
        try:
            message = json.loads(body)
        except ValueError:
            return 400, {"error": "body is not JSON"}, {}
        if not isinstance(message, dict):
            return 400, {"error": "body is not a JSON object"}, {}

        if message.get("type") == "verification":
            challenge = message.get("challenge")
            if not isinstance(challenge, str):
                return 400, {"error": "missing challenge"}, {}
            LOG.info("answered subscription verification")
            return 200, {"challenge": challenge}, {}

        if not MSG_ID_RE.match(msg_id):
            return 400, {"error": "bad webhook-id"}, {}
        if self.dedupe.done(msg_id, now):
            LOG.info("duplicate delivery %s", msg_id)
            return 200, {"status": "duplicate"}, {}
        if not self.dedupe.begin(msg_id):
            return 503, {"error": "delivery in progress"}, {"Retry-After": "5"}
        ok = False
        try:
            if not self.forwards.allow(now):
                LOG.warning("forward rate limit reached, asking Forkline to retry %s", msg_id)
                return 503, {"error": "busy"}, {"Retry-After": "30"}
            status = self.forward(self.config, msg_id, body, now)
            ok = 200 <= status < 300
            name = message.get("name") if isinstance(message.get("name"), str) else "?"
            if ok:
                LOG.info("forwarded %s (%s) to hermes: %s", msg_id, name[:64], status)
                return 200, {"status": "accepted"}, {}
            LOG.error("hermes did not accept %s (%s): status %s", msg_id, name[:64], status)
            if status in (0, 429) or status >= 500:
                return 503, {"error": "hermes unavailable"}, {"Retry-After": "30"}
            return 502, {"error": "hermes refused the event"}, {}
        finally:
            self.dedupe.finish(msg_id, self.clock(), ok)


# --------------------------------------------------------------------------- HTTP


def make_handler(receiver: Receiver):
    config = receiver.config

    class Handler(BaseHTTPRequestHandler):
        timeout = 5  # idle timeout of one socket operation
        server_version = "forkline-receiver"
        sys_version = ""

        def setup(self):
            super().setup()
            # Absolute deadline for receiving the request line, headers and body. The idle timeout
            # above resets on every byte, so a client sending one byte every few seconds would
            # hold its connection slot (and starve /healthz) for as long as it likes. A timer
            # closes the socket instead; it is cancelled once the request has been read.
            self._deadline = threading.Timer(config.read_deadline, self._abort)
            self._deadline.daemon = True
            self._deadline.start()

        def _abort(self):
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        def _request_read(self):
            self._deadline.cancel()

        def finish(self):
            self._deadline.cancel()
            super().finish()

        def log_message(self, fmt, *args):  # request lines are logged by Receiver
            LOG.debug(fmt, *args)

        def _send(self, status, payload, extra=None):
            self._request_read()
            data = json.dumps(payload).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)
            except OSError:  # the client left, or the read deadline closed the socket
                self.close_connection = True

        def do_GET(self):  # noqa: N802
            if self.path == HEALTH_PATH:
                self._send(200, {"status": "ok"})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path != EVENT_PATH:
                self._send(404, {"error": "not found"})
                return
            if "Transfer-Encoding" in self.headers:
                self._send(411, {"error": "Content-Length required"})
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._send(411, {"error": "Content-Length required"})
                return
            if length < 0:
                self._send(400, {"error": "bad Content-Length"})
                return
            if length > config.max_body:
                self._send(413, {"error": "body too large"})
                return
            try:
                body = self.rfile.read(length)
            except OSError:
                return
            self._request_read()
            if len(body) != length:
                self._send(400, {"error": "short body"})
                return
            status, payload, extra = receiver.process(self.headers, body)
            self._send(status, payload, extra)

        def do_PUT(self):  # noqa: N802
            self._send(405, {"error": "method not allowed"})

        do_DELETE = do_PATCH = do_PUT

    return Handler


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, max_connections):
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(max_connections)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)  # over the limit: drop the connection
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def main() -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        config = Config(os.environ)
    except (KeyError, ValueError) as exc:
        LOG.error("invalid configuration: %s", exc if isinstance(exc, ValueError)
                  else f"missing environment variable {exc}")
        return 1
    server = BoundedServer(("0.0.0.0", config.port), make_handler(Receiver(config)),
                           config.max_connections)
    LOG.info("listening on :%d, forwarding to %s", config.port, config.hermes_url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
