"""Codex CLI adapter. It delivers messages with `codex queue`."""

from __future__ import annotations

import os
import subprocess

from ..wire import Inbound
from .base import Adapter, format_inbound


class CodexAdapter(Adapter):
    harness = "codex"

    def __init__(
        self,
        thread: str,
        watch_pid: int | None = None,
        resume: bool = False,
        codex_bin: str = "codex",
        **_,
    ):
        self.thread = thread
        self.watch_pid = watch_pid
        self.resume = resume
        self.codex_bin = codex_bin

    def deliver(self, msg: Inbound) -> None:
        cmd = [
            self.codex_bin,
            "queue",
            "--thread",
            self.thread,
            "--message",
            format_inbound(msg),
        ]
        if self.resume:
            cmd.append("--resume")
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(
                f"codex queue failed ({res.returncode}): {res.stderr.strip()[:500]}"
            )

    def is_alive(self) -> bool:
        if self.watch_pid is None:
            return True
        try:
            os.kill(self.watch_pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
