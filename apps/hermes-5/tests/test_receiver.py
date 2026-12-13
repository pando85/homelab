#!/usr/bin/env python3
"""Behaviour tests for the Forkline -> Hermes receiver and the subscription keeper.

The receiver runs as a real HTTP server on an ephemeral port in front of a fake Hermes route,
with throwaway secrets generated in-process (never printed). Covered: challenge echo, good and
bad signature, stale timestamp, duplicate ``webhook-id``, oversized body, missing length, Hermes
down or busy (Forkline must see a 5xx so it retries), re-signing, rate limits, and the keeper's
request and schedule. Interoperability with Hermes' own Svix validation runs against the pinned
Hermes release, fetched once into ``~/.cache/homelab-hermes`` (see ``hermes_source.py``).

Run: ``python3 apps/hermes-5/tests/test_receiver.py``
"""

from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
FILES = os.path.join(HERE, "..", "files")


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, os.path.join(FILES, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


receiver = _load("receiver")
keeper = _load("keeper")


def new_secret() -> str:
    return "whsec_" + base64.b64encode(os.urandom(32)).decode()


class FakeHermes:
    """A Hermes route that records what it gets and answers with a chosen status."""

    def __init__(self):
        self.status = 202
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((dict(self.headers), body))
                self.send_response(outer.status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/webhooks/forkline"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.inbound = new_secret()
        self.outbound = new_secret()
        self.hermes = FakeHermes()
        self.addCleanup(self.hermes.close)
        self.env = {
            "FORKLINE_WEBHOOK_SECRET": self.inbound,
            "HERMES_FORWARD_SECRET": self.outbound,
            "HERMES_ROUTE_URL": self.hermes.url,
            "MAX_BODY_BYTES": "2048",
        }
        self.start()

    def start(self, **extra):
        self.env.update(extra)
        self.config = receiver.Config(self.env)
        self.core = receiver.Receiver(self.config)
        self.server = receiver.BoundedServer(("127.0.0.1", 0), receiver.make_handler(self.core),
                                             self.config.max_connections)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_port

    # -- helpers
    def signed(self, body: bytes, msg_id="evt_1", timestamp=None, key=None):
        timestamp = str(int(time.time()) if timestamp is None else timestamp)
        key = key or receiver.decode_secret(self.inbound)
        return {
            "webhook-id": msg_id,
            "webhook-timestamp": timestamp,
            "webhook-signature": receiver.sign(key, msg_id, timestamp, body),
            "Content-Type": "application/json",
        }

    def post(self, body: bytes, headers=None, path="/hooks/forkline"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", path, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = response.read()
        conn.close()
        return response.status, (json.loads(payload) if payload else None), response

    @staticmethod
    def event(name="task.completed"):
        return json.dumps({"eventId": "evt_1", "name": name, "timestamp": "2026-12-13T10:00:00Z",
                           "data": {"task_id": "t1", "correlation_id": "h5-demo"},
                           "cursor": "c1"}).encode()

    # -- verification request
    def test_challenge_is_echoed(self):
        body = json.dumps({"type": "verification", "challenge": "abc123"}).encode()
        status, answer, response = self.post(body, self.signed(body, "msg_verification_1"))
        self.assertEqual(status, 200)
        self.assertEqual(answer, {"challenge": "abc123"})
        self.assertEqual(response.getheader("Content-Type"), "application/json")
        self.assertEqual(self.hermes.requests, [])  # never forwarded

    def test_challenge_with_bad_signature_is_refused(self):
        body = json.dumps({"type": "verification", "challenge": "abc123"}).encode()
        headers = self.signed(body, "msg_verification_1", key=receiver.decode_secret(new_secret()))
        status, answer, _ = self.post(body, headers)
        self.assertEqual(status, 401)
        self.assertNotIn("challenge", answer)

    def test_verification_without_challenge(self):
        body = json.dumps({"type": "verification"}).encode()
        self.assertEqual(self.post(body, self.signed(body, "msg_verification_2"))[0], 400)

    # -- events
    def test_good_event_is_forwarded_resigned(self):
        body = self.event()
        status, answer, _ = self.post(body, self.signed(body))
        self.assertEqual((status, answer), (200, {"status": "accepted"}))
        (headers, forwarded), = self.hermes.requests
        self.assertEqual(forwarded, body)  # byte for byte
        headers = {k.lower(): v for k, v in headers.items()}
        self.assertEqual(headers["svix-id"], "evt_1")
        key = receiver.decode_secret(self.outbound)
        # Hermes' route must accept it under the Svix header names with key B ...
        self.assertTrue(receiver.verify(key, headers["svix-id"], headers["svix-timestamp"],
                                        headers["svix-signature"], forwarded, time.time(), 300))
        # ... and never with the Forkline key A, and no Forkline header leaks through
        self.assertFalse(receiver.verify(receiver.decode_secret(self.inbound), "evt_1",
                                         headers["svix-timestamp"], headers["svix-signature"],
                                         forwarded, time.time(), 300))
        self.assertNotIn("webhook-signature", headers)

    def test_bad_signature(self):
        body = self.event()
        headers = self.signed(body)
        headers["webhook-signature"] = "v1," + base64.b64encode(b"x" * 32).decode()
        self.assertEqual(self.post(body, headers)[0], 401)
        self.assertEqual(self.hermes.requests, [])

    def test_tampered_body(self):
        body = self.event()
        self.assertEqual(self.post(body.replace(b"t1", b"t2"), self.signed(body))[0], 401)

    def test_missing_headers(self):
        self.assertEqual(self.post(self.event(), {"Content-Type": "application/json"})[0], 401)

    def test_stale_and_future_timestamp(self):
        body = self.event()
        for offset in (-600, 600):
            headers = self.signed(body, timestamp=int(time.time()) + offset)
            self.assertEqual(self.post(body, headers)[0], 401, offset)
        self.assertEqual(self.hermes.requests, [])

    def test_duplicate_webhook_id_is_forwarded_once(self):
        body = self.event()
        self.assertEqual(self.post(body, self.signed(body))[0], 200)
        # a retry has the same id and a fresh timestamp and signature
        status, answer, _ = self.post(body, self.signed(body, timestamp=int(time.time()) + 1))
        self.assertEqual((status, answer), (200, {"status": "duplicate"}))
        self.assertEqual(len(self.hermes.requests), 1)

    def test_hermes_down_makes_forkline_retry_and_the_retry_goes_through(self):
        body = self.event()
        self.hermes.status = 500
        status, _, response = self.post(body, self.signed(body))
        self.assertEqual(status, 503)
        self.assertEqual(response.getheader("Retry-After"), "30")
        self.hermes.status = 202  # Hermes is back: the retry must be forwarded, not deduplicated
        self.assertEqual(self.post(body, self.signed(body))[0], 200)
        self.assertEqual(len(self.hermes.requests), 2)

    def test_hermes_unreachable(self):
        self.hermes.close()
        body = self.event()
        self.assertEqual(self.post(body, self.signed(body))[0], 503)

    def test_hermes_refusing_the_event_is_a_502(self):
        self.hermes.status = 401
        body = self.event()
        self.assertEqual(self.post(body, self.signed(body))[0], 502)

    def test_forward_rate_limit_asks_for_a_retry(self):
        self.core.forwards = receiver.RateLimiter(1)
        for index, expected in enumerate((200, 503)):
            body = self.event()
            status, _, _ = self.post(body, self.signed(body, msg_id=f"evt_{index}"))
            self.assertEqual(status, expected)
        self.assertEqual(len(self.hermes.requests), 1)

    def test_only_failed_verifications_are_rate_limited(self):
        self.core.failures = receiver.RateLimiter(2)
        statuses = [self.post(b"{}", {"Content-Length": "2"})[0] for _ in range(3)]
        self.assertEqual(statuses, [401, 401, 429])

    def test_an_unsigned_flood_does_not_starve_a_signed_delivery(self):
        self.core.failures = receiver.RateLimiter(2)
        for _ in range(50):
            self.post(b"{}", {"Content-Length": "2"})
        self.assertEqual(self.post(b"{}", {"Content-Length": "2"})[0], 429)  # the flood is limited
        body = self.event()
        for index in range(5):  # signed deliveries still go through, one after the other
            status, _, _ = self.post(body, self.signed(body, msg_id=f"evt_flood_{index}"))
            self.assertEqual(status, 200, index)
        self.assertEqual(len(self.hermes.requests), 5)

    def test_several_signatures_in_one_header_during_a_key_rotation(self):
        body = self.event()
        headers = self.signed(body)
        old = receiver.sign(receiver.decode_secret(new_secret()), "evt_1", headers["webhook-timestamp"], body)
        for header in (old + " " + headers["webhook-signature"], headers["webhook-signature"] + " " + old):
            self.assertEqual(self.post(body, {**headers, "webhook-signature": header}, )[0], 200)
            self.hermes.requests.clear()
            self.core.dedupe = receiver.Dedupe()
        self.assertEqual(self.post(body, {**headers, "webhook-signature": old})[0], 401)

    def test_non_ascii_signature_header_is_a_401_not_a_crash(self):
        body = self.event()
        headers = self.signed(body)
        sock = __import__("socket").create_connection(("127.0.0.1", self.port), timeout=5)
        raw = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k != "webhook-signature")
        sock.sendall(b"POST /hooks/forkline HTTP/1.1\r\nContent-Length: " + str(len(body)).encode()
                     + b"\r\n" + raw.encode() + "webhook-signature: v1,caf\u00e9\r\n\r\n".encode("latin-1")
                     + body)
        self.assertIn(b" 401 ", sock.recv(4096).split(b"\r\n")[0])
        sock.close()
        self.assertEqual(receiver.verify(receiver.decode_secret(self.inbound), "id", str(int(time.time())),
                                         "v1,caf\u00e9 v1,\ud800", b"{}", time.time(), 300), False)
        self.assertEqual(self.post(body, self.signed(body))[0], 200)  # and the receiver still works

    def test_trickling_client_is_cut_off_at_an_absolute_deadline(self):
        import socket
        self.start(READ_DEADLINE_SECONDS="1.5", MAX_CONNECTIONS="2")
        socks = []
        for _ in range(2):  # fills both slots; each byte arrives well inside the 5 s idle timeout
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            sock.sendall(b"POST /hooks/forkline HTTP/1.1\r\nContent-Length: 100\r\n")
            socks.append(sock)
        started = time.time()
        closed_at = None
        while time.time() - started < 6:
            time.sleep(0.4)
            try:
                for sock in socks:
                    sock.sendall(b"X-Slow: 1\r\n")  # one small write every 0.4 s
            except OSError:
                closed_at = time.time() - started
                break
        self.assertIsNotNone(closed_at, "the receiver kept a trickling connection open")
        self.assertLess(closed_at, 4)
        health = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)  # slots are free again
        health.request("GET", "/healthz")
        self.assertEqual(health.getresponse().status, 200)
        health.close()
        for sock in socks:
            sock.close()

    def test_non_object_json_and_bad_id(self):
        body = b"[1, 2]"
        self.assertEqual(self.post(body, self.signed(body))[0], 400)
        body = self.event()
        self.assertEqual(self.post(body, self.signed(body, msg_id="bad id/with spaces"))[0], 400)

    # -- size and framing
    def test_oversized_body_is_refused_before_reading(self):
        body = b"x" * 4096
        status, _, _ = self.post(body, self.signed(body))
        self.assertEqual(status, 413)
        self.assertEqual(self.hermes.requests, [])

    def test_missing_content_length_and_chunked(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/hooks/forkline")
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 411)
        conn.close()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/hooks/forkline")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 411)
        conn.close()

    def test_paths_and_methods(self):
        self.assertEqual(self.post(b"{}", {}, path="/other")[0], 404)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/healthz")
        self.assertEqual(conn.getresponse().status, 200)
        conn.request("GET", "/hooks/forkline")
        self.assertEqual(conn.getresponse().status, 404)
        conn.close()

    def test_slow_client_does_not_hold_a_thread_forever(self):
        import socket
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        sock.sendall(b"POST /hooks/forkline HTTP/1.1\r\nContent-Length: 10\r\n\r\nab")
        started = time.time()
        sock.settimeout(10)
        data = sock.recv(4096)  # the handler gives up (socket timeout) and closes
        self.assertLess(time.time() - started, 9)
        self.assertNotIn(b" 200 ", data)
        sock.close()

    # -- configuration
    def test_secrets_are_validated(self):
        for bad in ("", "plain", "whsec_!!!", "whsec_" + base64.b64encode(b"short").decode()):
            with self.assertRaises(ValueError):
                receiver.decode_secret(bad)
        receiver.decode_secret(new_secret())


class KeeperTest(unittest.TestCase):
    def test_request_shape(self):
        secret = new_secret()
        body = keeper.build_request({"DELIVERY_URL": "https://hermes-5.example.test/hooks/forkline",
                                     "FORKLINE_WEBHOOK_SECRET": secret})
        self.assertEqual(body["name"], "task.completed")
        self.assertEqual(body["arguments"]["types"][0], "task.completed")
        self.assertEqual(body["delivery"], {"url": "https://hermes-5.example.test/hooks/forkline",
                                            "secret": secret})
        self.assertEqual(body["ttl_ms"], 604800000)

    def test_schedule(self):
        now = 1_000_000.0
        soon = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 4 * 3600))
        self.assertEqual(keeper.next_delay(200, {"refresh_before": soon}, 21600, 120, now), 7200)
        far = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 100 * 3600))
        self.assertEqual(keeper.next_delay(200, {"refresh_before": far}, 21600, 120, now), 21600)
        self.assertEqual(keeper.next_delay(200, {}, 21600, 120, now), 21600)
        self.assertEqual(keeper.next_delay(503, None, 21600, 120, now), 120)
        self.assertEqual(keeper.next_delay(0, None, 21600, 120, now), 120)

    def test_subscribe_sends_token_and_never_follows_redirects(self):
        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                seen["auth"] = self.headers["Authorization"]
                seen["path"] = self.path
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"id": "s1", "refresh_before": "2030-01-01T00:00:00Z"}')

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        token = "tok-" + base64.b64encode(os.urandom(6)).decode()
        env = {"FORKLINE_TOKEN": token, "FORKLINE_API_URL": f"http://127.0.0.1:{server.server_port}",
               "FORKLINE_WEBHOOK_SECRET": new_secret(), "DELIVERY_URL": "https://x.test/hooks/forkline"}
        status, answer = keeper.subscribe(env, keeper.build_request(env))
        self.assertEqual((status, answer["id"]), (201, "s1"))
        self.assertEqual(seen["auth"], "Bearer " + token)
        self.assertEqual(seen["path"], "/v1/event-subscriptions")
        self.assertEqual(seen["body"]["delivery"]["url"], "https://x.test/hooks/forkline")


