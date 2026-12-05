"""Grok Build adapter for the 2.x agent-host daemon. It needs no tmux.

Each Grok TUI window (pid P) runs its own agent-host daemon on
    ~/.grok/agent-host/daemon-<P>.sock
The daemon speaks Connect RPC over cleartext HTTP/2 (prior knowledge) and accepts JSON:
    POST /agent.v1.AgentHostService/SendMessage
    {"sessionId": "<uuid>", "text": "..."}
    -> {"turnId": "...", "deliveredAs": "AGENT_HOST_SEND_DELIVERY_QUEUE"}
It returns at once. If Grok is idle, a turn starts. If Grok is busy, the message waits in the
queue of the TUI. Only the daemon of the window that holds the session accepts the message.

LIMIT (Grok 2.0.9, tested 2026-12-05): the message arrives and a turn starts, but that turn
cannot run tools. Each MCP or shell tool call hangs, because Grok 2.0.9 runs tools through
the "surface" of the TUI client (OpenAgentHostSurfaceChannel), and a turn that SendMessage
starts has no route to that surface. A clientInstanceId from the daemon file names did not
help. So the model cannot reply with send_message. This adapter is not the default; choose
it with `ccbridge serve --adapter grok`.

The daemon needs no token; the socket has mode 0600. This API is internal to Grok.
ccbridge sends with curl, so that it needs no HTTP/2 package. It never retries a send,
because the daemon does not remove duplicates.
"""

from __future__ import annotations

import json
import os
import subprocess

from ..wire import Inbound
from .base import Adapter, format_inbound

URL = "http://localhost/agent.v1.AgentHostService/SendMessage"


def daemon_socket(grok_pid: int) -> str:
    return os.path.expanduser(f"~/.grok/agent-host/daemon-{grok_pid}.sock")


class GrokAdapter(Adapter):
    harness = "grok"

    def __init__(self, thread: str, watch_pid: int | None = None, **_):
        if watch_pid is None:
            raise SystemExit("grok adapter needs the pid of the grok TUI (--watch-pid)")
        self.thread = thread
        self.watch_pid = watch_pid
        self.sock = daemon_socket(watch_pid)

    def deliver(self, msg: Inbound) -> None:
        body = json.dumps({"sessionId": self.thread, "text": format_inbound(msg)})
        cmd = [
            "curl", "-sS", "--max-time", "30", "--unix-socket", self.sock,
            "--http2-prior-knowledge", "-H", "content-type: application/json",
            "--data-binary", "@-", "-w", "\n%{http_code}", URL,
        ]
        res = subprocess.run(cmd, input=body, capture_output=True, text=True, timeout=40)
        out, _, code = res.stdout.rpartition("\n")
        if res.returncode != 0 or code != "200":
            raise RuntimeError(
                f"grok SendMessage failed (curl {res.returncode}, http {code}): "
                f"{out.strip()[:300]} {res.stderr.strip()[:200]}"
            )

    def is_alive(self) -> bool:
        try:
            os.kill(self.watch_pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return os.path.exists(self.sock)
