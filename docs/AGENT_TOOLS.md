# Agent tools

MCP server name: `lcr`. Tool names follow the host convention:
`mcp__lcr__capabilities`, `mcp__lcr__plan`, `mcp__lcr__run`.

## capabilities

```json
{"action": "show"}
```

Read-only. Returns a compact per-model summary. It never runs probes. Use
`{"action":"discover"}` to refresh service/model identity, and
`{"action":"test","suite":"quick|context|dev|full","models":["..."]}` only when
the user explicitly asks to measure. `{"detail":true}` returns the raw store.

## plan

```json
{
  "manifest": "C:/work/tasks.json",
  "extra_wait": "2m",
  "local_only": false
}
```

or a structured array:

```json
{
  "tasks": [
    {
      "id": "summarize-1",
      "type": "classification",
      "instruction": "Label each item.",
      "material": {"path": "materials/items.json"},
      "delivery": {"required_ids": ["K01"], "labels": ["提取"]},
      "acceptance": {"kind": "classification", "key_path": "keys/items.json"}
    }
  ],
  "workdir": "C:/work",
  "local_only": true
}
```

Relative paths resolve against `workdir` for a tasks array, or the manifest
directory for a manifest. The response contains three plans with stable
`plan_id`s, selection, estimated wall/token usage, evidence and unverified
items. **Planning never calls a paid model.**

## run

```json
{"plan_id": "plan-..."}
```

Runs that plan once. Completed result is persisted and returned on duplicate
submission. Material/config/capability changes return `material_changed`,
`config_changed` or `capability_changed`. A previous execution with a persisted
`running` intent but no result returns `remote_state_unknown` and is not
automatically resent. The Agent should inspect the run directory / host state
before deciding to submit a new plan.

## Output policy

The tool returns status, plan ID, assignment, quality metrics, usage, timings
and artifact paths. Full task products remain under the run directory and are
not inlined into the Agent context unless the Agent explicitly reads them.

## Local-only

`local_only: true` removes cloud candidates and disables failure escalation.
The planning response has `cloud_available: false`. The run refuses cloud
execution even if a local task fails.
