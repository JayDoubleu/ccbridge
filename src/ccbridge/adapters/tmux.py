"""Generic fallback adapter: paste the message into the tmux pane of the TUI.

Use it for a harness that has no command to put a message into a running session.
The TUI must run inside tmux. The bridge needs the pane ID (for example "%12"),
which a hook can read from the TMUX_PANE environment variable.

The adapter uses bracketed paste, so a message with several lines arrives as one
input. Then it presses Enter to submit it. If the TUI is busy, the result depends
on the harness: most TUIs queue the input, some insert it into the prompt box.

Safety: the adapter types into the pane. So before each paste it checks that the
harness process still exists (same PID and start time) and is the foreground process
group of its terminal. If the harness has exited and a shell has the terminal, the
message is not delivered. The adapter cannot see a dialog inside the TUI: if an
approval dialog is open, Enter can select its default option.
"""

from __future__ import annotations

import subprocess
import time
import uuid

from ..registry import proc_start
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
        if not watch_pid:
            raise SystemExit("tmux adapter needs the harness process (--watch-pid)")
        self.pane = pane
        self.watch_pid = watch_pid
        self.watch_start = proc_start(watch_pid)
        self.submit_key = submit_key
        self.submit_delay = submit_delay

    def _harness_in_foreground(self) -> bool:
        try:
            with open(f"/proc/{self.watch_pid}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except OSError:
            return False
        # Fields after the name: state ppid pgrp session tty_nr tpgid ... starttime is [19].
        pgrp, tpgid = int(fields[2]), int(fields[5])
        return fields[19] == self.watch_start and tpgid == pgrp

    def deliver(self, msg: Inbound) -> None:
        if not self._harness_in_foreground():
            raise RuntimeError("the harness is not in the foreground of its terminal; not pasting")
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
        if proc_start(self.watch_pid) != self.watch_start:
            return False
        res = _tmux("display-message", "-p", "-t", self.pane, "#{pane_id}")
        return res.returncode == 0 and res.stdout.strip() == self.pane
