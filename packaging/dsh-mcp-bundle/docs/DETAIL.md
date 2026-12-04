# local-cloud-runner MCP

Exposes `capabilities`, `plan`, and `run` as MCP tools.

- `capabilities` reads the on-disk measurement record; `action=test` explicitly runs probes.
- `plan` returns three plans with stable IDs and never calls a paid model.
- `run` executes a plan ID, reuses completed runs, and refuses to resend when a prior remote state is unconfirmed.

Limitations: no automatic free-text task decomposition, no web UI, no multi-GPU scheduler. See the repository README.
