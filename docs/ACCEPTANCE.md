# Sanitized acceptance summary

Build date: 2026-12-04. Hostname, home paths, raw sessions, user material and
credentials are omitted. Amounts are unknown; token counts are observable
usage, not money.

## Capability evidence (Ollama, one Windows machine)

| Model | Classification | Load / cold task / warm task | Rewrite | Log localization | Dev end-to-end |
|---|---|---|---|---|---|
| qwen3.5:4b | 12/12 | 2.09 / 4.74 / 2.51s | 0.571 fail | pass | 1/2 |
| qwen3.5:9b | 12/12 | 4.69 / 9.63 / 2.97s | 0.571 fail | pass | 1/1 |
| gemma4:12b | 12/12 | 6.20 / 13.51 / 9.10s | 1.000 pass | pass | 1/1 |

Current localization probe passed up to 6,009 input tokens for 4B/9B and 6,550
for gemma. This is **not** a guarantee for all tasks at that length. An 18,000
character level was rejected by Ollama HTTP 400 before evaluation.

Gemma `size_vram` was about 1.0GB from `/api/ps`; exact CPU/GPU split is
`unknown`, not inferred from a conflicting tool. Development evidence separates
format, structural, end-to-end and semantic pass; 4B's one format failure is not
counted as a code-logic failure. The dev columns above are **legacy
pre-isolation measurements**. The current default is static-only: generated code
is not executed without an explicit isolation backend, new dev records carry
`validation_policy=static-v1` with semantic `unknown`, and legacy records cannot
qualify a model as local main.

## Batch C product run (same new dev task + log)

| Metric | All-cloud sequential foreground | Cloud dev + local background log |
|---|---:|---:|
| Wall | 6.208s | 4.348s |
| Cloud calls | 2 | 1 |
| New input | 2,440 | 682 |
| Output | 452 | 431 |
| Cache read | 11,776 | 6,400 |
| Overlap | 0s | 4.277s |
| Quality | dev 3/3, log E-204 | dev 3/3, log E-204 |

The −1.86s / −72% new-input result is against **all-cloud sequential**, not
all-cloud concurrent. Two independent cloud sessions also produced different
`dev-task` usage; the report does not attribute all savings to the local log.

A real 9B all-local run of the same Batch C completed in 8.148s with 0 cloud
calls, dev 3/3, log E-204. It was slower than both cloud paths but used no cloud
quota.

## OpenAI-compatible local endpoint

A real llama.cpp OpenAI-compatible endpoint was discovered and exercised:
classification 12/12, log localization pass, rewrite 0.571 fail. The protocol
did not expose digest, load time, or GPU/CPU split; those remain unknown. The
classification output reached a 2048-token cap. This is one endpoint, not a
general product claim.

## Agent host

- DSH new headless sessions discovered `mcp__lcr__capabilities` and produced
  real tool calls; a natural-language plan-only request called `plan` and did not
  call `run`.
- A natural-language run-by-plan-ID called `run`, returned exit 0, local route,
  20/20 classification and 0 cloud calls.
- The same service produced a hybrid DSH cloud dev + local log run: 3.748s,
  1 cloud call, 2/2 success, overlap 0.493s.
- Claude Code, Codex, Linux and macOS were not available for host verification.

## Reproduction

```powershell
python -m unittest discover -s tests -v
python -m lcr doctor
python -m lcr capability report
python -m lcr run --manifest .\fixtures\local_only\manifest.json --mode balanced --local-only
```
