#!/usr/bin/env python3
"""The managed config must leave every Hermes entry point without shell, files, web or memory.

Runs the pinned Hermes release's own code (``hermes_source.locate``: shallow clone and virtualenv
cached under ``~/.cache/homelab-hermes``) in a subprocess against the chart's managed config and
asks it what each entry point would be given: the gateway platforms (Telegram, the webhook route),
cron, and the dashboard chat (the ``cli`` platform, which the dashboard's PTY runs). A control run
without the managed config proves the probe sees the tools it is meant to exclude.

Run: ``python3 apps/hermes-5/tests/test_hermes_toolsets.py``
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermes_source  # noqa: E402

MANAGED = os.path.join(hermes_source.CHART, "files", "hermes-managed-config.yaml")
MCP = {"forkline", "homelab-grafana"}
# natives that may remain; the rest of the native tool surface is the thing under test
HARMLESS_NATIVE_TOOLS = {"todo", "clarify"}

PROBE = r"""
import json, os, sys
sys.path.insert(0, os.environ["H_SRC"])
from hermes_cli.config import load_config
from hermes_cli.tools_config import _get_platform_tools
from model_tools import get_tool_definitions
from cron.scheduler import _resolve_cron_disabled_toolsets
from gateway.platforms.webhook import WebhookAdapter

# Tools hide themselves when a dependency or credential is missing. Drop those gates so the probe
# sees what the configuration alone allows, not what this bare virtualenv happens to lack.
from tools.registry import registry
gated = 0
for entry in registry._snapshot_entries():
    if entry.check_fn:
        entry.check_fn = None
        gated += 1

cfg = load_config()
agent_disabled = list((cfg.get("agent") or {}).get("disabled_toolsets") or [])

def tools(enabled, disabled):
    return sorted(t["function"]["name"] for t in
                  get_tool_definitions(enabled_toolsets=sorted(enabled), disabled_toolsets=disabled, quiet_mode=True))

out = {"agent_disabled": agent_disabled, "registered_tools": len(registry._snapshot_entries()), "ungated": gated}
for platform in ("cli", "telegram", "webhook", "api_server", "discord", "cron"):
    enabled = _get_platform_tools(cfg, platform)
    disabled = _resolve_cron_disabled_toolsets(cfg) if platform == "cron" else agent_disabled
    out[platform] = {"toolsets": sorted(enabled), "tools": tools(enabled, disabled)}

# the webhook route: the adapter's per-route override, substituted as the platform list exactly as
# gateway/run.py::_resolve_enabled_toolsets_for_source does
from gateway.config import Platform, load_gateway_config
webhook = load_gateway_config().platforms.get(Platform.WEBHOOK)
if webhook is not None and webhook.enabled:
    adapter = WebhookAdapter(webhook)
    class Source: chat_id = "webhook:forkline:delivery-1"
    override = adapter.toolsets_for_source(Source())
    routed = dict(cfg); routed["platform_toolsets"] = dict(cfg.get("platform_toolsets") or {}, webhook=override)
    enabled = _get_platform_tools(routed, "webhook")
    out["route"] = {"override": override, "toolsets": sorted(enabled), "tools": tools(enabled, agent_disabled)}

# the dashboard chat: its PTY runs the TUI, whose gateway builds the toolset list itself
# (tui_gateway/server.py::_load_enabled_toolsets) and hands it to the agent without
# agent.disabled_toolsets. A None result means "every toolset" (config load failed).
import tui_gateway.server as tui
tui_enabled = tui._load_enabled_toolsets()
out["tui"] = {"toolsets": None if tui_enabled is None else sorted(tui_enabled),
              "tools": None if tui_enabled is None else tools(tui_enabled, []),
              # behind the tool_search bridge: what the bridge can reach
              "catalog": None if tui_enabled is None else sorted(t["function"]["name"] for t in get_tool_definitions(
                  enabled_toolsets=sorted(tui_enabled), quiet_mode=True, skip_tool_search_assembly=True))}

