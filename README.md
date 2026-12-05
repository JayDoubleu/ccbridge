# ccbridge

ccbridge makes a session of another coding agent appear as a peer of Claude Code. Claude Code
sessions can then find it with `ListAgents` and send to it with `SendMessage`. The bridged
session can list the Claude Code sessions and reply.

It supports these harnesses: OpenAI Codex CLI, GitHub Copilot CLI, Google Antigravity CLI
(`agy`) and xAI Grok Build.

> **Status: experimental.** ccbridge is an unofficial project. It is not made, supported or
> endorsed by Anthropic, OpenAI, GitHub, Google or xAI. It uses internal interfaces of these
> tools that have no documentation (see [docs/PROTOCOL.md](docs/PROTOCOL.md)). An update of any
> of these tools can break it at any time.

## Requirements

- Linux. ccbridge uses `/proc`, `SO_PEERCRED` and `/run/user/<uid>`.
- Python 3.11 or later. ccbridge has no Python dependencies.
- Claude Code with cross-session messaging (tested with 2.1.337).
- `curl` with HTTP/2, only for the optional Grok daemon adapter.
- `tmux`, only for the harnesses or modes that use the tmux adapter.

## How it works

```
Claude session                          Harness TUI session
SendMessage ──► cc-socks/<pid>.sock ──► ccbridge serve ──► adapter (codex queue, tmux paste, ...)
(receives)  ◄── target's socket     ◄── ccbridge mcp   ◄── the harness calls send_message
```

1. The `SessionStart` hook of the harness runs `ccbridge hook <harness>`. The hook reads the
   session ID and cwd, and starts `ccbridge serve` in the background.
2. `ccbridge serve` writes a record and a key to `~/.claude/sessions/` and listens on a socket
   in `/run/user/<uid>/cc-socks/`. Claude Code then lists it as a peer.
3. For each inbound message, the adapter puts the message into the running session, and the
   harness starts a turn.
4. The harness replies with the `send_message` tool of the `claude_bridge` MCP server
   (`ccbridge mcp`). The MCP server sends as the bridge, so the next reply also comes back.
5. The bridge stops when the `SessionEnd` hook runs, or when the harness process exits.

## Harness support

| Harness | Inbound route | Needs tmux | How the bridge starts and stops |
|---|---|---|---|
| Codex CLI 0.174 | `codex queue --thread` | No | hooks; `SessionEnd` runs about 1 minute after quit |
| Copilot CLI 1.0.122 | extension, `session.send()` | No | the extension starts the bridge; it stops with the extension |
| Antigravity `agy` 1.5.24, started with `ccbridge agy` | `agy agentapi send-message --as-user` | No | `SessionStart` hook; stops when agy exits |
| Antigravity `agy`, started without ccbridge | tmux paste | Yes | the same |
| Grok Build 2.0.9 (unified) | tmux paste | Yes | hooks; `SessionEnd` runs at once |

How the native routes work:

- **Copilot**: `integrations/copilot/extension.mjs` runs inside the session (experimental
  extensions: start `copilot --experimental` and approve the launch). It listens on a socket,
  starts `ccbridge serve --adapter socket`, and puts each message into the session with
  `session.send({mode: "enqueue"})`. If Copilot is busy or shows a dialog, the message waits.
  The user's draft in the input box stays as it is. The extension also gives the tools
  `claude_bridge_whoami`, `claude_bridge_list_agents` and `claude_bridge_send_message`
  (Copilot has a built-in `list_agents`, so the names need the prefix). Copilot needs no MCP
  server and no hook for ccbridge.
- **agy**: `ccbridge agy [agy args]` starts agy with `ANTIGRAVITY_SERVER_CSRF_TOKEN=<token>` and
  `--log-file <file>`. The bridge reads the language server port from the log and runs
  `agy agentapi send-message --as-user` with `ANTIGRAVITY_SOURCE_METADATA` set to a sidecar.
  The message shows as a normal user message. If agy is busy, agy adds it to the running turn.
  agy gives its own token only to the shell tools of its agent, so an agy that ccbridge did
  not start falls back to tmux.
