"""Google Antigravity CLI (agy) adapter. It needs no tmux.

agy has a hidden command that puts a user message into a conversation:
    agy agentapi send-message --as-user <conversation-id> <text>
It talks to the language server inside the running agy TUI, and it needs:
- ANTIGRAVITY_LS_ADDRESS: localhost:<HTTP port>. The TUI writes the port to its log:
  "Language server listening on random port at <N> for HTTP".
- ANTIGRAVITY_CSRF_TOKEN: agy gives a token only to the shell tools of its agent. But if agy
  starts with ANTIGRAVITY_SERVER_CSRF_TOKEN=<token>, the language server accepts that token.
  `ccbridge agy` starts agy like this (see launch.py).
- ANTIGRAVITY_SOURCE_METADATA={"sidecar":{"sidecarId":"ccbridge"}}: the client allows
  --as-user only for a sidecar.

With --as-user, the message shows as a normal user message and starts a turn. If agy is busy,
agy adds the message to the turn that runs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time

from ..wire import Inbound
from .base import Adapter, format_inbound

PORT_RE = re.compile(rb"Language server listening on random port at (\d+) for HTTP")
SIDECAR = json.dumps({"sidecar": {"sidecarId": "ccbridge"}})


def http_port(log_file: str, timeout: float = 0) -> int | None:
    """Return the language server HTTP port from the agy log file."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with open(log_file, "rb") as f:
                found = PORT_RE.findall(f.read())
            if found:
                return int(found[-1])
        except OSError:
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


class AgyAdapter(Adapter):
    harness = "agy"

    def __init__(
        self,
        thread: str,
        watch_pid: int | None = None,
        agy_token: str | None = None,
        agy_log: str | None = None,
        agy_bin: str = "agy",
        **_,
    ):
        if not agy_token or not agy_log:
            raise SystemExit("agy adapter needs the token and log file from `ccbridge agy`")
        self.thread = thread
        self.watch_pid = watch_pid
        self.token = agy_token
        self.log_file = agy_log
        self.agy_bin = agy_bin
        self._port: int | None = None

    def deliver(self, msg: Inbound) -> None:
        if self._port is None:
            self._port = http_port(self.log_file, timeout=10)
            if self._port is None:
                raise RuntimeError(f"no language server port in {self.log_file}")
        env = {
            **os.environ,
            "ANTIGRAVITY_LS_ADDRESS": f"localhost:{self._port}",
            "ANTIGRAVITY_CSRF_TOKEN": self.token,
            "ANTIGRAVITY_SOURCE_METADATA": SIDECAR,
        }
        cmd = [self.agy_bin, "agentapi", "send-message", "--as-user", self.thread, format_inbound(msg)]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
        # stderr has a harmless "failed to record sidecar event" warning. Check stdout only.
        out = res.stdout.strip()
        if res.returncode != 0 or '"error"' in out:
            raise RuntimeError(f"agy agentapi failed ({res.returncode}): {out[:300]} {res.stderr.strip()[:300]}")

    def is_alive(self) -> bool:
        if self.watch_pid is None:
            return True
        try:
            os.kill(self.watch_pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True
