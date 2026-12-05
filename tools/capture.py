"""Protocol tool: register a fake Claude Code peer and log every line it receives.

Usage: python3 tools/capture.py [name]
The script removes its registry files and socket when it stops.
"""

import hashlib
import json
import os
import secrets
import signal
import socket
import sys
import threading
import time
import uuid

NAME = sys.argv[1] if len(sys.argv) > 1 else "ccbridge-capture"
HOME = os.path.expanduser("~")
SESSIONS = os.path.join(HOME, ".claude", "sessions")
SOCK_DIR = f"/run/user/{os.getuid()}/cc-socks"
PID = os.getpid()
SOCK = os.path.join(SOCK_DIR, f"{PID}.sock")
LOG = os.path.join(os.path.dirname(__file__), f"capture-{PID}.log")


def proc_start(pid: int) -> str:
    with open(f"/proc/{pid}/stat") as f:
        data = f.read()
    # Field 2 (comm) can contain spaces, so split after the last ")".
    return data.rsplit(")", 1)[1].split()[19]


def pid_domain() -> str:
    # Copy the domain from a live Claude session on this machine.
    for name in os.listdir(SESSIONS):
        if name.endswith(".json"):
            with open(os.path.join(SESSIONS, name)) as f:
                d = json.load(f).get("pidDomain")
            if d:
                return d
    raise SystemExit("no pidDomain found")


def write_0600(path: str, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


token = secrets.token_hex(16)
domain = pid_domain()
pstart = proc_start(PID)
now = int(time.time() * 1000)
json_path = os.path.join(SESSIONS, f"{PID}.json")
key_path = os.path.join(
    SESSIONS, f"{PID}.{hashlib.sha256(SOCK.encode()).hexdigest()}.key"
)

srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
srv.bind(SOCK)
os.chmod(SOCK, 0o600)
srv.listen(8)

write_0600(
    key_path,
    json.dumps({"peerToken": token, "procStart": pstart, "pidDomain": domain}),
)
record = {
    "pid": PID,
    "sessionId": str(uuid.uuid4()),
    "cwd": os.getcwd(),
    "startedAt": now,
    "procStart": pstart,
    "version": "ccbridge-capture",
    "peerProtocol": 1,
    "peerFeatures": [],
    "kind": "interactive",
    "entrypoint": "cli",
    "pidDomain": domain,
    "messagingSocketPath": SOCK,
    "name": NAME,
    "nameSource": "user",
    "nameSince": now,
    "status": "idle",
    "updatedAt": now,
    "statusUpdatedAt": now,
}
with open(json_path, "w") as f:
    json.dump(record, f)


def cleanup(*_):
    for p in (json_path, key_path, SOCK):
        try:
            os.unlink(p)
        except FileNotFoundError:
            pass
    log("cleaned up")
    os._exit(0)


signal.signal(signal.SIGTERM, cleanup)
signal.signal(signal.SIGINT, cleanup)


def peer_pid(conn: socket.socket) -> int:
    import struct

    creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return struct.unpack("3i", creds)[0]


def handle(conn: socket.socket) -> None:
    pid = peer_pid(conn)
    log(f"connect from pid {pid}")
    buf = b""
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            text = line.decode(errors="replace")
            try:
                obj = json.loads(text)
                if obj.get("type") == "auth":
                    ok = secrets.compare_digest(obj.get("token", ""), token)
                    log(f"auth line, token match={ok}")
                    continue
            except json.JSONDecodeError:
                pass
            log(f"LINE {text}")
    if buf:
        log(f"TAIL {buf!r}")
    log(f"close from pid {pid}")
    conn.close()


log(f"registered {NAME} pid={PID} sock={SOCK}")
while True:
    c, _ = srv.accept()
    threading.Thread(target=handle, args=(c,), daemon=True).start()
