#!/usr/bin/env python3
"""Webhook route preprocessor: attach the saved reply destination to the event.

Runs under HERMES_HOME/scripts (Hermes route-script sandbox). Reads the event
JSON on stdin, prints the enriched JSON. Routing data comes only from the local
database written by the foreman-routing plugin on human turns — never from the
payload itself.
"""
import json
import sys
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parent.parent / "plugins" / "foreman-routing"
sys.path.insert(0, str(_PLUGIN_DIR))
try:
    import foreman_routing  # noqa: E402  (deployed layout: module file)
except ImportError:
    import importlib.util
    _spec = importlib.util.spec_from_file_location(
        "foreman_routing", _PLUGIN_DIR / "__init__.py")
    foreman_routing = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(foreman_routing)


def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError:
        print("[SILENT]")
        return
    if not isinstance(payload, dict):
        print("[SILENT]")
        return
    try:
        keep, transformed = foreman_routing.resolve_event(payload)
    except Exception:
        # Never drop an event because routing lookup failed: fall back to the
        # configured home channel (empty delivery ids), never a guessed topic.
        keep, transformed = True, {**payload, "delivery_chat_id": "", "delivery_thread_id": ""}
    print(json.dumps(transformed) if keep else "[SILENT]")


if __name__ == "__main__":
    main()