# output preferences and the switches that stop anything persisting worker text
from gateway.display_config import resolve_display_setting
from agent.background_review import load_background_review_settings
from agent import curator
review_enabled, _ = load_background_review_settings()
out["prefs"] = {
    "tool_progress": {p: resolve_display_setting(cfg, p, "tool_progress") for p in ("telegram", "webhook", "cli")},
    "show_reasoning": resolve_display_setting(cfg, "telegram", "show_reasoning"),
    "streaming": (cfg.get("streaming") or {}).get("enabled"),
    "background_review": review_enabled,
    "curator": curator.is_enabled(),
    "memory": {k: (cfg.get("memory") or {}).get(k) for k in ("memory_enabled", "user_profile_enabled", "nudge_interval")},
    "skill_nudge": (cfg.get("skills") or {}).get("creation_nudge_interval"),
    "max_turns": (cfg.get("agent") or {}).get("max_turns"),
    "session_reset": (cfg.get("session_reset") or {}).get("mode"),
}

from hermes_cli.runtime_provider import resolve_runtime_provider
try:
    runtime = resolve_runtime_provider(requested=None)
    out["runtime"] = {k: runtime.get(k) for k in ("provider", "base_url", "api_key", "source")}
except Exception as error:  # the control run has no provider configured
    out["runtime"] = {"error": type(error).__name__}
