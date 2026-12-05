"""Read and write the Claude Code peer registry (~/.claude/sessions).

Facts from Claude Code 2.1.337 (see docs/PROTOCOL.md):
- <pid>.json is the public record of a session.
- <pid>.<sha256(socket path)>.key holds the peerToken (mode 0600).
- procStart is field 22 of /proc/<pid>/stat.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import secrets
import time
import uuid
from dataclasses import dataclass

SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")
SOCK_DIR = f"/run/user/{os.getuid()}/cc-socks"
BRIDGE_VERSION = "ccbridge-0.1"


def proc_start(pid: int) -> str | None:
    try:
        with open(f"/proc/{pid}/stat") as f:
            data = f.read()
    except OSError:
        return None
    # Field 2 (comm) can contain spaces. Split after the last ")".
    return data.rsplit(")", 1)[1].split()[19]


def key_path(pid: int, socket_path: str) -> str:
    digest = hashlib.sha256(socket_path.encode()).hexdigest()
    return os.path.join(SESSIONS_DIR, f"{pid}.{digest}.key")


def _write_private(path: str, text: str, mode: int) -> None:
    tmp = f"{path}.tmp.{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


@dataclass
class Peer:
    pid: int
    name: str
    socket_path: str
    status: str
    cwd: str
    version: str
    record: dict

    @property
    def is_bridge(self) -> bool:
        return self.version.startswith("ccbridge")

    def token(self) -> str:
        with open(key_path(self.pid, self.socket_path)) as f:
            return json.load(f)["peerToken"]


def list_peers() -> list[Peer]:
    """Return the live local peers. Skip a record if its process is gone."""
    peers = []
    for path in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(path) as f:
                rec = json.load(f)
            pid = int(rec["pid"])
            sock = rec["messagingSocketPath"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if rec.get("procStart") and proc_start(pid) != rec["procStart"]:
            continue
        if not os.path.exists(sock):
            continue
        peers.append(
            Peer(
                pid=pid,
                name=rec.get("name") or str(pid),
                socket_path=sock,
                status=rec.get("status", "unknown"),
                cwd=rec.get("cwd", ""),
                version=rec.get("version", ""),
                record=rec,
            )
        )
    peers.sort(key=lambda p: p.name)
    return peers


def find_peer(target: str) -> Peer:
    """Find a peer by name, by "uds:<socket path>", or by PID."""
    peers = list_peers()
    if target.startswith("uds:"):
        sock = target[4:]
        for p in peers:
            if p.socket_path == sock:
                return p
        raise LookupError(f"no live peer listens on {sock}")
    matches = [p for p in peers if p.name == target or str(p.pid) == target]
    if not matches:
        raise LookupError(f"no live local peer named {target!r}")
    if len(matches) > 1:
        raise LookupError(f"more than one peer named {target!r}")
    return matches[0]


def _pid_domain() -> str | None:
    for path in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(path) as f:
                d = json.load(f).get("pidDomain")
        except (OSError, ValueError):
            continue
        if d:
            return d
    return None


class Registration:
    """The registry entry of this process. Call remove() on exit."""

    def __init__(self, name: str, cwd: str, harness: str):
        self.pid = os.getpid()
        self.name = name
        self.socket_path = os.path.join(SOCK_DIR, f"{self.pid}.sock")
        self.token = secrets.token_hex(16)
        self.json_path = os.path.join(SESSIONS_DIR, f"{self.pid}.json")
        self.key_path = key_path(self.pid, self.socket_path)
        now = int(time.time() * 1000)
        pstart = proc_start(self.pid)
        domain = _pid_domain()
        self.record = {
            "pid": self.pid,
            "sessionId": str(uuid.uuid4()),
            "cwd": cwd,
            "startedAt": now,
            "procStart": pstart,
            "version": f"{BRIDGE_VERSION}/{harness}",
            "peerProtocol": 1,
            "peerFeatures": [],
            "kind": "interactive",
            "entrypoint": "cli",
            "pidDomain": domain,
            "messagingSocketPath": self.socket_path,
            "name": name,
            "nameSource": "user",
            "nameSince": now,
            "status": "idle",
            "updatedAt": now,
            "statusUpdatedAt": now,
        }
        self._key = {"peerToken": self.token, "procStart": pstart, "pidDomain": domain}

    def publish(self) -> None:
        os.makedirs(SESSIONS_DIR, mode=0o700, exist_ok=True)
        _write_private(self.key_path, json.dumps(self._key), 0o600)
        _write_private(self.json_path, json.dumps(self.record), 0o644)

    def set_status(self, status: str) -> None:
        now = int(time.time() * 1000)
        self.record.update(status=status, updatedAt=now, statusUpdatedAt=now)
        _write_private(self.json_path, json.dumps(self.record), 0o644)

    def rename(self, name: str) -> None:
        now = int(time.time() * 1000)
        self.name = name
        self.record.update(name=name, nameSource="user", nameSince=now, updatedAt=now)
        _write_private(self.json_path, json.dumps(self.record), 0o644)

    def remove(self) -> None:
        for path in (self.json_path, self.key_path, self.socket_path):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
