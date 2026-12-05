# Protocol tools

These scripts found the Claude Code cross-session protocol (see `docs/PROTOCOL.md`). They do
not depend on the ccbridge package.

- `capture.py [name]` registers a fake peer and logs every line that it receives.
- `send.py <target> <from-socket> <from-name> <text>` sends one message to a Claude session.
