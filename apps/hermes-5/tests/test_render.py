#!/usr/bin/env python3
"""Render-level guards for the hermes-5 chart (Forkline external Foreman).

Run: ``python3 apps/hermes-5/tests/test_render.py`` (needs helm, PyYAML; ``helm dependency build``
done once).
"""

from __future__ import annotations

import filecmp
import os
import subprocess
import unittest

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.normpath(os.path.join(HERE, ".."))
REPO = os.path.normpath(os.path.join(CHART, "..", ".."))


def render(*extra: str) -> dict:
    out = subprocess.run(
        ["helm", "template", "--include-crds", "--api-versions", "gateway.networking.k8s.io/v1/HTTPRoute",
         "--namespace", "hermes-5", "hermes-5", CHART, *extra],
        capture_output=True, text=True, check=True).stdout
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(out) if d}


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()
        cls.pod = cls.docs[("StatefulSet", "hermes-5")]["spec"]["template"]["spec"]
        cls.containers = {c["name"]: c for c in cls.pod["containers"]}

    def test_the_dashboard_login_is_the_only_one_and_owner_only(self):
        # an Envoy OIDC policy rewrites the Cookie header and breaks the dashboard's own login
        # (docs/troubleshooting/envoy-oidc-breaks-quoted-app-cookies.md)
        self.assertEqual([k for k in self.docs if k[0] == "SecurityPolicy"], [])
        clients = {k[1]: d for k, d in self.docs.items() if k[0] == "KanidmOAuth2Client"}
        self.assertEqual(set(clients), {"hermes-5"})
        self.assertEqual([m["group"] for m in clients["hermes-5"]["spec"]["scopeMap"]], ["hermes-5-users"])
        env = {e["name"]: e.get("value") for e in self.containers["hermes-5"]["env"]}
        # without a provider the dashboard would have no login
        self.assertEqual(env["HERMES_DASHBOARD_OIDC_ISSUER"],
                         "https://idm.grigri.cloud/oauth2/openid/hermes-5")
        self.assertNotIn("HERMES_DASHBOARD_INSECURE", env)

    def test_webhook_route_is_one_exact_post_path(self):
        hook = self.docs[("HTTPRoute", "hermes-5-forkline-hook")]
        self.assertEqual(len(hook["spec"]["rules"]), 1)
        match, = hook["spec"]["rules"][0]["matches"]
        self.assertEqual(match["path"], {"type": "Exact", "value": "/hooks/forkline"})
        self.assertEqual(match["method"], "POST")
        self.assertEqual(hook["spec"]["hostnames"], ["hermes-5.internal.grigri.cloud"])
        for name in ("hermes-5-internal", "hermes-5-forkline-hook"):  # no wildcard DNS: external-dns
            self.assertEqual(self.docs[("HTTPRoute", name)]["metadata"]["annotations"]
                             ["external-dns.kubernetes.io/enabled"], "true")

    def test_receiver_holds_no_forkline_token_and_no_pvc(self):
        receiver = self.containers["receiver"]
        names = {e["name"] for e in receiver["env"]}
        self.assertEqual(names & {"FORKLINE_TOKEN", "TELEGRAM_BOT_TOKEN"}, set())
        self.assertNotIn("envFrom", receiver)
        mounts = {m["mountPath"] for m in receiver["volumeMounts"]}
        self.assertEqual(mounts, {"/app"})
        sc = receiver["securityContext"]
        self.assertTrue(sc["runAsNonRoot"] and sc["readOnlyRootFilesystem"])

    def test_model_provider_is_isidoro_advanced_and_carries_no_credential(self):
        cfg = yaml.safe_load(self.docs[("ConfigMap", "hermes-5-managed")]["data"]["config.yaml"])
        self.assertEqual((cfg["model"]["default"], cfg["model"]["provider"]), ("advanced", "custom:isidoro"))
        self.assertEqual(cfg["custom_providers"], [{"name": "isidoro", "base_url": "https://isidoro.grigri.cloud/v1"}])
        # the key comes from auth.json on the volume, like on hermes-2/3/4: no Vault entry, no env
        for secret in (d for k, d in self.docs.items() if k[0] == "ExternalSecret"):
            for item in secret["spec"]["data"]:
                self.assertNotIn("isidoro", item["remoteRef"]["key"])

    def test_telegram_settings_come_from_the_new_bot_token_and_the_shared_user_id(self):
        secrets = {k[1]: d for k, d in self.docs.items() if k[0] == "ExternalSecret"}
        agent = {d["secretKey"]: (d["remoteRef"]["key"], d["remoteRef"]["property"])
                 for d in secrets["hermes-5-hermes-env"]["spec"]["data"]}
        self.assertEqual(agent["TELEGRAM_BOT_TOKEN"], ("/hermes-5/telegram", "bot-token"))
        # the owner's user id is one entry shared with the original instance
        self.assertEqual(agent["TELEGRAM_ALLOWED_USERS"], ("/hermes/telegram", "user_id"))
        self.assertEqual(agent["TELEGRAM_HOME_CHANNEL"], ("/hermes/telegram", "user_id"))

    def test_agent_never_sees_the_forkline_signing_secret(self):
        secrets = {k[1]: d for k, d in self.docs.items() if k[0] == "ExternalSecret"}
        agent = {d["secretKey"]: d["remoteRef"]["key"] for d in secrets["hermes-5-hermes-env"]["spec"]["data"]}
        self.assertNotIn("/hermes-5/forkline-webhook", agent.values())
        receiver = {d["secretKey"]: d["remoteRef"]["key"] for d in secrets["hermes-5-forkline-receiver"]["spec"]["data"]}
        self.assertNotIn("/hermes-5/forkline-token", receiver.values())
        # the Hermes-side route secret is the same Vault entry for the receiver and the agent
        self.assertEqual(agent["HERMES_FORKLINE_ROUTE_SECRET"], receiver["HERMES_FORWARD_SECRET"])

    def test_keeper_renders_only_when_enabled(self):
        containers = {c["name"]: c for c in self.pod["containers"]}
        self.assertIn("forkline-keeper", containers)  # enabled in values.yaml
        self.assertIn(("ExternalSecret", "hermes-5-forkline-keeper"), self.docs)
        docs = render("--set", "app-template.controllers.hermes-5.containers.forkline-keeper.enabled=false")
        off = {c["name"] for c in docs[("StatefulSet", "hermes-5")]["spec"]["template"]["spec"]["containers"]}
        self.assertNotIn("forkline-keeper", off)
        self.assertNotIn(("ExternalSecret", "hermes-5-forkline-keeper"), docs)

    def test_keeper_has_the_forkline_token_and_the_signing_secret_but_not_the_telegram_bot(self):
        secrets = {k[1]: d for k, d in self.docs.items() if k[0] == "ExternalSecret"}
        keys = {d["secretKey"]: d["remoteRef"]["key"] for d in secrets["hermes-5-forkline-keeper"]["spec"]["data"]}
        self.assertEqual(keys, {"FORKLINE_TOKEN": "/hermes-5/forkline-token",
                                "FORKLINE_WEBHOOK_SECRET": "/hermes-5/forkline-webhook"})

    def test_agent_container_matches_the_other_instances(self):
        agent = self.containers["hermes-5"]
        self.assertEqual(agent["args"], ["gateway", "run"])
        self.assertEqual(self.pod["runtimeClassName"], "kata")
        self.assertEqual(self.pod["nodeSelector"], {"kubernetes.io/hostname": "prusik"})
        self.assertEqual(agent["image"], self.containers["mcp-gateway-token-refresher"]["image"])

    def test_token_script_is_the_one_of_apps_hermes(self):
        self.assertTrue(filecmp.cmp(os.path.join(CHART, "files", "mcp_gateway_token.py"),
                                    os.path.join(REPO, "apps", "hermes", "files", "mcp_gateway_token.py"),
                                    shallow=False))

    def test_grafana_service_account_is_a_gateway_agent(self):
        self.assertIn(("KanidmServiceAccount", "hermes-5-mcp"), self.docs)
        with open(os.path.join(REPO, "apps", "mcp-gateway", "values.yaml")) as fh:
            values = yaml.safe_load(fh)
        self.assertIn("hermes-5-mcp", values["kanidm"]["workloadGroup"]["serviceMembers"])

    def test_managed_config_has_exactly_two_mcp_servers(self):
        cfg = yaml.safe_load(self.docs[("ConfigMap", "hermes-5-managed")]["data"]["config.yaml"])
        self.assertEqual(sorted(cfg["mcp_servers"]), ["forkline", "homelab-grafana"])
        route = cfg["platforms"]["webhook"]["extra"]["routes"]["forkline"]
        # the route carries the Forkline server only: no terminal, files, web and no memory
        self.assertEqual(route["toolsets"], ["forkline"])
        self.assertEqual(cfg["platform_toolsets"]["cron"], ["forkline"])
        # output preferences are the owner's, and nothing persists worker text
        self.assertEqual(cfg["display"]["tool_progress"], "off")
        self.assertIs(cfg["streaming"]["enabled"], True)
        self.assertIs(cfg["auxiliary"]["background_review"]["enabled"], False)
        self.assertIs(cfg["curator"]["enabled"], False)
        self.assertEqual((cfg["memory"]["memory_enabled"], cfg["memory"]["nudge_interval"]), (False, 0))
        self.assertEqual(cfg["skills"]["creation_nudge_interval"], 0)
        self.assertEqual(cfg["agent"]["max_turns"], 200)
        self.assertEqual(cfg["platform_toolsets"]["telegram"], ["forkline", "homelab-grafana"])
        for dangerous in ("terminal", "file", "web", "browser", "code_execution", "memory", "skills"):
            self.assertIn(dangerous, cfg["agent"]["disabled_toolsets"])
        self.assertEqual(cfg["platforms"]["webhook"]["extra"]["host"], "127.0.0.1")
        self.assertNotIn("whsec_", self.docs[("ConfigMap", "hermes-5-managed")]["data"]["config.yaml"])

    def test_foreman_routing_is_wired_end_to_end(self):
        cfg = yaml.safe_load(self.docs[("ConfigMap", "hermes-5-managed")]["data"]["config.yaml"])
        # the plugin is enabled and the route resolves destinations through it
        self.assertEqual(cfg["plugins"]["enabled"], ["foreman-routing"])
        route = cfg["platforms"]["webhook"]["extra"]["routes"]["forkline"]
        self.assertEqual(route["script"], "forkline_route.py")
        self.assertEqual(route["deliver"], "telegram")
        self.assertEqual(route["deliver_extra"],
                         {"chat_id": "{delivery_chat_id}", "thread_id": "{delivery_thread_id}"})
        # the plugin and the route script ship in the forkline ConfigMap
        data = self.docs[("ConfigMap", "hermes-5-forkline")]["data"]
        for key in ("forkline_route.py", "foreman_routing.py", "foreman-routing-plugin.yaml"):
            self.assertIn(key, data)
        # installed onto the PVC before the agent starts; agent cannot rewrite its own plugin
        init = {c["name"]: c for c in self.pod["initContainers"]}
        installer = init["install-foreman-routing"]
        mounts = {m["mountPath"]: m for m in installer["volumeMounts"]}
        self.assertTrue(mounts["/forkline-routing"]["readOnly"])
        self.assertIn("/opt/data", mounts)
        self.assertEqual(installer["securityContext"]["runAsUser"], 0)
        # no messaging toolset anywhere: delivery stays with the webhook adapter
        for platform, toolsets in cfg["platform_toolsets"].items():
            self.assertNotIn("messaging", toolsets, platform)


if __name__ == "__main__":
    unittest.main(verbosity=2)
