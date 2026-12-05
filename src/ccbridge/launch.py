"""Launchers that start a harness so that the bridge can talk to it directly.

`ccbridge agy [agy args]` starts agy with a token that ccbridge knows. It writes the token and
the log file path to a private state file named by its PID, then replaces itself with agy
(exec), so agy keeps the same PID. The SessionStart hook runs as a child of agy, finds that
PID among its ancestors, and reads the state file.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil

from .bridge import STATE_DIR
from .registry import proc_start


LAUNCH_DIR = os.path.join(STATE_DIR, "launch")


def launch_path(pid: int) -> str:
    return os.path.join(LAUNCH_DIR, f"agy-launch-{pid}.json")


def read_launch(pid: int) -> dict | None:
    """Return the launch record of a live agy process, or None."""
    try:
        with open(launch_path(pid)) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return None
    if rec.get("procStart") != proc_start(pid):
        return None  # The PID now belongs to another process.
    return rec


def sweep() -> None:
    """Delete the launch records of agy processes that have exited."""
    try:
        names = os.listdir(LAUNCH_DIR)
    except OSError:
        return
    for name in names:
        if name.startswith("agy-launch-") and name.endswith(".json"):
            try:
                pid = int(name[len("agy-launch-"):-len(".json")])
            except ValueError:
                continue  # Not a launch record of ccbridge.
            if read_launch(pid) is None:
                try:
                    os.unlink(os.path.join(LAUNCH_DIR, name))
                except OSError:
                    pass


def exec_agy(args: list[str]) -> None:
    agy = shutil.which("agy")
    if agy is None:
        raise SystemExit("agy is not on PATH")
    os.makedirs(LAUNCH_DIR, mode=0o700, exist_ok=True)
    sweep()
    pid = os.getpid()
    token = secrets.token_hex(16)
    log_dir = os.path.expanduser("~/.local/state/ccbridge")
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"agy-{pid}.log")
    rec = {"pid": pid, "procStart": proc_start(pid), "token": token, "log": log_file}
    fd = os.open(launch_path(pid), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(rec, f)
    env = {**os.environ, "ANTIGRAVITY_SERVER_CSRF_TOKEN": token}
    os.execve(agy, [agy, "--log-file", log_file, *args], env)
