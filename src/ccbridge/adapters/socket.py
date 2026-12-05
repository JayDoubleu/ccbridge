"""Generic adapter for an in-process plugin that listens on a Unix socket.

The plugin runs inside the harness session (for example the Copilot CLI extension in
integrations/copilot/). It accepts one JSON line for each message:
    {"prompt": "<text>", "mode": "enqueue"}
and answers with one line: "ok <id>" or "err <reason>".
"""

from __future__ import annotations

import json
import os
import socket

from ..wire import Inbound
from .base import Adapter, format_inbound


class SocketAdapter(Adapter):
    harness = "socket"

    def __init__(self, inject_socket: str, watch_pid: int | None = None, mode: str = "enqueue", **_):
        if not inject_socket:
            raise SystemExit("socket adapter needs --inject-socket")
        self.path = inject_socket
        self.watch_pid = watch_pid
        self.mode = mode

    def deliver(self, msg: Inbound) -> None:
        line = json.dumps({"prompt": format_inbound(msg), "mode": self.mode}) + "\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.connect(self.path)
            s.sendall(line.encode())
            reply = b""
            while not reply.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                reply += chunk
        text = reply.decode(errors="replace").strip()
        if not text.startswith("ok"):
            raise RuntimeError(f"plugin refused the message: {text or 'no answer'}")

    def is_alive(self) -> bool:
        if self.watch_pid is not None:
            try:
                os.kill(self.watch_pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                pass
        return os.path.exists(self.path)
