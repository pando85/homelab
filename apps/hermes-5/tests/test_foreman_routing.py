#!/usr/bin/env python3
"""Per-workflow reply routing: capture on human turns, durable lookup for events.

Stdlib only; drives files/foreman_routing.py directly with fake session contexts.
Run: ``python3 apps/hermes-5/tests/test_foreman_routing.py``
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHART = HERE.parent
sys.path.insert(0, str(CHART / "files"))
import foreman_routing as fr  # noqa: E402

START = "mcp__forkline__start_task"
CONTINUE = "mcp__forkline__continue_task"
RESULT = "mcp__forkline__get_task_result"


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        os.environ["HERMES_HOME"] = self._tmp.name
        self.session = {}
        self._orig_session = fr._session
        fr._session = lambda name: self.session.get(name, "")
        self.addCleanup(setattr, fr, "_session", self._orig_session)

    def human(self, chat="7055881", thread="2456653"):
        self.session = {
            "HERMES_SESSION_PLATFORM": "telegram",
            "HERMES_SESSION_CHAT_ID": chat,
            "HERMES_SESSION_THREAD_ID": thread,
        }

    def background(self):
        self.session = {"HERMES_SESSION_PLATFORM": "webhook"}

    def start(self, cid="h5-test-workflow"):
        args = {"repository_id": "r", "name": "n", "correlation_id": cid,
                "idempotency_key": cid + "-start-1"}
        block = fr.before_tool(tool_name=START, args=args)
        self.assertIsNone(block)
        fr.after_tool(tool_name=START, args=args,
                      result=json.dumps({"task_id": "11111111-2222-3333-4444-555555555555",
                                         "status": "running"}))
        return args

    def test_human_topic_turn_captures_destination(self):
        self.human()
        self.start()
        self.assertEqual(fr._lookup("h5-test-workflow"), ("7055881", "2456653"))

    def test_two_topics_same_repo_stay_separate(self):
        self.human(thread="111")
        self.start("h5-blog-post")
        self.human(thread="222")
        self.start("h5-ci-incident")
        self.assertEqual(fr._lookup("h5-blog-post"), ("7055881", "111"))
        self.assertEqual(fr._lookup("h5-ci-incident"), ("7055881", "222"))

    def test_event_resolves_saved_destination(self):
        self.human()
        self.start()
        keep, out = fr.resolve_event({"name": "task.completed",
                                      "data": {"correlation_id": "h5-test-workflow",
                                               "task_id": "11111111-2222-3333-4444-555555555555"}})
        self.assertTrue(keep)
        self.assertEqual((out["delivery_chat_id"], out["delivery_thread_id"]),
                         ("7055881", "2456653"))

    def test_unknown_origin_falls_back_to_home_not_a_topic(self):
        keep, out = fr.resolve_event({"name": "task.completed",
                                      "data": {"correlation_id": "h5-never-seen"}})
        self.assertTrue(keep)
        self.assertEqual((out["delivery_chat_id"], out["delivery_thread_id"]), ("", ""))

    def test_payload_cannot_inject_a_destination(self):
        self.human()
        self.start()
        keep, out = fr.resolve_event({"name": "task.completed",
                                      "data": {"correlation_id": "h5-test-workflow"},
                                      "delivery_chat_id": "evil",
                                      "delivery_thread_id": "999"})
        self.assertTrue(keep)
        self.assertEqual((out["delivery_chat_id"], out["delivery_thread_id"]),
                         ("7055881", "2456653"))

    def test_background_cannot_start_unrouted_workflow(self):
        self.background()
        block = fr.before_tool(tool_name=START, args={"correlation_id": "h5-orphan"})
        self.assertIsNotNone(block)
        self.assertEqual(block["action"], "block")

    def test_background_can_continue_routed_workflow(self):
        self.human()
        self.start()
        self.background()
        block = fr.before_tool(tool_name=CONTINUE, args={
            "task_id": "11111111-2222-3333-4444-555555555555", "prompt": "next"})
        self.assertIsNone(block)

    def test_background_cannot_rebind_destination(self):
        self.human(thread="111")
        self.start()
        # a different human topic later must not steal the existing workflow
        self.human(thread="222")
        fr.before_tool(tool_name=START, args={"correlation_id": "h5-test-workflow"})
        self.assertEqual(fr._lookup("h5-test-workflow"), ("7055881", "111"))

    def test_bridge_call_is_unwrapped(self):
        self.background()
        block = fr.before_tool(tool_name="tool_call", args={
            "name": START, "arguments": {"correlation_id": "h5-orphan"}})
        self.assertIsNotNone(block)

    def test_survives_process_restart(self):
        self.human()
        self.start()
        # fresh process = the webhook route script after a gateway restart
        script = CHART / "files" / "forkline_route.py"
        env = {**os.environ, "HERMES_HOME": self._tmp.name,
               "PYTHONDONTWRITEBYTECODE": "1"}
        # emulate the deployed layout: scripts/ + plugins/foreman-routing/
        root = Path(self._tmp.name)
        (root / "scripts").mkdir()
        (root / "plugins" / "foreman-routing").mkdir(parents=True)
        (root / "scripts" / "forkline_route.py").write_text(script.read_text())
        (root / "plugins" / "foreman-routing" / "foreman_routing.py").write_text(
            (CHART / "files" / "foreman_routing.py").read_text())
        done = subprocess.run(
            [sys.executable, str(root / "scripts" / "forkline_route.py")],
            input=json.dumps({"name": "task.completed",
                              "data": {"correlation_id": "h5-test-workflow"}}),
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual((out["delivery_chat_id"], out["delivery_thread_id"]),
                         ("7055881", "2456653"))

    def test_route_script_bad_input_is_silent_not_crash(self):
        script = CHART / "files" / "forkline_route.py"
        root = Path(self._tmp.name)
        (root / "scripts").mkdir()
        (root / "plugins" / "foreman-routing").mkdir(parents=True)
        (root / "scripts" / "forkline_route.py").write_text(script.read_text())
        (root / "plugins" / "foreman-routing" / "foreman_routing.py").write_text(
            (CHART / "files" / "foreman_routing.py").read_text())
        done = subprocess.run(
            [sys.executable, str(root / "scripts" / "forkline_route.py")],
            input="not json", capture_output=True, text=True,
            env={**os.environ, "HERMES_HOME": self._tmp.name}, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.strip(), "[SILENT]")


if __name__ == "__main__":
    unittest.main(verbosity=2)