class HermesInteropTest(unittest.TestCase):
    """The re-signed request must pass Hermes' own Svix validation, unchanged.

    Runs the pinned Hermes release in a subprocess (``hermes_source.locate`` fetches it once into
    ``~/.cache/homelab-hermes``; skipped with the reason when that is impossible, for example
    offline without ``HERMES_SRC``/``HERMES_PYTHON``).
    """

    CHECK = r"""
import json, os, sys
sys.path.insert(0, os.environ["H_SRC"])
from gateway.platforms.webhook import WebhookAdapter
adapter = WebhookAdapter.__new__(WebhookAdapter)
args = json.loads(sys.stdin.read())
body = args["body"].encode()
print("RESULT", adapter._validate_svix_signature(body=body + args["extra"].encode(), secret=args["secret"],
      msg_id="evt_1", timestamp=args["stamp"], signature_header=args["signature"]))
"""

    def validate(self, extra: str) -> bool:
        import hermes_source
        import subprocess

        src, python = hermes_source.locate()
        secret = new_secret()
        body = ReceiverTest.event()
        stamp = str(int(time.time()))
        signature = receiver.sign(receiver.decode_secret(secret), "evt_1", stamp, body)
        done = subprocess.run(
            [python, "-I", "-c", self.CHECK], input=json.dumps(
                {"body": body.decode(), "extra": extra, "secret": secret, "stamp": stamp,
                 "signature": signature}),
            env={"PATH": os.environ.get("PATH", ""), "H_SRC": src}, capture_output=True, text=True,
            timeout=120)
        lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
        self.assertTrue(lines, done.stderr[-1500:])
        return lines[-1] == "RESULT True"

    def test_hermes_accepts_the_forwarded_request(self):
        self.assertTrue(self.validate(""))

    def test_hermes_rejects_a_changed_body(self):
        self.assertFalse(self.validate(" "))


if __name__ == "__main__":
    unittest.main(verbosity=2)
