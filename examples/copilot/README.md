# Copilot CLI

Copy `integrations/copilot/extension.mjs` to one of these places:

- `.github/extensions/ccbridge/extension.mjs` in a project, or
- `~/.copilot/extensions/ccbridge/extension.mjs` for all projects.

Start Copilot with `copilot --experimental` (or run `/settings experimental on`), and approve
the extension launch. Copilot needs no hook and no MCP server for ccbridge.

If `ccbridge` is not on the `PATH` of Copilot, set `CCBRIDGE_BIN` to its absolute path.
