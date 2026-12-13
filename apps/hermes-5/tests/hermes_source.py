"""Locate (or fetch once) the pinned Hermes release for tests that run its real code.

The tag is read from ``values.yaml`` so the tests follow the image. The source is shallow-cloned and
a small virtualenv (``aiohttp``, ``pyyaml``, ``requests``, ``httpx``, ``python-dotenv``: without the last two the web and
terminal tools do not even register, which would make a tool-surface test pass for the wrong reason) is built under ``$HERMES_CACHE_DIR`` (default
``~/.cache/homelab-hermes/<tag>``) the first time; later runs reuse it. ``HERMES_SRC`` (checkout) and
``HERMES_PYTHON`` (an interpreter with those packages) override it, e.g. offline. When the source
cannot be had, ``locate`` raises ``unittest.SkipTest`` with the reason, never a silent pass.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest

CHART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
REPO_URL = "https://github.com/NousResearch/hermes-agent.git"
DEPENDENCIES = ["aiohttp==3.14.5", "PyYAML==6.0.4", "requests==2.34.2", "httpx==0.29.0",
                "python-dotenv"]


def pinned_tag() -> str:
    with open(os.path.join(CHART, "values.yaml")) as fh:
        match = re.search(r"repository: nousresearch/hermes-agent\s+tag: (\S+)", fh.read())
    if not match:
        raise RuntimeError("hermes image tag not found in values.yaml")
    return match.group(1).strip("\"'")


def _run(cmd, **kw):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=600, **kw)


_cached = None


def locate() -> tuple[str, str]:
    """Return ``(source_dir, python)`` of the pinned Hermes release."""
    global _cached
    if _cached:
        return _cached
    src, python = os.environ.get("HERMES_SRC"), os.environ.get("HERMES_PYTHON")
    if src:
        _cached = (src, python or sys.executable)
        return _cached
    tag = pinned_tag()
    base = os.environ.get("HERMES_CACHE_DIR") or os.path.expanduser(f"~/.cache/homelab-hermes/{tag}")
    src, venv = os.path.join(base, "src"), os.path.join(base, "venv")
    python = os.path.join(venv, "bin", "python")
    try:
        if not os.path.isdir(os.path.join(src, "gateway")):
            os.makedirs(base, exist_ok=True)
            _run(["git", "clone", "--quiet", "--depth", "1", "--branch", tag, REPO_URL, src])
        if not os.path.exists(python):
            _run([sys.executable, "-m", "venv", venv])
            _run([python, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *DEPENDENCIES])
    except (OSError, subprocess.SubprocessError) as error:
        detail = getattr(error, "stderr", b"") or b""
        raise unittest.SkipTest(
            f"cannot fetch Hermes {tag} ({error.__class__.__name__}: {detail.decode()[-200:]}); "
            "set HERMES_SRC and HERMES_PYTHON for an offline checkout") from error
    _cached = (src, python)
    return _cached
