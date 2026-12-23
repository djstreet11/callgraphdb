# MCP registration samples

Drop the relevant snippet into your client's MCP config and restart the client.

| File | Client | Config location |
|------|--------|-----------------|
| `claude-code.json` | Claude Code / Claude Desktop | `.mcp.json` in the project, or `claude mcp add` |
| `antigravity.json` | Antigravity IDE | `~/.gemini/config/mcp_config.json` |
| `amp.json` | Amp | `~/.config/amp/settings.json` |

Notes:

- The `--project` argument is optional when exactly one project is registered.
  Pass it explicitly whenever you have more than one, or the server exits with
  an error listing the registered names.
- Use absolute paths for both the interpreter and `cgm.py`. MCP clients do not
  inherit your shell's `PATH` or working directory.
- The server is read-only. `index` is deliberately not exposed as a tool, so an
  agent cannot trigger a costly re-index; run that yourself from the CLI.
- One server entry per project. Each `serve` process is bound to a single
  SQLite index at startup.

Verify a registration without a client:

```bash
.venv/bin/python cgm.py find "OrderService" --project myapp
```

If that returns rows, the same database is what the MCP server will serve.