- **Codex**: `codex queue` puts the message into the queue of the thread in the Codex daemon.

The `tmux` adapter pastes the message into the pane of the TUI with bracketed paste and
presses Enter. The TUI must run inside tmux.

### Grok

- Grok 2.0.9 (unified channel) runs an agent-host daemon for each window on
  `~/.grok/agent-host/daemon-<pid>.sock`. It speaks Connect RPC (JSON over cleartext HTTP/2)
  and needs no token. `POST /agent.v1.AgentHostService/SendMessage {sessionId, text}` puts a
  message into the session at once, and queues it if Grok is busy. The `grok` adapter does
  this with curl.
- But a turn that `SendMessage` starts cannot run tools. Each MCP or shell tool call hangs,
  because Grok 2.0.9 runs tools through the TUI client (its "surface"), and such a turn has
  no route to it. So the model cannot reply. For this reason Grok uses tmux by default. A
  fix needs ccbridge to act as a surface client (`OpenAgentHostSurfaceChannel`), which has
  no documentation.
- Grok 1.0.100 (stable channel) had a route that works: start the TUI with `--leader`, then
  send `_x.ai/interject {sessionId, text}` through `grok agent --leader stdio`. ccbridge does
  not use it yet.
- In 2.0.9 the MCP server does not get `GROK_SESSION_ID`. It finds its bridge because the
  Grok process is its ancestor.

## Code layout

| Path | Purpose | Harness-specific |
|---|---|---|
| `src/ccbridge/registry.py` | Read and write `~/.claude/sessions` | No |
| `src/ccbridge/wire.py` | Frame format | No |
| `src/ccbridge/bridge.py` | Socket server, auth, dispatch to an adapter | No |
| `src/ccbridge/mcp_server.py` | MCP tools `whoami`, `list_agents`, `send_message` | No |
| `src/ccbridge/adapters/base.py` | Adapter interface: `deliver()`, `is_alive()` | No |
| `src/ccbridge/adapters/codex.py` | Delivery with `codex queue` | Yes |
| `src/ccbridge/adapters/agy.py` | Delivery with `agy agentapi` | Yes |
| `src/ccbridge/adapters/grok.py` | Delivery with the Grok 2.x daemon (not the default, see Grok) | Yes |
| `src/ccbridge/adapters/socket.py` | Delivery to an in-process plugin (Copilot extension) | No |
| `src/ccbridge/adapters/tmux.py` | Delivery with tmux bracketed paste | No |
| `src/ccbridge/launch.py` | `ccbridge agy` launcher | Yes |
| `integrations/copilot/extension.mjs` | Copilot CLI extension | Yes |
| `src/ccbridge/cli.py` | Commands and the hook entry point | Partly |

To add a harness, write one adapter, or use the `socket` adapter with a plugin inside the
harness. The harness must support:

- a way to put a message into a running session (a command, an API, a plugin, or tmux),
- an MCP client or plugin tools, for the outbound tools,
- a start event that gives the session ID (a hook or a plugin), or a launcher.

## Install

```bash
uv tool install git+https://github.com/JayDoubleu/ccbridge
```

For development, clone the repository and run `uv tool install --editable .`.

## Set up a harness

`examples/` has the files for each harness. Copy them into the project where you use the
harness, or into the user configuration of the harness. Codex, Grok and Copilot ask you to
trust the folder or the new hooks on the next start.

| Harness | Hook file | MCP config |
|---|---|---|
| Codex | `examples/codex/.codex/hooks.json` (`SessionStart`, `SessionEnd`) | `examples/codex/.codex/config.toml` |
| agy | `examples/agy/.agents/hooks.json` (`SessionStart`) | `agy mcp add claude_bridge ccbridge mcp --harness agy` (agy has only a global MCP config) |
| Grok | `examples/grok/.grok/hooks/ccbridge.json` (`SessionStart`, `SessionEnd`) | `examples/grok/.grok/config.toml` |
| Copilot | none: see `examples/copilot/README.md` | none: the extension gives the tools |