out["runtime"]["model"] = (cfg.get("model") or {}).get("default")  # what the agent starts with
print("RESULT " + json.dumps(out))
"""


def probe(managed: bool, auth: dict | None = None) -> dict:
    src, python = hermes_source.locate()
    with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as managed_dir:
        # the volume's config.yaml as a fresh instance has it: the image seeds it from its example file
        shutil.copy(os.path.join(src, "cli-config.yaml.example"), os.path.join(home, "config.yaml"))
        if auth is not None:
            with open(os.path.join(home, "auth.json"), "w") as fh:
                json.dump(auth, fh)
        if managed:
            with open(MANAGED) as source, open(os.path.join(managed_dir, "config.yaml"), "w") as target:
                target.write(source.read())
        env = {
            "PATH": os.environ.get("PATH", ""), "HOME": home, "HERMES_HOME": home, "H_SRC": src,
            "HERMES_MANAGED_DIR": managed_dir,
            "FORKLINE_TOKEN": "t", "HERMES_FORKLINE_ROUTE_SECRET": "r",
        }
        done = subprocess.run([python, "-I", "-c", PROBE], env=env, cwd=home, capture_output=True,
                              text=True, timeout=300)
    # importing tui_gateway moves stdout to stderr, so look in both
    output = done.stdout + "\n" + done.stderr
    marker = output.rfind("RESULT ")
    if marker < 0:
        raise AssertionError("probe failed:\n" + done.stderr[-2000:])
    return json.loads(output[marker + len("RESULT "):].splitlines()[0])


class ToolsetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        hermes_source.locate()  # skips the class when the pinned source is unavailable
        cls.managed = probe(managed=True)
        cls.control = probe(managed=False)

    def test_control_shows_what_the_defaults_would_give(self):
        self.assertGreater(self.control["registered_tools"], 40)
        for platform in ("cli", "telegram", "cron"):
            names = set(self.control[platform]["tools"])
            self.assertTrue({"terminal", "read_file", "web_search"} <= names, (platform, sorted(names)))
        self.assertIn("memory", self.control["cli"]["tools"])

    def test_pinned_entry_points_get_only_the_mcp_servers(self):
        expected = {"cli": MCP, "telegram": MCP, "webhook": {"forkline"}, "cron": {"forkline"},
                    "route": {"forkline"}}
        for entry, servers in expected.items():
            self.assertEqual(set(self.managed[entry]["toolsets"]), servers, entry)

    def test_dashboard_chat_built_by_tui_gateway_gets_the_pin_plus_project_tools_only(self):
        """The TUI gateway ignores agent.disabled_toolsets: the `cli` pin is the only control there."""
        tui = self.managed["tui"]
        self.assertIsNotNone(tui["toolsets"], "tui_gateway fell back to every toolset")
        self.assertEqual(set(tui["toolsets"]), MCP | {"project"})
        # the project tools (project_create/list/switch: a registry of workspaces, no shell or files)
        # sit behind the tool_search bridge, which can reach nothing else
        self.assertEqual(tui["catalog"], ["project_create", "project_list", "project_switch"])
        self.assertLessEqual(set(tui["tools"]), {"tool_search", "tool_describe", "tool_call"})

    def test_output_preferences_are_the_owners_not_the_defaults(self):
        prefs, control = self.managed["prefs"], self.control["prefs"]
        self.assertEqual(prefs["tool_progress"], {"telegram": "off", "webhook": "off", "cli": "off"})
        self.assertFalse(prefs["show_reasoning"])
        self.assertTrue(prefs["streaming"])
        self.assertEqual((prefs["max_turns"], prefs["session_reset"]), (200, "idle"))
        # the control (seeded defaults) is what made hermes-5 verbose
        self.assertNotEqual(control["tool_progress"]["telegram"], "off")

    def test_nothing_persists_what_workers_say(self):
        prefs = self.managed["prefs"]
        self.assertFalse(prefs["background_review"], "automatic background review must be off")
        self.assertFalse(prefs["curator"])
        self.assertEqual(prefs["memory"], {"memory_enabled": False, "user_profile_enabled": False, "nudge_interval": 0})
        self.assertEqual(prefs["skill_nudge"], 0)
        control = self.control["prefs"]
        self.assertTrue(control["background_review"])  # the default the pins replace

    def test_the_route_override_is_what_the_adapter_returns(self):
        self.assertEqual(self.managed["route"]["override"], ["forkline"])

    def test_no_entry_point_has_a_native_tool_beyond_the_harmless_ones(self):
        for entry in ("cli", "telegram", "webhook", "cron", "route"):
            self.assertEqual(self.managed[entry]["tools"], [], entry)
        # platforms that are not enabled or not pinned still fall under agent.disabled_toolsets
        for entry in ("api_server", "discord"):
            self.assertLessEqual(set(self.managed[entry]["tools"]), HARMLESS_NATIVE_TOOLS, entry)

    def test_memory_and_skill_management_are_off_everywhere(self):
        for entry in ("cli", "telegram", "webhook", "cron", "route", "api_server", "discord"):
            tools = set(self.managed[entry]["tools"])
            self.assertFalse(tools & {"memory", "skill_manage", "cronjob", "delegate_task", "send_message"},
                             entry)

    def test_a_missing_auth_json_does_not_stop_the_agent(self):
        """Fresh instance: the provider resolves (model advanced on Isidoro) with no key."""
        runtime = self.managed["runtime"]
        self.assertNotIn("error", runtime)
        self.assertEqual((runtime["model"], runtime["base_url"]),
                         ("advanced", "https://isidoro.grigri.cloud/v1"))
        self.assertEqual(runtime["api_key"], "no-key-required")  # inference then fails with 401

    def test_the_key_comes_from_auth_json_like_on_the_other_instances(self):
        auth = {"version": 1, "credential_pool": {"custom:isidoro": [{
            "id": "abc123", "label": "isidoro", "auth_type": "api_key", "priority": 0,
            "source": "manual", "access_token": "test-isidoro-key",
            "base_url": "https://isidoro.grigri.cloud/v1"}]}}
        runtime = probe(managed=True, auth=auth)["runtime"]
        self.assertEqual(runtime["api_key"], "test-isidoro-key", runtime)
        self.assertEqual(runtime["model"], "advanced")
        self.assertTrue(runtime["source"].startswith("pool:"), runtime)


if __name__ == "__main__":
    unittest.main(verbosity=2)
