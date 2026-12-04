# Claude Code registration (pending host verification)

Claude Code was not installed on the build machine. The MCP protocol surface is
the same as the verified DSH server.

Register the stdio server with the current Claude Code CLI:

```powershell
claude mcp add local-cloud-runner -- python -X utf8 C:\path\to\local-cloud-runner\mcp_server.py
```

Then start a new Claude Code session and ask it to call
`mcp__lcr__capabilities`. Pure-local work does not require DSH.

Uninstall:

```powershell
claude mcp remove local-cloud-runner
```

If your Claude Code version stores MCP servers in a settings file instead of the
CLI, use its documented stdio entry with `command: python`, `args: ["-X", "utf8",
"<absolute>/mcp_server.py"]` and `cwd` set to the repository.

Status: **pending** — no Claude Code binary was available for a real tool call.
