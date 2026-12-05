"""The adapter interface.

The core (registry, wire format, socket server, MCP tools) does not depend on a harness.
An adapter supplies only the parts that change between harnesses:
- how to put an inbound message into a session (deliver),
- how to know that the session still exists (is_alive).

The outbound path is the same for all harnesses that can run an MCP server:
the harness calls the ccbridge MCP tools.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..wire import Inbound

REPLY_HINT = (
    "To reply, call the claude_bridge send_message tool with to={to!r}. "
    "Your plain text output does not go to that session."
)


def reply_address(msg: Inbound) -> str:
    """The address for a reply. The socket address is exact; two sessions can share a name."""
    return msg.from_addr if msg.from_addr.startswith("uds:") else msg.from_name


def format_inbound(msg: Inbound) -> str:
    """The text that the harness model sees for one inbound message."""
    return (
        f"[Message from Claude Code session {msg.from_name!r}]\n"
        f"{msg.text}\n\n"
        f"[{REPLY_HINT.format(to=reply_address(msg))}]"
    )


class Adapter(ABC):
    harness: str = ""

    @abstractmethod
    def deliver(self, msg: Inbound) -> None:
        """Put the message into the session. Raise on failure."""

    def is_alive(self) -> bool:
        """Return False when the session is gone, so that the bridge can stop."""
        return True
