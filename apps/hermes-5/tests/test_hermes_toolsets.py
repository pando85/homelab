#!/usr/bin/env python3
"""The managed config pins each Hermes entry point to exactly the tools that entry point may have.

The owner drives Telegram and the dashboard chat, so those two get the machine tools (files, shell,
memory) and cron scheduling. Untrusted worker text arrives through the webhook route and cron: the
route keeps the Forkline MCP server alone, and cron gets Forkline plus the cronjob tool (owner decision
2026-12-19), but neither gets shell, files or memory that could carry an injected instruction into a
later run. No entry point gets code execution, a browser or the web.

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
MCP = {"forkline", "homelab-grafana", "homelab-forgejo"}
# the machine tools: granted to the two entry points a human drives, never to the worker-carrying ones
MACHINE = {"file", "terminal", "memory"}
MACHINE_TOOLS = {"memory", "patch", "process", "read_file", "search_files", "terminal", "write_file"}
# the terminal toolset's full static list: process is registered with it (it replaces the older
# process_manage in this release), and the TUI gateway catalog (built without
# agent.disabled_toolsets) shows it even where the runtime gates it out. The pinned release's TUI
# gateway also adds the GUI `project` surface (project_list/create/switch: named-workspace
# management, no shell/file/web) unconditionally.
TUI_MACHINE_CATALOG = MACHINE_TOOLS | {"project_create", "project_list", "project_switch"}
HUMAN_ENTRY_POINTS = ("cli", "telegram")
WORKER_ENTRY_POINTS = ("webhook", "cron", "route")
# natives that may remain; the rest of the native tool surface is the thing under test
HARMLESS_NATIVE_TOOLS = {"todo", "clarify"}
# the tool_search bridge: how the TUI gateway reaches whatever its pin allows
BRIDGE_TOOLS = {"tool_search", "tool_describe", "tool_call"}
# cron scheduling: granted to the human entry points and to cron-spawned runs (owner decision
# 2026-12-19), never to the webhook route. Not a machine tool: it cannot read or write the pod.
SCHEDULING_TOOLS = {"cronjob"}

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
    class Source:
        # current Hermes keys the per-route toolsets override on user_id ("webhook:{route}", GHSA-2fmg-cjqm-hhrj);
        # older releases read chat_id. Both are set so the probe works against either.
        user_id = "webhook:forkline"
        chat_id = "webhook:forkline:delivery-1"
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
    "memory": {k: (cfg.get("memory") or {}).get(k) for k in
               ("memory_enabled", "user_profile_enabled", "nudge_interval", "memory_char_limit",
                "user_char_limit", "flush_min_turns")},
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

    def test_human_entry_points_get_the_mcp_servers_machine_tools_and_scheduling(self):
        for entry in HUMAN_ENTRY_POINTS:
            self.assertEqual(set(self.managed[entry]["toolsets"]), MCP | MACHINE | SCHEDULING_TOOLS, entry)

    def test_route_entry_points_get_the_forkline_server_only(self):
        """The webhook route carries untrusted worker text: Forkline alone, no machine tools, no scheduling."""
        for entry in ("webhook", "route"):
            self.assertEqual(set(self.managed[entry]["toolsets"]), {"forkline"}, entry)
            self.assertLessEqual(set(self.managed[entry]["tools"]), HARMLESS_NATIVE_TOOLS, entry)

    def test_cron_gets_forkline_and_scheduling_but_no_machine_tools(self):
        """Cron-spawned runs may manage the cron table (cron-librarian) but get no shell, files or memory."""
        cron = self.managed["cron"]
        self.assertEqual(set(cron["toolsets"]), {"forkline"} | SCHEDULING_TOOLS)
        self.assertIn("cronjob", cron["tools"])
        self.assertFalse(set(cron["tools"]) & MACHINE_TOOLS)
        self.assertLessEqual(set(cron["tools"]), HARMLESS_NATIVE_TOOLS | SCHEDULING_TOOLS)

    def test_dashboard_chat_built_by_tui_gateway_gets_the_cli_pin(self):
        """The TUI gateway ignores agent.disabled_toolsets: the `cli` pin is the only control there."""
        tui = self.managed["tui"]
        self.assertIsNotNone(tui["toolsets"], "tui_gateway fell back to every toolset")
        self.assertEqual(set(tui["toolsets"]), MCP | MACHINE | SCHEDULING_TOOLS | {"project"})
        # the tool_search bridge reaches exactly the machine tools, cron scheduling and nothing else
        # (no web, no code execution, no skills, no delegation: those stay individually disabled)
        self.assertEqual(set(tui["catalog"]), TUI_MACHINE_CATALOG | SCHEDULING_TOOLS)
        self.assertLessEqual(set(tui["tools"]), MACHINE_TOOLS | BRIDGE_TOOLS | SCHEDULING_TOOLS)

    def test_disabled_toolsets_keeps_the_composites_that_would_undore_the_pin(self):
        """coding/debugging contain every file, terminal and memory tool; the agent subtracts
        disabled_toolsets at TOOL granularity, so they must not be listed here or the pin is a no-op."""
        disabled = set(self.managed["agent_disabled"])
        self.assertFalse(disabled & (MACHINE | {"coding", "debugging"}), sorted(disabled))
        # everything else the Foreman must not reach stays off
        for still_off in ("web", "search", "browser", "code_execution", "skills", "delegation",
                          "session_search", "computer_use", "vision", "project"):
            self.assertIn(still_off, disabled, still_off)
        # cronjob left the denylist by owner decision 2026-12-19: the cron gate and the cli/telegram/cron
        # pins grant it instead. Keeping it here would override both and make them a no-op.
        self.assertNotIn("cronjob", disabled)

    def test_file_terminal_memory_tools_reach_the_human_entry_points(self):
        for entry in HUMAN_ENTRY_POINTS:
            self.assertTrue(MACHINE_TOOLS <= set(self.managed[entry]["tools"]),
                            (entry, sorted(set(self.managed[entry]["tools"]))))

    def test_nothing_the_owner_did_not_ask_for_is_enabled(self):
        """The machine tools and cron scheduling are the only addition over the previous surface."""
        for entry in HUMAN_ENTRY_POINTS:
            extra = set(self.managed[entry]["tools"]) - MACHINE_TOOLS - BRIDGE_TOOLS
            self.assertLessEqual(extra, HARMLESS_NATIVE_TOOLS | SCHEDULING_TOOLS, (entry, sorted(extra)))

    def test_memory_settings_mirror_hermes_0(self):
        prefs = self.managed["prefs"]
        self.assertEqual(prefs["memory"], {
            "memory_enabled": True, "user_profile_enabled": True, "nudge_interval": 10,
            "memory_char_limit": 2200, "user_char_limit": 1375, "flush_min_turns": 6})

    def test_output_preferences_are_the_owners_not_the_defaults(self):
        prefs = self.managed["prefs"]
        self.assertEqual(prefs["tool_progress"], {"telegram": "off", "webhook": "off", "cli": "off"})
        self.assertFalse(prefs["show_reasoning"])
        self.assertTrue(prefs["streaming"])
        self.assertEqual((prefs["max_turns"], prefs["session_reset"]), (200, "idle"))
        # (the older expectation here compared against the seeded defaults; the image's shipped default
        # for tool_progress has since become "off", so it no longer distinguishes the managed config)

    def test_auto_capture_stays_off_now_that_memory_is_on(self):
        """Memory persists, so the forks that write to it on their own must stay off: background review
        and the curator carry their own memory/skill whitelist and ignore both agent.disabled_toolsets
        and the per-route toolset pin, which would let worker text into memory regardless."""
        prefs = self.managed["prefs"]
        self.assertFalse(prefs["background_review"], "automatic background review must be off")
        self.assertFalse(prefs["curator"])
        self.assertEqual(prefs["skill_nudge"], 0)

    def test_the_route_override_is_what_the_adapter_returns(self):
        self.assertEqual(self.managed["route"]["override"], ["forkline"])

    def test_worker_entry_points_have_no_machine_tool(self):
        for entry in WORKER_ENTRY_POINTS:
            self.assertFalse(set(self.managed[entry]["tools"]) & MACHINE_TOOLS, entry)
        # the route stays Forkline-only with no native tool beyond the harmless ones; cron may schedule
        for entry in ("webhook", "route"):
            self.assertLessEqual(set(self.managed[entry]["tools"]), HARMLESS_NATIVE_TOOLS, entry)
        self.assertLessEqual(set(self.managed["cron"]["tools"]), HARMLESS_NATIVE_TOOLS | SCHEDULING_TOOLS)
        # platforms that are not pinned fall under agent.disabled_toolsets alone. Neither is enabled by
        # this chart; they are checked because removing file/terminal (and now cronjob) from that list
        # widens them.
        for entry in ("api_server", "discord"):
            tools = set(self.managed[entry]["tools"])
            self.assertFalse(tools & {"web_search", "web_extract", "execute_code", "skill_manage",
                                      "delegate_task", "browser_exec", "session_search"},
                             (entry, sorted(tools)))

    def test_memory_reaches_only_the_human_entry_points(self):
        for entry in WORKER_ENTRY_POINTS:
            self.assertNotIn("memory", self.managed[entry]["tools"], entry)
        for entry in HUMAN_ENTRY_POINTS:
            self.assertIn("memory", self.managed[entry]["tools"], entry)
        # skill management, delegation and messaging stay off everywhere, including the human entry points
        for entry in HUMAN_ENTRY_POINTS + WORKER_ENTRY_POINTS + ("api_server", "discord"):
            tools = set(self.managed[entry]["tools"])
            self.assertFalse(tools & {"skill_manage", "delegate_task", "send_message"},
                             (entry, sorted(tools)))
        # scheduling reaches the human entry points and cron-spawned runs, never the webhook route
        for entry in HUMAN_ENTRY_POINTS + ("cron",):
            self.assertIn("cronjob", self.managed[entry]["tools"], entry)
        for entry in ("webhook", "route"):
            self.assertNotIn("cronjob", self.managed[entry]["tools"], entry)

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
