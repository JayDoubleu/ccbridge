"""ccbridge command line.

  ccbridge serve --harness H --thread <id> [--name N] [--cwd D] [--watch-pid P]
                 [--adapter A] [--pane %N] [--resume]
  ccbridge hook H              # session hook of harness H: reads JSON on stdin, starts `serve`
  ccbridge mcp --harness H     # stdio MCP server for the harness
  (H is codex, agy, grok or copilot)
  ccbridge call TOOL --harness H --thread <id> --args JSON  # one tool, for a plugin
  ccbridge agy [agy args]      # start agy so that the bridge needs no tmux
  ccbridge list                # live local peers
  ccbridge bridges             # live bridges started by ccbridge
  ccbridge send <to> <text> [--from NAME]
  ccbridge stop [NAME]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import subprocess
import sys

from . import registry, wire
from .adapters import DEFAULT_ADAPTER, get_adapter
from .bridge import STATE_DIR, Bridge, list_bridges

LOG_DIR = os.path.expanduser("~/.local/state/ccbridge")


def _setup_logging(name: str, to_stderr: bool) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(os.path.join(LOG_DIR, f"{name}.log"))]
    if to_stderr:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(process)d %(name)s %(levelname)s %(message)s",
        handlers=handlers,
    )


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30] or "session"


def default_name(harness: str, cwd: str, thread: str) -> str:
    return f"{harness}-{_slug(os.path.basename(cwd))}-{thread.replace('-', '')[-4:]}"


# Process names of each harness TUI, to find the owner process of a hook.
HARNESS_EXES = {
    "codex": ("codex",),
    "agy": ("agy",),
    "grok": ("grok",),
    "copilot": ("copilot",),
}

# Hook input fields differ between harnesses. Take the first one that is set.
SESSION_KEYS = ("session_id", "sessionId", "conversationId", "thread_id")
CWD_KEYS = ("cwd", "workspaceRoot", "workspace_root")
EVENT_KEYS = ("hook_event_name", "hookEventName", "event")
SESSION_ENV = ("GROK_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "COPILOT_AGENT_SESSION_ID")


def _first(data: dict, keys) -> str | None:
    for k in keys:
        v = data.get(k)
        if isinstance(v, str) and v:
            return v
    return None


def _proc(pid: int) -> tuple[list[str], int] | None:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
        with open(f"/proc/{pid}/stat") as f:
            ppid = int(f.read().rsplit(")", 1)[1].split()[1])
    except OSError:
        return None
    return args, ppid


def owner_pid(harness: str) -> int | None:
    """Find the nearest ancestor process that is the harness itself."""
    names = HARNESS_EXES.get(harness, (harness,))
    pid = os.getppid()
    while pid > 1:
        info = _proc(pid)
        if info is None:
            return None
        args, ppid = info
        if any(os.path.basename(a).startswith(names) for a in args[:2]):
            return pid
        pid = ppid
    return None


def cmd_serve(a: argparse.Namespace) -> None:
    cwd = os.path.abspath(a.cwd or os.getcwd())
    name = a.name or default_name(a.harness, cwd, a.thread)
    _setup_logging(name, to_stderr=True)
    if any(b["name"] == name for b in list_bridges()):
        logging.info("bridge %s already runs; nothing to do", name)
        return
    adapter_name = a.adapter or DEFAULT_ADAPTER.get(a.harness, a.harness)
    agy_token = os.environ.pop("CCBRIDGE_AGY_TOKEN", None)
    if adapter_name == "agy" and not agy_token:
        if not a.pane:
            raise SystemExit("agy was not started with `ccbridge agy`, and it does not run in tmux")
        # Only `ccbridge agy` knows the language server token.
        logging.info("agy was not started with `ccbridge agy`; using the tmux adapter")
        adapter_name = "tmux"
    if adapter_name == "grok":
        from .adapters.grok import daemon_socket

        import time

        for _ in range(20):  # The daemon can start a moment after the hook.
            if a.watch_pid and os.path.exists(daemon_socket(a.watch_pid)):
                break
            time.sleep(0.5)
        if not (a.watch_pid and os.path.exists(daemon_socket(a.watch_pid))):
            if not a.pane:
                raise SystemExit("no Grok agent-host daemon socket, and grok does not run in tmux")
            # Grok 1.x has no agent-host daemon for each window.
            logging.info("no Grok agent-host daemon socket; using the tmux adapter")
            adapter_name = "tmux"
    adapter = get_adapter(
        adapter_name, thread=a.thread, watch_pid=a.watch_pid, resume=a.resume, pane=a.pane,
        inject_socket=a.inject_socket, agy_token=agy_token,
        agy_log=os.environ.pop("CCBRIDGE_AGY_LOG", None),
    )
    extra = {"thread": a.thread, "watchPid": a.watch_pid, "pane": a.pane,
             "injectSocket": a.inject_socket}
    Bridge(name, cwd, a.harness, adapter, extra=extra).run()


def cmd_hook(a: argparse.Namespace) -> None:
    """Session hook for any harness. Never fail the hook: always exit 0."""
    _setup_logging("hook", to_stderr=False)
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    try:
        _hook(a, data)
    except Exception:
        logging.exception("hook failed")
    if a.harness == "agy":
        print("{}")  # agy wants JSON on stdout.


def _hook(a: argparse.Namespace, data: dict) -> None:
    logging.info(
        "hook %s input: %s env: %s", a.harness,
        {k: v for k, v in data.items() if "transcript" not in k.lower()},
        sorted(k for k in os.environ if k.startswith(("GROK", "ANTIGRAVITY", "COPILOT", "CODEX", "TMUX"))),
    )
    if os.environ.get("CCBRIDGE_DISABLE") == "1":
        return
    thread = _first(data, SESSION_KEYS) or _first(os.environ, SESSION_ENV)
    cwd = _first(data, CWD_KEYS) or os.getcwd()
    event = a.event or _first(data, EVENT_KEYS) or "SessionStart"
    if not thread:
        logging.warning("hook input has no session ID")
        return
    if event.lower() in ("sessionend", "session_end"):
        for b in list_bridges():
            if b.get("thread") == thread:
                os.kill(b["pid"], signal.SIGTERM)
                logging.info("hook: stopped %s for thread %s", b["name"], thread)
        return
    if any(b.get("thread") == thread for b in list_bridges()):
        logging.info("hook: bridge for thread %s already runs", thread)
        return
    # Codex runs hooks in its shared app-server daemon, so no ancestor process
    # ends with the session. For the other harnesses the TUI is an ancestor.
    watch = None if a.harness == "codex" else owner_pid(a.harness)
    adapter = DEFAULT_ADAPTER.get(a.harness, a.harness)
    pane = os.environ.get("TMUX_PANE")
    env = os.environ.copy()
    if a.harness == "agy":
        from .launch import read_launch

        rec = read_launch(watch) if watch else None
        if rec:
            env["CCBRIDGE_AGY_TOKEN"], env["CCBRIDGE_AGY_LOG"] = rec["token"], rec["log"]
        elif not pane:
            logging.warning("hook: agy was not started with `ccbridge agy` and is not in tmux; no bridge")
            return
    if adapter == "tmux" and not pane:
        logging.warning("hook: %s needs tmux, but TMUX_PANE is not set; no bridge", a.harness)
        return
    logging.info("hook: thread=%s cwd=%s watch_pid=%s pane=%s", thread, cwd, watch, pane)
    cmd = [sys.executable, "-m", "ccbridge", "serve", "--harness", a.harness,
           "--thread", thread, "--cwd", cwd]
    if watch:
        cmd += ["--watch-pid", str(watch)]
    if pane:
        cmd += ["--pane", pane]
    if a.resume:
        cmd.append("--resume")
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        cwd=cwd,
        env=env,
    )


def cmd_mcp(a: argparse.Namespace) -> None:
    _setup_logging("mcp", to_stderr=False)
    from .mcp_server import serve

    serve(a.harness)


def cmd_call(a: argparse.Namespace) -> None:
    """Run one bridge tool for an in-process plugin (for example the Copilot extension)."""
    import time

    from .mcp_server import _call

    me = None
    for _ in range(20):  # The plugin can call a tool before its bridge has registered.
        me = next((b for b in list_bridges() if b.get("thread") == a.thread), None)
        if me or not a.thread:
            break
        time.sleep(0.25)
    try:
        print(_call(a.tool, json.loads(a.args), a.harness, me=me))
    except Exception as e:
        raise SystemExit(str(e))


def cmd_list(a: argparse.Namespace) -> None:
    for p in registry.list_peers():
        kind = "bridge" if p.is_bridge else "claude"
        print(f"{p.name:40} {kind:7} {p.status:6} {p.cwd}")


def cmd_bridges(a: argparse.Namespace) -> None:
    for b in list_bridges():
        print(json.dumps(b))


def cmd_send(a: argparse.Namespace) -> None:
    peer = registry.find_peer(a.to)
    if a.from_name:
        me = next((b for b in list_bridges() if b["name"] == a.from_name), None)
        if me is None:
            raise SystemExit(f"no bridge named {a.from_name}")
        from_addr, from_name = f"uds:{me['socket']}", me["name"]
    else:
        # No bridge: a reply has nowhere to go, so say so in the name.
        from_addr, from_name = "uds:/dev/null", "ccbridge-cli (cannot receive replies)"
    print(wire.send(peer, from_addr, from_name, a.text))


def cmd_stop(a: argparse.Namespace) -> None:
    for b in list_bridges():
        if a.name in (None, b["name"]):
            os.kill(b["pid"], signal.SIGTERM)
            print(f"stopped {b['name']} (pid {b['pid']})")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["agy"]:
        # `ccbridge agy [agy args]`: start agy so that the bridge can deliver without tmux.
        from .launch import exec_agy

        exec_agy(argv[1:])
    p = argparse.ArgumentParser(prog="ccbridge")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve")
    s.add_argument("--harness", default="codex")
    s.add_argument("--thread", required=True)
    s.add_argument("--name")
    s.add_argument("--cwd")
    s.add_argument("--watch-pid", type=int)
    s.add_argument("--adapter", help="override the default adapter of the harness")
    s.add_argument("--pane", help="tmux pane ID, for the tmux adapter")
    s.add_argument("--inject-socket", help="plugin socket, for the socket adapter")
    s.add_argument("--resume", action="store_true")
    s.set_defaults(func=cmd_serve)

    h = sub.add_parser("hook")
    h.add_argument("harness", nargs="?", default="codex")
    h.add_argument("--resume", action="store_true")
    h.add_argument("--event", help="hook event, if the input does not name it (SessionStart or SessionEnd)")
    h.set_defaults(func=cmd_hook)

    m = sub.add_parser("mcp")
    m.add_argument("--harness", default="codex")
    m.set_defaults(func=cmd_mcp)

    c = sub.add_parser("call")
    c.add_argument("tool", choices=["whoami", "list_agents", "send_message"])
    c.add_argument("--harness", required=True)
    c.add_argument("--thread", required=True)
    c.add_argument("--args", default="{}")
    c.set_defaults(func=cmd_call)

    sub.add_parser("list").set_defaults(func=cmd_list)
    sub.add_parser("bridges").set_defaults(func=cmd_bridges)

    se = sub.add_parser("send")
    se.add_argument("to")
    se.add_argument("text")
    se.add_argument("--from", dest="from_name")
    se.set_defaults(func=cmd_send)

    st = sub.add_parser("stop")
    st.add_argument("name", nargs="?")
    st.set_defaults(func=cmd_stop)

    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
