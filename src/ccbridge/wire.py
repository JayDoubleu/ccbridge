"""The Claude Code cross-session wire format (peerProtocol 1).

A connection carries newline-delimited JSON. The first line authenticates:
    {"type":"auth","token":"<receiver peerToken>"}
A message line looks like this:
    {"msgV":1,"msg_id":"<uuid>","type":"user","priority":"next",
     "from":"uds:<sender socket>",
     "message":{"role":"user","content":"<cross-session-message ...>text</cross-session-message>"}}
"""

from __future__ import annotations

import html
import json
import re
import socket
import uuid
from dataclasses import dataclass

from .registry import Peer

_ENVELOPE = re.compile(
    r"^<cross-session-message(?P<attrs>[^>]*)>\n?(?P<body>.*?)\n?</cross-session-message>\s*$",
    re.S,
)
_ATTR = re.compile(r'([\w-]+)="([^"]*)"')


@dataclass
class Inbound:
    msg_id: str
    from_addr: str
    from_name: str
    text: str
    priority: str


def _attr(value: str) -> str:
    # Keep the attribute on one line and inside its quotes.
    return html.escape(value.replace("\n", " ").replace("\r", " "), quote=True)


_TAG = re.compile(r"<(/?)(cross-session-message)", re.I)


def _body(text: str) -> str:
    # A body must not open or close the envelope. Without this, a message that contains
    # "</cross-session-message>" ends the envelope early, and the receiver reads the rest
    # as text that does not come from the sender. A backslash breaks the tag.
    return _TAG.sub(r"<\1\\\2", text)


def build_frame(from_addr: str, from_name: str, text: str) -> dict:
    content = (
        f'<cross-session-message from="{_attr(from_addr)}" '
        f'from-name="{_attr(from_name)}" from-mode="prompting">\n'
        f"{_body(text)}\n</cross-session-message>"
    )
    return {
        "msgV": 1,
        "msg_id": str(uuid.uuid4()),
        "type": "user",
        "message": {"role": "user", "content": content},
        "priority": "next",
        "from": from_addr,
    }


def send(peer: Peer, from_addr: str, from_name: str, text: str) -> str:
    """Send one message to a peer. Return the msg_id."""
    frame = build_frame(from_addr, from_name, text)
    token = peer.token()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(peer.socket_path)
        s.sendall(json.dumps({"type": "auth", "token": token}).encode() + b"\n")
        s.sendall(json.dumps(frame).encode() + b"\n")
        s.shutdown(socket.SHUT_WR)
    return frame["msg_id"]


def parse_message(obj: dict) -> Inbound | None:
    """Turn a "user" frame into an Inbound message. Return None for other frames."""
    if obj.get("type") != "user":
        return None
    msg = obj.get("message") or {}
    content = msg.get("content", "")
    if isinstance(content, list):
        content = "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    from_addr = obj.get("from", "")
    from_name = from_addr
    text = content
    m = _ENVELOPE.match(content)
    if m:
        attrs = dict(_ATTR.findall(m.group("attrs")))
        from_addr = html.unescape(attrs.get("from", from_addr))
        from_name = html.unescape(attrs.get("from-name", from_addr))
        text = m.group("body")
    return Inbound(
        msg_id=obj.get("msg_id", ""),
        from_addr=from_addr,
        from_name=from_name,
        text=text,
        priority=obj.get("priority", "next"),
    )
