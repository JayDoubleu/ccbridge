"""A minimal stdio MCP server that gives a harness the cross-session tools.

Tools: whoami, list_agents, send_message.
The server sends as its bridge (same name and socket), so a reply comes back to the bridge.
It finds its bridge like this, the most exact match first:
1. A session ID in the environment (GROK_SESSION_ID and others) that matches a bridge.
2. A bridge whose owner process (the TUI) is an ancestor of this process.
3. CCBRIDGE_NAME in the environment: the bridge that was started with that name, also if
   it got a -2 suffix or a new name later.
4. The most recent bridge of the same harness with the same cwd.
"""

from __future__ import annotations

import json
import logging
import os
import sys

from . import registry, wire
from .bridge import STATE_DIR, list_bridges

log = logging.getLogger("ccbridge.mcp")
PROTOCOL_VERSION = "2025-06-18"
# Codex and agy get the message as a command-line argument, which has a size limit.
MAX_MESSAGE = 64 * 1024

TOOLS = [
    {
        "name": "whoami",
        "description": "Show the Claude Code peer name that this session uses for cross-session messages.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "list_agents",
        "description": (
            "List the Claude Code sessions (and bridged sessions) on this machine "
            "that can receive a message. The name is the address for send_message."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "send_message",
        "description": (
            "Send a message to a local Claude Code session. Use the name from list_agents, "
            "or the from address of a message that you received. The reply arrives later "
            "as a new user message in this session."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "to": {"type": "string", "description": "Peer name, or a 'uds:/...sock' address."},
                "message": {"type": "string", "description": "Plain text. Make the first line a clear summary."},
            },
            "required": ["to", "message"],
        },
    },
]


def _log_startup(harness: str) -> None:
    # Log process names only. A full command line can hold prompt text.
    chain = []
    pid = os.getpid()
    while pid > 1 and len(chain) < 8:
        try:
            with open(f"/proc/{pid}/stat") as f:
                stat = f.read()
        except OSError:
            break
        comm = stat[stat.index("(") + 1 : stat.rindex(")")]
        chain.append(f"{pid}:{comm}")
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    env = sorted(k for k in os.environ if k.startswith(("CODEX", "CCBRIDGE", "GROK", "ANTIGRAVITY", "COPILOT", "TMUX")))
    log.info("mcp start harness=%s env=%s chain=%s", harness, env, " < ".join(chain))


SESSION_ENV = ("GROK_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "COPILOT_AGENT_SESSION_ID")


def _ancestors() -> set[int]:
    out, pid = set(), os.getpid()
    while pid > 1 and len(out) < 32:
        try:
            with open(f"/proc/{pid}/stat") as f:
                pid = int(f.read().rsplit(")", 1)[1].split()[1])
        except OSError:
            break
        out.add(pid)
    return out


def _my_bridge(harness: str) -> dict | None:
    """Find the bridge of this session. Try the most exact match first."""
    bridges = list_bridges()
    mine = [b for b in bridges if b["harness"] == harness]
    for key in SESSION_ENV:
        sid = os.environ.get(key)
        if sid:
            hit = next((b for b in mine if b.get("thread") == sid), None)
            if hit:
                return hit
    anc = _ancestors()
    same_owner = [b for b in mine if b.get("watchPid") in anc]
    if same_owner:
        return same_owner[0]  # The most recent session of this TUI process.
    name = os.environ.get("CCBRIDGE_NAME")
    if name:
        # requestedName stays the same after a -2 suffix or a rename.
        hit = [b for b in mine if b.get("requestedName", b["name"]) == name]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            return None  # Two sessions use this name; do not guess.
    cwd = os.getcwd()
    same_cwd = [b for b in mine if b["cwd"] == cwd]
    return same_cwd[0] if same_cwd else None


def _call(tool: str, args: dict, harness: str, me: dict | None = None) -> str:
    me = me or _my_bridge(harness)
    if tool == "whoami":
        if me is None:
            return f"No ccbridge bridge for this session (harness={harness}, cwd={os.getcwd()})."
        return json.dumps({k: me[k] for k in ("name", "harness", "cwd", "pid")})
    if tool == "list_agents":
        rows = []
        for p in registry.list_peers():
            if me and p.pid == me["pid"]:
                continue
            kind = "bridge" if p.is_bridge else "claude"
            rows.append(f"{p.name}  ·  {kind}  ·  {p.status}  ·  {p.cwd}")
        return "\n".join(rows) or "No local peers."
    if tool == "send_message":
        if me is None:
            raise RuntimeError(
                "This session has no bridge, so a reply could not come back. "
                "Start one with `ccbridge serve` or the SessionStart hook."
            )
        if len(args["message"].encode()) > MAX_MESSAGE:
            raise RuntimeError(f"the message is too long (more than {MAX_MESSAGE // 1024} KiB)")
        peer = registry.find_peer(args["to"])
        msg_id = wire.send(peer, f"uds:{me['socket']}", me["name"], args["message"])
        return f"Sent to {peer.name} (msg_id {msg_id}). A reply arrives as a new message."
    raise RuntimeError(f"unknown tool {tool}")


def serve(harness: str) -> None:
    _log_startup(harness)
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except ValueError:
            continue
        method, rid = req.get("method"), req.get("id")
        if rid is None:
            continue  # A notification needs no answer.
        if method == "initialize":
            result = {
                "protocolVersion": req.get("params", {}).get("protocolVersion", PROTOCOL_VERSION),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "claude_bridge", "version": registry.BRIDGE_VERSION},
            }
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            params = req.get("params", {})
            try:
                text = _call(params.get("name"), params.get("arguments") or {}, harness)
                result = {"content": [{"type": "text", "text": text}]}
            except Exception as e:  # The tool error goes back to the model.
                log.exception("tool error")
                result = {"content": [{"type": "text", "text": f"Error: {e}"}], "isError": True}
        elif method == "ping":
            result = {}
        else:
            resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}
            print(json.dumps(resp), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)


__all__ = ["serve", "STATE_DIR"]
