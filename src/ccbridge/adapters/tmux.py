"""Generic fallback adapter: paste the message into the tmux pane of the TUI.

Use it for a harness that has no command to put a message into a running session.
The TUI must run inside tmux. The bridge needs the pane ID (for example "%12"),
which a hook can read from the TMUX_PANE environment variable.

The adapter uses bracketed paste, so a message with several lines arrives as one
input. Then it presses Enter to submit it. If the TUI is busy, the result depends
on the harness: most TUIs queue the input, some insert it into the prompt box.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid

from ..wire import Inbound
from .base import Adapter, format_inbound


def _tmux(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["tmux", *args], input=input_text, capture_output=True, text=True, timeout=10
    )


class TmuxAdapter(Adapter):
    harness = "tmux"

    def __init__(
        self, pane: str, watch_pid: int | None = None, submit_key: str = "Enter",
        submit_delay: float = 0.3, **_,
    ):
        if not pane:
            raise SystemExit("tmux adapter needs --pane")
        self.pane = pane
        self.watch_pid = watch_pid
        self.submit_key = submit_key
        self.submit_delay = submit_delay

    def deliver(self, msg: Inbound) -> None:
        self.paste(format_inbound(msg))

    def paste(self, text: str) -> None:
        buf = f"ccbridge-{uuid.uuid4().hex[:8]}"
        res = _tmux("load-buffer", "-b", buf, "-", input_text=text)
        if res.returncode != 0:
            raise RuntimeError(f"tmux load-buffer failed: {res.stderr.strip()}")
        res = _tmux("paste-buffer", "-p", "-d", "-b", buf, "-t", self.pane)
        if res.returncode != 0:
            raise RuntimeError(f"tmux paste-buffer failed: {res.stderr.strip()}")
        time.sleep(self.submit_delay)
        res = _tmux("send-keys", "-t", self.pane, self.submit_key)
        if res.returncode != 0:
            raise RuntimeError(f"tmux send-keys failed: {res.stderr.strip()}")

    def is_alive(self) -> bool:
        if self.watch_pid is not None:
            try:
                os.kill(self.watch_pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                pass
        res = _tmux("display-message", "-p", "-t", self.pane, "#{pane_id}")
        return res.returncode == 0 and res.stdout.strip() == self.pane
