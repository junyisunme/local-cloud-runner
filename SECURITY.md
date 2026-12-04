# Security

- Credentials are read from environment variables (`LCR_CLOUD_API_KEY`,
  `LCR_LOCAL_API_KEY`) or the user's private config; they are never written to
  this repository, exported test results, or logs.
- The MCP server runs local tools/scripts from the task manifest. Only use
  manifests you trust; `script` tasks execute a local Python file.
- `doctor` and `export` deliberately redact hostname, home directory, project
  root, and API keys. They report `outer_agent_usage: unknown` because the
  plugin cannot observe the host Agent's whole-session token use.
- Pure-local mode disables cloud routing and failure escalation. If cloud is
  not configured, cloud routes are marked unavailable.
- Do not commit `state/`, `runs/`, `reports/`, credentials, or user material.
