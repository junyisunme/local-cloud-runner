# Codex registration (pending host verification)

Codex was not installed on the build machine. The MCP protocol surface is the
same as the verified DSH server.

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.local-cloud-runner]
command = "python"
args = ["-X", "utf8", "C:/path/to/local-cloud-runner/mcp_server.py"]
cwd = "C:/path/to/local-cloud-runner"
```

Then start a new Codex session and ask it to call `mcp__lcr__capabilities`.
Pure-local work does not require DSH.

Uninstall: remove the `[mcp_servers.local-cloud-runner]` block.

Status: **pending** — no Codex binary was available for a real tool call.
