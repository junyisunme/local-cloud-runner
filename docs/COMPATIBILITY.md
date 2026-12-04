# Compatibility and evidence

| Surface | Evidence | Result |
|---|---|---|
| DSH headless new session | `mcp__lcr__capabilities` called in a fresh process; natural-language plan/run | verified |
| DSH desktop current session | MCP tools discovered through the profile | verified; separate fresh desktop session not run |
| Ollama 0.40.20 | discovery, quick/context/dev, real local run | verified |
| llama.cpp OpenAI-compatible `/v1` | `/v1/models`, chat completions, quick suite | protocol verified; one endpoint; model identity/load/GPU unknown |
| DSH headless cloud | hybrid Batch C real run | verified on build machine |
| OpenAI-compatible cloud | adapter and error path | protocol only; no paid key configured |
| Generated-code semantic dev test | default static only; Docker backend supported | not verified on this machine (no isolation backend was configured) |
| Claude Code | none | pending; no binary |
| Codex | none | pending; no binary |
| Linux/macOS | none | pending; shared core only |

“Verified” means a real process/tool call on the build machine, not a mock.
“Protocol only” means the adapter was exercised against a compatible server but
the product-specific host or paid cloud was not available.
