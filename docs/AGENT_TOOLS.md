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
`config_changed` or `capability_changed`. A configured but missing/corrupt
answer key returns `acceptance_config_error` before any executor is called. A previous execution with a persisted
`running` intent but no result returns `remote_state_unknown` and is not
automatically resent. Corrupt result/intent records return `result_corrupt` /
`intent_corrupt` and are preserved. A concurrent host process gets
`runner_busy` or the completed cached result; only one process can own the
execution lock. The Agent should inspect the run directory / host state before
deciding to submit a new plan.

`needs_review` is a successful delivery with unverified semantics (for example,
no answer key). It exits with code 3 and must not be treated as `success` by a
dependent task. Script tasks additionally require a zero process exit code;
`stdout`, `stderr` and the raw exit code are preserved as artifact paths and
fields, and a failed script blocks its dependent tasks. If a cloud request times out or the connection drops after the
request was sent, the task is `needs_review` with `remote_state_unknown` even
inside the same run; it is not retried or escalated, and unknown usage is not
turned into zero.

## Output policy

The tool returns status, plan ID, assignment, quality metrics, usage, timings,
artifact paths and `output_path` for each task. Full task products remain under
the run directory and are not inlined into the Agent context unless the Agent
explicitly reads them. For an unkeyed classification, `quality.accuracy` is
`null` and `semantic_verified` is `false`; structural fields such as ID
coverage, duplicates, extra IDs and legal labels are still present.

## Local-only

`local_only: true` removes cloud candidates and disables failure escalation.
The planning response has `cloud_available: false`. The run refuses cloud
execution even if a local task fails.
