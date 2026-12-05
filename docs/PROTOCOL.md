# Claude Code cross-session protocol (as observed)

This protocol is internal to Claude Code and has no documentation. The notes below come from
Claude Code 2.1.337 on Linux (`peerProtocol: 1`), from a captured exchange and from strings in
the binary. A Claude Code update can change any part of it.

## Registry: `~/.claude/sessions/`

Each local session writes two files, named by its PID.

`<pid>.json` (mode 0644) is the public record. Example fields:

```json
{"pid": 1409910, "sessionId": "<uuid>", "cwd": "/path", "startedAt": 1796422327531,
 "procStart": "102151663", "version": "2.1.337", "peerProtocol": 1,
 "peerFeatures": ["notify_idle", "reply_across_default_dirs", "artifact_yield"],
 "kind": "interactive", "entrypoint": "cli",
 "pidDomain": "linux:<machine-id>:pid:[<pid namespace inode>]",
 "messagingSocketPath": "/run/user/1000/cc-socks/1409910.sock",
 "name": "my-session", "nameSource": "user", "nameSince": 1796422327531,
 "status": "idle", "updatedAt": 1796422354498, "statusUpdatedAt": 1796422354498}
```

- `kind` must be one of `interactive`, `bg`, `daemon` or `daemon-worker`.
- `procStart` is field 22 of `/proc/<pid>/stat` (the start time in clock ticks). Claude Code
  compares it with the live process, so a reused PID does not match an old record.
- `status` is `idle`, `busy` or `shell`. `ListAgents` shows it.
- A peer with `peerFeatures: []` and `version: "ccbridge-0.1/codex"` is accepted.

`<pid>.<sha256(socket path)>.key` (mode 0600) holds the secret:

```json
{"peerToken": "<32 hex chars>", "procStart": "102151663", "pidDomain": "..."}
```

The hash is SHA-256 of the socket path string, for example
`sha256("/run/user/1000/cc-socks/1409910.sock")`.

## Socket

- Path: `/run/user/<uid>/cc-socks/<pid>.sock`. Without `XDG_RUNTIME_DIR` it is
  `/tmp/cc-socks-<uid>/`. The directory must be owned by the user and not group or world writable.
- Claude Code reads the PID of the connecting process with `SO_PEERCRED`. A sender that is not in
  the registry is still accepted when its token is correct.
- Before it sends, Claude Code opens one connection and closes it with no data (a liveness probe).

## Frames

Newline-delimited JSON. The first line must authenticate with the receiver's token:

```json
{"type": "auth", "token": "<receiver peerToken>"}
```

A message:

```json
{"msgV": 1, "msg_id": "<uuid>", "type": "user", "priority": "next",
 "from": "uds:/run/user/1000/cc-socks/<sender pid>.sock",
 "message": {"role": "user",
   "content": "<cross-session-message from=\"uds:...\" from-name=\"sender-name\" from-mode=\"prompting\">\ntext\n</cross-session-message>"}}
```

- The receiver shows the `content` to its model as is. The sender writes the envelope.
- To reply, the receiver sends to the `from` address. Its `SendMessage` tool accepts the
  `uds:` address as `to`.
- Other frame types exist (`type: "control"`, for example `notify_when_idle`). ccbridge logs
  and ignores them.
