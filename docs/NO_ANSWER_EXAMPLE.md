# Unkeyed 20-item classification: real public result

Input: `fixtures/no_answer/materials/items.json`  
Manifest: `fixtures/no_answer/manifest.json`  
Route: MCP `plan` → `run`; balanced; local qwen3.5:4b  
Cloud: unavailable in the test config (`cloud OpenAI-compatible base_url/model is
not configured`), so this acceptance cannot escalate to cloud.  
Answer key: **none provided**.

## Public result (sanitized)

```json
{
  "status": "needs_review",
  "exit_code": 3,
  "plan_id": "plan-0fc17225ba85fa71",
  "wall_seconds": 4.214,
  "cloud_calls": 0,
  "local_usage": {"new_input": 620, "output": 204, "cache_read": 616, "usage_complete": true},
  "cloud_usage": {"new_input": 0, "output": 0, "cache_read": 0, "usage_complete": true},
  "status_counts": {"success": 0, "needs_review": 1, "failed": 0, "blocked": 0},
  "remote_state_unknown": false,
  "tasks": [{
    "id": "classify-20",
    "status": "needs_review",
    "planned_route": "local",
    "final_route": "local",
    "quality": {
      "required_ids": 20,
      "delivered_unique_ids": 20,
      "id_completeness": 1.0,
      "id_complete": true,
      "labels_legal": true,
      "missing_ids": [],
      "extra_ids": [],
      "duplicate_ids": [],
      "illegal_labels": {},
      "malformed_entries": [],
      "structural_pass": true,
      "semantic_verified": false,
      "correct": null,
      "accuracy": null,
      "min_accuracy": 1.0,
      "wrong_labels": {}
    },
    "cloud_calls": 0,
    "local_usage": {"new_input": 620, "output": 204, "cache_read": 616, "usage_complete": true},
    "remote_state_unknown": false,
    "errors": [],
    "output_path": "<repo>/state/runs/plan-0fc17225ba85fa71/tasks/classify-20/attempt_01/output.txt"
  }]
}
```

The task used **one local call and zero cloud calls**. It was not retried or
escalated merely because no answer key existed. `accuracy` is `null`, not
`1.0`; `semantic_verified` is `false`. A config with cloud available and
escalation enabled is covered by
`test_missing_semantic_key_does_not_retry_or_escalate`, which asserts zero cloud
calls for the same condition.

## Delivered 20 records

```json
[
  {"id": "N01", "label": "提取"},
  {"id": "N02", "label": "提取"},
  {"id": "N03", "label": "提取"},
  {"id": "N04", "label": "提取"},
  {"id": "N05", "label": "分类"},
  {"id": "N06", "label": "分类"},
  {"id": "N07", "label": "分类"},
  {"id": "N08", "label": "分类"},
  {"id": "N09", "label": "翻译"},
  {"id": "N10", "label": "翻译"},
  {"id": "N11", "label": "翻译"},
  {"id": "N12", "label": "翻译"},
  {"id": "N13", "label": "摘要"},
  {"id": "N14", "label": "摘要"},
  {"id": "N15", "label": "摘要"},
  {"id": "N16", "label": "摘要"},
  {"id": "N17", "label": "计算"},
  {"id": "N18", "label": "计算"},
  {"id": "N19", "label": "计算"},
  {"id": "N20", "label": "计算"}
]
```

The upper Agent can read `output_path` directly. Structural checks show complete
ID coverage, no duplicates, no extra IDs and legal labels. Semantic correctness
is **unverified** because the user supplied no answer key.

