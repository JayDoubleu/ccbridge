"""The bridge process: it registers as a Claude Code peer and hands inbound messages to an adapter."""

from __future__ import annotations

import glob
import json
import logging
import os
import secrets
import signal
import socket
import struct
import threading
import time

from .adapters.base import Adapter
from .registry import SOCK_DIR, Registration, proc_start
from .wire import parse_message

log = logging.getLogger("ccbridge")

STATE_DIR = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), "ccbridge")
MAX_LINE = 1024 * 1024


def list_bridges() -> list[dict]:
    """Return the state records of the live bridges on this machine."""
    out = []
    for path in glob.glob(os.path.join(STATE_DIR, "*.json")):
        try:
            with open(path) as f:
                st = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(st, dict) or "name" not in st or "socket" not in st:
            continue
        if proc_start(st.get("pid", -1)) != st.get("procStart"):
            continue
        out.append(st)
    out.sort(key=lambda s: s.get("startedAt", 0), reverse=True)
    return out


class Bridge:
    def __init__(self, name: str, cwd: str, harness: str, adapter: Adapter, extra: dict | None = None):
        self.adapter = adapter
        self.reg = Registration(name=name, cwd=cwd, harness=harness)
        self.state_path = os.path.join(STATE_DIR, f"{self.reg.pid}.json")
        self.state = {
            "pid": self.reg.pid,
            "procStart": self.reg.record["procStart"],
            "name": name,
            "harness": harness,
            "adapter": adapter.harness,
            "cwd": cwd,
            "socket": self.reg.socket_path,
            "startedAt": self.reg.record["startedAt"],
            **(extra or {}),
        }
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # Lifecycle

    def run(self) -> None:
        os.makedirs(SOCK_DIR, mode=0o700, exist_ok=True)
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.reg.socket_path)
        os.chmod(self.reg.socket_path, 0o600)
        srv.listen(16)
        srv.settimeout(1.0)
        self.reg.publish()
        with open(self.state_path, "w") as f:
            json.dump(self.state, f)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda *_: self._stop.set())
        log.info("registered %s pid=%s socket=%s", self.reg.name, self.reg.pid, self.reg.socket_path)
        try:
            last_check = 0.0
            while not self._stop.is_set():
                if time.monotonic() - last_check > 5:
                    last_check = time.monotonic()
                    if not self.adapter.is_alive():
                        log.info("harness session ended; stopping")
                        break
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                threading.Thread(target=self._handle, args=(conn,), daemon=True).start()
        finally:
            srv.close()
            self.reg.remove()
            try:
                os.unlink(self.state_path)
            except FileNotFoundError:
                pass
            log.info("unregistered %s", self.reg.name)

    # Connections

    def _handle(self, conn: socket.socket) -> None:
        try:
            creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            peer_pid, peer_uid, _ = struct.unpack("3i", creds)
            if peer_uid != os.getuid():
                log.warning("refused connection from uid %s", peer_uid)
                return
            conn.settimeout(30)
            authed = False
            buf = b""
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_LINE:
                    log.warning("line too long from pid %s; closing", peer_pid)
                    return
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        log.warning("bad JSON from pid %s", peer_pid)
                        return
                    if not authed:
                        if obj.get("type") == "auth" and secrets.compare_digest(
                            str(obj.get("token", "")), self.reg.token
                        ):
                            authed = True
                            continue
                        log.warning("unauthenticated frame from pid %s; closing", peer_pid)
                        return
                    self._dispatch(obj, peer_pid)
        except Exception:
            log.exception("connection error")
        finally:
            conn.close()

    def _dispatch(self, obj: dict, peer_pid: int) -> None:
        msg = parse_message(obj)
        if msg is None:
            log.info("ignored frame type=%s action=%s from pid %s",
                     obj.get("type"), obj.get("action"), peer_pid)
            return
        log.info("message %s from %s (%s)", msg.msg_id, msg.from_name, msg.from_addr)
        with self._lock:
            self.reg.set_status("busy")
            try:
                self.adapter.deliver(msg)
                log.info("delivered %s", msg.msg_id)
            except Exception:
                log.exception("delivery failed for %s", msg.msg_id)
            finally:
                self.reg.set_status("idle")