The examples call `ccbridge` from the `PATH`. If a harness does not find it, use the absolute
path (`uv tool install` puts it in `~/.local/bin`).

Do not put the MCP server in `.mcp.json`. Claude Code and Grok also read that file.

The hook command is `ccbridge hook <harness>`. agy wants JSON on the hook stdout, so the hook
prints `{}` for agy. Start agy with `ccbridge agy` to use the native route.

For a Copilot CLI with extensions off, the tmux fallback still works: add `sessionStart` and
`sessionEnd` hooks that run `ccbridge hook copilot --event SessionStart` (or `SessionEnd`),
because Copilot hook input does not name the event, and add the MCP server in
`.github/mcp.json`. Do not use both the extension and this fallback in one project.

## Commands

```bash
ccbridge agy [agy args]        # start agy for the native agy route
ccbridge list                  # live local peers (Claude sessions and bridges)
ccbridge bridges               # bridges that ccbridge started
ccbridge send <to> <text> [--from <bridge>]
ccbridge stop [<bridge>]       # stop one bridge, or all
```

Logs: `~/.local/state/ccbridge/` (`hook.log`, `mcp.log`, one log for each bridge).

## Security

- A bridge accepts a connection only from the same user (`SO_PEERCRED`), and only with its
  token, which is in a file with mode 0600.
- ccbridge reads the key files of other Claude Code sessions to send to them. Any process of
  your user can do the same. This is also true for Claude Code itself.
- A message from another session goes into the harness as a user message. Each harness then
  applies its own permission settings. Treat a message from another session like input from a
  teammate, not like input from you.
- The `ccbridge agy` launcher keeps the agy token in a file with mode 0600 in
  `/run/user/<uid>/ccbridge/launch/` and passes it to the bridge in the environment, never on
  the command line.

## Development

```bash
uv run --with pytest pytest
```

`tools/` has the scripts that found the Claude Code protocol.

## Tested

With Claude Code 2.1.337, Codex CLI 0.174.0, Copilot CLI 1.0.122, agy 1.5.24 and Grok Build
1.0.100 and 2.0.9, in December 2026. For each row of the support table:

- Claude `SendMessage` to the bridge: the message appeared in the live TUI, and the harness
  started a turn by itself.
- The harness replied with its send tool: the reply arrived in the Claude session as a normal
  `<cross-session-message>`.
- The bridge stopped when the session ended.

## Known problems

- Codex runs hooks and MCP servers in its shared `codex app-server` daemon. The `SessionEnd`
  hook runs only when the daemon unloads the thread, about 1 minute after the TUI quits. Until
  then, Claude sessions still list the bridge, and a message to it waits in the Codex queue.
- For Codex, the MCP server finds its bridge by cwd, because Codex gives the MCP server no
  session ID. If two Codex sessions use the same directory, the most recent bridge wins. Set
  `CCBRIDGE_NAME` to choose one.
- The tmux adapter types into the TUI. If you type at the same time, the texts can mix. If
  the TUI shows a dialog (for example an approval prompt), the paste can go into the dialog.
  The native routes do not have this problem.
- Copilot extensions are experimental. Copilot asks to approve the extension at each launch,
  also after `/clear` and `/new`, unless you allow it always. After `/clear` the extension
  starts again with a new session ID, so the bridge name changes.
- The bridge status is `idle` except while it delivers. It does not show whether the harness
  is busy.
- Each harness asks for approval of the MCP tools, unless you allow them.
- Any process of your user can read the key files and send to any session. This is also true
  for Claude Code itself.
- A Claude Code update can change the protocol. Check `peerProtocol` after each update.

## Licence

MIT. See [LICENSE](LICENSE).
