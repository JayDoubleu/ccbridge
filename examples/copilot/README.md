# Copilot CLI

Copy `integrations/copilot/extension.mjs` to one of these places:

- `.github/extensions/ccbridge/extension.mjs` in a project, or
- `~/.copilot/extensions/ccbridge/extension.mjs` for all projects.

Start Copilot with `copilot --experimental` (or run `/settings experimental on`), and approve
the extension launch. Copilot needs no hook and no MCP server for ccbridge.

The extension uses `~/.local/bin/ccbridge` if it exists, else `ccbridge` from the `PATH`. Set
`CCBRIDGE_BIN` to use another path.
