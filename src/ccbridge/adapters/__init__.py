"""Harness adapters. Each adapter puts an inbound message into one harness session."""

from __future__ import annotations

from .agy import AgyAdapter
from .base import Adapter
from .codex import CodexAdapter
from .grok import GrokAdapter
from .socket import SocketAdapter
from .tmux import TmuxAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    "codex": CodexAdapter,
    "agy": AgyAdapter,
    "grok": GrokAdapter,
    "tmux": TmuxAdapter,
    "socket": SocketAdapter,
}

# The adapter that each harness uses when its hook starts the bridge. Grok uses tmux:
# the "grok" daemon adapter delivers, but Grok 2.0.9 cannot run tools in a turn that
# it starts (see adapters/grok.py), so the model cannot reply. Choose it with --adapter. The Copilot
# extension (integrations/copilot) starts its own bridge with the socket adapter;
# the hook with tmux is the fallback when extensions are off.
DEFAULT_ADAPTER = {
    "codex": "codex",
    "agy": "agy",
    "grok": "tmux",
    "copilot": "tmux",
}


def get_adapter(name: str, **options) -> Adapter:
    try:
        cls = ADAPTERS[name]
    except KeyError:
        raise SystemExit(f"unknown adapter {name!r}; known: {', '.join(sorted(ADAPTERS))}")
    return cls(**options)
