import os
import subprocess
import sys

from ccbridge.adapters.base import format_inbound
from ccbridge.adapters.tmux import TmuxAdapter
from ccbridge.wire import Inbound


def test_reply_hint_uses_the_socket_address():
    msg = Inbound("id", "uds:/run/user/1/cc-socks/7.sock", "claude-a", "hi", "next")
    assert "to='uds:/run/user/1/cc-socks/7.sock'" in format_inbound(msg)


def test_tmux_adapter_refuses_a_background_process():
    # A child of a non-interactive process is never the foreground group of a terminal.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                             start_new_session=True)
    try:
        adapter = TmuxAdapter(pane="%0", watch_pid=child.pid)
        assert adapter._harness_in_foreground() is False
    finally:
        child.kill()
        child.wait()


def test_tmux_adapter_needs_the_harness_process():
    try:
        TmuxAdapter(pane="%0")
    except SystemExit:
        return
    raise AssertionError("expected SystemExit")
