"""Protocol tool: send one cross-session message to a Claude Code session.

Usage: python3 tools/send.py <target-name> <from-socket> <from-name> <text>
"""

import glob
import hashlib
import json
import os
import socket
import sys
import uuid

target, from_sock, from_name, text = sys.argv[1:5]
sessions = os.path.expanduser("~/.claude/sessions")

rec = None
for path in glob.glob(os.path.join(sessions, "*.json")):
    with open(path) as f:
        d = json.load(f)
    if d.get("name") == target:
        rec = d
        break
if rec is None:
    raise SystemExit(f"no session named {target}")

sock_path = rec["messagingSocketPath"]
key = os.path.join(
    sessions, f"{rec['pid']}.{hashlib.sha256(sock_path.encode()).hexdigest()}.key"
)
with open(key) as f:
    token = json.load(f)["peerToken"]

frm = f"uds:{from_sock}"
content = (
    f'<cross-session-message from="{frm}" from-name="{from_name}" '
    f'from-mode="prompting">\n{text}\n</cross-session-message>'
)
frame = {
    "msgV": 1,
    "msg_id": str(uuid.uuid4()),
    "type": "user",
    "message": {"role": "user", "content": content},
    "priority": "next",
    "from": frm,
}
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sock_path)
s.sendall(json.dumps({"type": "auth", "token": token}).encode() + b"\n")
s.sendall(json.dumps(frame).encode() + b"\n")
s.shutdown(socket.SHUT_WR)
print("sent", frame["msg_id"], "reply:", s.recv(4096))
s.close()
