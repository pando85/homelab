"""Durable reply destinations for Foreman workflows, without worker-controlled routing.

Only a human Telegram turn may save a destination. Background runs look up an
existing destination but cannot change it. No messaging tool is exposed to
workers; Hermes' existing webhook delivery remains the only sender.

Storage: $HERMES_HOME/foreman-routing.db (PVC only; never committed).
"""
from __future__ import annotations
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

PREFIX = "mcp__forkline__"
CORRELATION = re.compile(r"h5-[A-Za-z0-9._:-]{1,121}\Z")
IDENTIFIER = re.compile(r"-?[0-9]{1,20}\Z")
TASK_ID = re.compile(r"[0-9a-f-]{36}\Z")


def _database() -> Path:
    return Path(os.environ.get("HERMES_HOME", "/opt/data")) / "foreman-routing.db"


def _connection():
    path = _database()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS origins (correlation_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, thread_id TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, correlation_id TEXT NOT NULL)")
    return db


def _session(name):
    try:
        from gateway.session_context import get_session_env
        return get_session_env(name)
    except ImportError:
        return os.environ.get(name, "")


def _effective(tool_name, args):
    """Unwrap the tool_search bridge so it cannot bypass routing capture."""
    args = args if isinstance(args, dict) else {}
    if tool_name == "tool_call":
        inner = args.get("name")
        inner_args = args.get("arguments")
        if isinstance(inner, str) and inner.startswith(PREFIX):
            return inner, inner_args if isinstance(inner_args, dict) else {}
        return tool_name, args
    return tool_name, args


def _correlation(args):
    value = args.get("correlation_id")
    if isinstance(value, str) and CORRELATION.fullmatch(value):
        return value
    task = args.get("task_id")
    if isinstance(task, str) and TASK_ID.fullmatch(task):
        with closing(_connection()) as db:
            row = db.execute("SELECT correlation_id FROM tasks WHERE task_id=?", (task,)).fetchone()
        return row[0] if row else None
    return None


def _human_destination():
    if _session("HERMES_SESSION_PLATFORM") != "telegram":
        return None
    chat = _session("HERMES_SESSION_CHAT_ID")
    thread = _session("HERMES_SESSION_THREAD_ID") or ""
    if not IDENTIFIER.fullmatch(chat):
        return None
    # No thread id = the root DM: bind the DM itself so scheduled/root-DM work
    # reports home, never a guessed topic. A malformed thread id is rejected.
    if thread and not re.fullmatch(r"[0-9]{1,20}", thread):
        return None
    return chat, thread


def _lookup(cid):
    with closing(_connection()) as db:
        return db.execute("SELECT chat_id,thread_id FROM origins WHERE correlation_id=?", (cid,)).fetchone()


def _record(cid, destination):
    if not destination or not destination[0]:
        return
    with closing(_connection()) as db, db:
        db.execute("INSERT INTO origins VALUES(?,?,?) ON CONFLICT(correlation_id) DO NOTHING", (cid, *destination))


def before_tool(tool_name="", args=None, **kwargs):
    tool_name, args = _effective(tool_name, args)
    if not tool_name.startswith(PREFIX):
        return None
    cid = _correlation(args)
    human = _human_destination()
    if tool_name.endswith("__start_task"):
        if not cid:
            return {"action": "block", "message": "Use a unique correlation_id beginning h5- for this workflow."}
        if human:
            _record(cid, human)
        elif not _lookup(cid):
            return {"action": "block", "message": "No saved reply destination for this workflow. Start it from its Telegram topic; do not guess a topic."}
        return None
    if tool_name.endswith("__continue_task"):
        if not cid or not _lookup(cid):
            return {"action": "block", "message": "The parent workflow has no saved reply destination. Bind it in the originating Telegram topic first."}
        return None
    return None


def after_tool(tool_name="", args=None, result=None, **kwargs):
    tool_name, args = _effective(tool_name, args)
    if not tool_name.startswith(PREFIX) or not tool_name.endswith(("__start_task", "__continue_task")):
        return
    cid = _correlation(args)
    if not cid:
        return
    try:
        payload = json.loads(result) if isinstance(result, str) else result
        if isinstance(payload, dict) and isinstance(payload.get("result"), str):
            payload = json.loads(payload["result"])
        task_id = payload.get("task_id") if isinstance(payload, dict) else None
        if isinstance(task_id, str) and TASK_ID.fullmatch(task_id):
            destination = _lookup(cid) or _human_destination()
            if destination:
                _record(cid, destination)
                with closing(_connection()) as db, db:
                    db.execute("INSERT OR IGNORE INTO tasks VALUES(?,?)", (task_id, cid))
    except (ValueError, TypeError, AttributeError, sqlite3.Error):
        return


def resolve_event(payload):
    """Webhook preprocessor: trusted local lookup, never payload-supplied IDs.

    Unknown origins fall back to the configured home channel (empty chat_id),
    never to a guessed topic.
    """
    data = payload.get("data")
    cid = data.get("correlation_id", "") if isinstance(data, dict) else ""
    origin = _lookup(cid) if isinstance(cid, str) and CORRELATION.fullmatch(cid) else None
    chat, thread = origin if origin else ("", "")
    return True, {**payload, "delivery_chat_id": chat, "delivery_thread_id": thread}


def register(ctx):
    ctx.register_hook("pre_tool_call", before_tool)
    ctx.register_hook("post_tool_call", after_tool)