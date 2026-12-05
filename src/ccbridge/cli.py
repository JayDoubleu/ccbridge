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
  ccbridge rename OLD NEW      # give a bridge a new peer name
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
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
HARNESSES = ("codex", "agy", "grok", "copilot")


def _private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def _private_file(path: str) -> str:
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
    os.chmod(path, 0o600)
    return path


def _setup_logging(name: str, to_stderr: bool) -> None:
    _private_dir(LOG_DIR)
    path = _private_file(os.path.join(LOG_DIR, f"{name}.log"))
    handlers: list[logging.Handler] = [logging.FileHandler(path)]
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


def _free_name(name: str) -> str:
    """Return name, or name-2, name-3, ... if another peer uses it.

    A bridge of an old session (for example before Copilot /clear) can hold the name for a
    few seconds, so wait for it before choosing another name.
    """
    import time

    for _ in range(12):
        if not any(p.name == name for p in registry.list_peers()):
            return name
        time.sleep(0.5)
    n = 2
    while any(p.name == f"{name}-{n}" for p in registry.list_peers()):
        n += 1
    logging.info("name %s is in use; using %s-%s", name, name, n)
    return f"{name}-{n}"


def _thread_lock(thread: str):
    """Hold a lock for the session, so that only one bridge runs for it. Return None if taken."""
    import fcntl
    import hashlib

    lock_dir = os.path.join(STATE_DIR, "lock")
    os.makedirs(lock_dir, mode=0o700, exist_ok=True)
    digest = hashlib.sha256(thread.encode()).hexdigest()[:32]
    f = open(os.path.join(lock_dir, f"{digest}.lock"), "a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    return f  # Keep it open: the lock ends when this process exits.


def cmd_serve(a: argparse.Namespace) -> None:
    cwd = os.path.abspath(a.cwd or os.getcwd())
    requested = a.name or os.environ.get("CCBRIDGE_NAME")
    if requested and not NAME_RE.match(requested):
        _setup_logging("serve", to_stderr=True)
        logging.error("bad bridge name %r: use 1 to 64 letters, digits, '.', '_' or '-'", requested)
        raise SystemExit(2)
    name = requested or default_name(a.harness, cwd, a.thread)
    _setup_logging(name, to_stderr=True)
    try:
        _serve(a, cwd, name, requested)
    except SystemExit as e:
        if e.code not in (None, 0):
            logging.error("bridge did not start: %s", e.code)
        raise
    except Exception:
        logging.exception("bridge failed")
        raise


def _serve(a: argparse.Namespace, cwd: str, name: str, requested: str | None) -> None:
    lock = _thread_lock(a.thread)
    if lock is None or any(b.get("thread") == a.thread for b in list_bridges()):
        logging.info("a bridge for session %s already runs; nothing to do", a.thread)
        return
    name = _free_name(name)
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
             "injectSocket": a.inject_socket, "requestedName": requested or name}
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
    # Log only these keys. Other keys can hold prompt text.
    logging.info(
        "hook %s input: %s", a.harness,
        {k: data[k] for k in (*SESSION_KEYS, *CWD_KEYS, *EVENT_KEYS, "source", "reason") if k in data},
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
    if pane and not watch and a.harness != "codex":
        # The tmux adapter pastes only while the harness is in the foreground of the pane,
        # so it needs the harness process.
        logging.warning("hook: %s process not found; no bridge", a.harness)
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
    # The bridge logs to its own file. Errors before that go to serve.log.
    err = open(_private_file(os.path.join(LOG_DIR, "serve.log")), "a")
    subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=err,
        stderr=err,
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
        # "-" reads the arguments from stdin, so that message text is not in the process list.
        args = json.loads(sys.stdin.read() if a.args == "-" else a.args)
        print(_call(a.tool, args, a.harness, me=me))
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


def cmd_rename(a: argparse.Namespace) -> None:
    if not NAME_RE.match(a.new):
        raise SystemExit("use 1 to 64 letters, digits, '.', '_' or '-' for the name")
    if any(p.name == a.new for p in registry.list_peers()):
        raise SystemExit(f"a peer named {a.new!r} already exists")
    bridge = next((b for b in list_bridges() if b["name"] == a.old), None)
    if bridge is None:
        raise SystemExit(f"no bridge named {a.old!r}; see `ccbridge bridges`")
    import time

    from .bridge import write_state

    path = os.path.join(STATE_DIR, f"{bridge['pid']}.json")
    with open(path) as f:
        st = json.load(f)
    st["newName"] = a.new
    write_state(path, st)
    os.kill(bridge["pid"], signal.SIGUSR1)
    for _ in range(20):
        time.sleep(0.25)
        if any(p.name == a.new and p.pid == bridge["pid"] for p in registry.list_peers()):
            print(f"renamed {a.old} to {a.new}")
            return
    raise SystemExit(f"the bridge did not take the new name; see {LOG_DIR}/{a.old}.log")


def cmd_stop(a: argparse.Namespace) -> None:
    for b in list_bridges():
        if a.name in (None, b["name"]):
            os.kill(b["pid"], signal.SIGTERM)
            print(f"stopped {b['name']} (pid {b['pid']})")


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("ccbridge")
    except PackageNotFoundError:
        return "unknown"


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["agy"]:
        # `ccbridge agy [agy args]`: start agy so that the bridge can deliver without tmux.
        from .launch import exec_agy

        exec_agy(argv[1:])
    p = argparse.ArgumentParser(prog="ccbridge")
    p.add_argument("--version", action="version", version=f"%(prog)s {_version()}")
    sub = p.add_subparsers(dest="cmd", required=True)

    # `ccbridge agy` runs before argparse (see above). This entry is only for --help.
    sub.add_parser(
        "agy", help="start agy so that the bridge can deliver without tmux",
        description="Start agy with a token that the bridge knows. Usage: ccbridge agy [agy args]",
        add_help=False,
    )

    s = sub.add_parser("serve")
    s.add_argument("--harness", default="codex", choices=HARNESSES)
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
    h.add_argument("harness", nargs="?", default="codex", choices=HARNESSES)
    h.add_argument("--resume", action="store_true")
    h.add_argument("--event", help="hook event, if the input does not name it (SessionStart or SessionEnd)")
    h.set_defaults(func=cmd_hook)

    m = sub.add_parser("mcp")
    m.add_argument("--harness", default="codex", choices=HARNESSES)
    m.set_defaults(func=cmd_mcp)

    c = sub.add_parser("call")
    c.add_argument("tool", choices=["whoami", "list_agents", "send_message"])
    c.add_argument("--harness", required=True, choices=HARNESSES)
    c.add_argument("--thread", required=True)
    c.add_argument("--args", default="{}", help="JSON arguments, or - to read them from stdin")
    c.set_defaults(func=cmd_call)

    sub.add_parser("list").set_defaults(func=cmd_list)
    sub.add_parser("bridges").set_defaults(func=cmd_bridges)

    se = sub.add_parser("send")
    se.add_argument("to")
    se.add_argument("text")
    se.add_argument("--from", dest="from_name")
    se.set_defaults(func=cmd_send)

    rn = sub.add_parser("rename")
    rn.add_argument("old")
    rn.add_argument("new")
    rn.set_defaults(func=cmd_rename)

    st = sub.add_parser("stop")
    st.add_argument("name", nargs="?")
    st.set_defaults(func=cmd_stop)

    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
