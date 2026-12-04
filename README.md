# local-cloud-runner

An Agent-facing local + cloud task router. It measures what a local model can
actually do on this machine, then returns `economy` / `fast` / `balanced` plans
and executes one plan. The first goal is reducing cloud tokens without dropping
below the delivery requirement; speed is second.

This repository is a public beta candidate. It is **not** a model downloader,
leaderboard, web UI, or free-text task decomposer.

## What a first-time Agent should do

1. Read this README and `docs/AGENT_TOOLS.md`.
2. Install Python 3.10+ and make sure a local inference service is running
   (Ollama by default; any OpenAI-compatible `/v1` service is also supported).
3. Run `python -m lcr doctor --model-call`.
4. Run `python -m lcr capability discover` and then
   `python -m lcr capability test --models <your-model>`.
5. Use the local-only fixture to prove the whole path without a cloud key:

```powershell
python -m lcr run --manifest .\fixtures\local_only\manifest.json `
  --mode balanced --local-only --out .\runs\first-local
```

Success means: exit code `0`, `result.public.json` says `success`, and
`result.json` contains a full `attempt_01/output.txt` with independent
acceptance. It does **not** mean the model said “done”.

## Install

```powershell
git clone https://github.com/junyisunme/local-cloud-runner.git local-cloud-runner
Set-Location .\local-cloud-runner
$env:PYTHONUTF8 = "1"
python -m pip install -e .
python -m unittest discover -s tests -v
python -m lcr doctor
```

No model is downloaded. Use models already installed in your local service.

## Pure-local first test

```powershell
# 1. Discover the configured service and models. No model call.
python -m lcr capability discover

# 2. Explicitly measure the chosen model.
python -m lcr capability test --models qwen3.5:4b --context --dev

# 3. Inspect the user-readable report / structured record.
python -m lcr capability report
python -m lcr capability show

# 4. Plan and execute a one-task local batch.
python -m lcr plan --manifest .\fixtures\local_only\manifest.json --local-only
python -m lcr run  --manifest .\fixtures\local_only\manifest.json `
  --mode balanced --local-only --out .\runs\first-local
```

`--dev` is **static-only by default**: it checks format/structure and records
`semantic_verified=false`. To execute generated code, configure an explicit
isolation backend (`isolation.backend=docker` plus an image); an ordinary temp
directory and subprocess is not treated as isolation. Without a backend,
semantic pass is `unknown` and the model is not granted local-main
qualification.

The local-only path disables cloud routing **and** failure escalation. It does
not need a cloud key. If the local endpoint is unavailable, the run returns a
specific `local_endpoint_unavailable` status instead of forwarding material.

Outputs:

- `runs/<name>/result.public.json` — status, exit code, routes, quality, usage,
  artifact paths; safe for an Agent to read.
- `runs/<name>/result.json` — full attempts and validation.
- `runs/<name>/tasks/<task>/attempt_01/output.txt` — first output.

## Configure a local service

### Ollama (default)

```json
{
  "local": {
    "provider": "ollama",
    "endpoint": "http://127.0.0.1:11434/api/chat",
    "default_model": "qwen3.5:4b"
  }
}
```

`capability discover` reads `/api/tags`, `/api/show`, and `/api/ps`. Digest,
quantization, configured/runtime context and `size_vram` are recorded when the
service exposes them.

### OpenAI-compatible local service

LM Studio, llama.cpp server, vLLM and similar:

```json
{
  "local": {
    "provider": "openai",
    "default_model": "your-model-id",
    "openai": {
      "base_url": "http://127.0.0.1:1234/v1",
      "model": "your-model-id",
      "api_key_env": "LCR_LOCAL_API_KEY",
      "num_ctx": 8192,
      "num_predict": 2048,
      "extra_body": {}
    }
  }
}
```

`GET /v1/models` is used when available; otherwise set `openai.model` manually.
The protocol does not expose model load time or GPU/CPU split, so those fields
stay `unknown`. Same-named models on different services are stored under
different service IDs and are not mixed.

## Configure cloud

The default is the **existing DSH headless account path**. Set
`DSH_NODE_EXECUTABLE` and `DSH_INSTALL_DIR`, or fill `cloud.exe` /
`cloud.dsh_bin`; the overlay is in `dsh/cloud_overlay.yml`.

Alternative cloud OpenAI-compatible API:

```json
{
  "cloud": {
    "provider": "openai",
    "openai": {
      "base_url": "https://your-provider.example/v1",
      "model": "your-cloud-model",
      "api_key_env": "LCR_CLOUD_API_KEY"
    }
  }
}
```

Credentials come only from environment variables or private config. They are
not included in `state/`, `runs/`, `reports/`, the exported test result, or the
source archive.

Without cloud configuration, pure-local plans still work; cloud routes are
marked unavailable. A user-requested local-only plan never forwards material to
cloud on failure.

## Agent tools (MCP)

The same MCP server is used by DSH, Claude Code and Codex:

- `capabilities` — `action=show` reads the record; `discover` discovers the
  service; `test` explicitly runs quick/context/dev probes. `show` never
  re-runs tests. A compact summary is returned by default; `detail=true` returns
  the raw record.
- `plan` — accepts a manifest path or a structured `tasks` array, returns three
  plans with stable plan IDs, assignments, estimated batch wall time, estimated
  cloud usage, evidence and unverified items. It never calls a paid model.
- `run` — executes one plan ID, reuses a persisted completed run, and returns
  `material_changed` / `plan_stale` / `runner_busy` / `result_corrupt` /
  `intent_corrupt` / `acceptance_config_error` / `remote_state_unknown` instead
  of blindly resending.
  Artifacts and `output_path` stay in the run directory. A cloud timeout or
  dropped response is reported as `needs_review` with `remote_state_unknown`.

### DSH

```powershell
python .\scripts\install_dsh_bundle.py
```

Then install the generated directory (`state/dsh-mcp-bundle` by default) through
DSH **Plugins > Add plugin** (or `plugin_manager install_bundle` where available),
start a **new DSH session**, and ask it to call
`mcp__lcr__capabilities` / `mcp__lcr__plan` / `mcp__lcr__run`.

### Claude Code (not installed here; registration example)

```powershell
claude mcp add local-cloud-runner -- python -X utf8 <ABSOLUTE_REPO>\mcp_server.py
```

### Codex (not installed here; registration example)

`~/.codex/config.toml`:

```toml
[mcp_servers.local-cloud-runner]
command = "python"
args = ["-X", "utf8", "<ABSOLUTE_REPO>/mcp_server.py"]
cwd = "<ABSOLUTE_REPO>"
```

Claude Code and Codex were **not present on the build machine**, so their
registration is protocol-compatible but not host-verified there. They do not
need DSH installed for local work.

## Compatibility matrix

| Host / service | Status on build machine | Notes |
|---|---|---|
| DSH new session (headless) | **verified** | A fresh headless process discovered `mcp__lcr__capabilities` and produced real tool calls; a natural-language plan-only request called only `plan`. |
| DSH desktop current session | **verified** | MCP tools appeared through the profile's MCP client; the desktop process was not restarted for a separate fresh-session test. |
| Ollama | **verified** | Discovery, quick test, context probe, dev test, plan and real local run. |
| llama.cpp OpenAI-compatible `/v1` | **protocol + one real endpoint verified** | Discovery/classification/log localization passed; rewrite failed; model identity and load/GPU split unknown; 2048-token cap reached on classification. |
| LM Studio | **pending** | Same OpenAI-compatible adapter; no LM Studio on build machine. |
| DSH headless cloud account | **verified** | Existing account route used for a hybrid Batch C run. |
| OpenAI-compatible cloud API | **protocol only** | Adapter implemented; no separate paid key was configured, so not live-verified. |
| Claude Code | **pending** | Not installed; registration example only. |
| Codex | **pending** | Not installed; registration example only. |
| Linux / macOS | **pending** | Shared probe/scoring/planning core; device discovery and runtime backend not verified on those platforms. |

## Metrics and honesty rules

- Model load time, cold full-task time, and warm full-task time are separate
  fields (`load_seconds`, `cold_wall_seconds`, `warm_seconds`). For example,
  Gemma's `6.204s` is load time; `13.507s` is the cold classification task and
  `9.104s` is warm.
- `size_vram` is kept as raw `/api/ps` evidence. Exact CPU/GPU allocation is
  `unknown` when tools disagree; the report does not turn an inference into a
  verified split.
- `6,009` / `6,550` are the max inputs that passed the **current localization
  probe**, not a guarantee that every task is reliable at that length.
- Development evidence separates format pass, structural pass, end-to-end
  delivery, and semantic pass among attempts that actually entered independent
  tests. A format failure is not counted as a verified code-logic error.
- **Generated-code execution is static-only by default.** A normal temporary
  directory plus a normal subprocess is not called isolation. Semantic dev
  tests run only when `isolation.backend=docker` and an image are configured;
  otherwise the result is structure-only, stored as `validation_policy:
  static-v1`, and is not used to grant `main_dev` qualification. Legacy records
  without a policy are shown as legacy, not as new-policy passes.
- Work without an answer key can still be delivered. It is marked
  `needs_review`; structural checks are reported separately and semantic
  accuracy stays `unknown` (never `1.0`). A configured but missing/corrupt key
  is a config error and no executor is called. See
  [`docs/NO_ANSWER_EXAMPLE.md`](docs/NO_ANSWER_EXAMPLE.md) for a real 20-item
  unkeyed run with one local call and zero cloud calls.
- `run` uses an atomic per-plan execution lock. Two host processes cannot both
  call an executor for the same plan. A second process gets the saved result or
  an explicit `runner_busy` / `remote_state_unknown`; corrupt result/intent
  records are preserved and stop resubmission.
- OpenAI-compatible usage is normalized: `prompt_tokens` is a total that
  includes cache hits. A usage of 1000 prompt / 800 cached / 50 output is
  reported as 200 new input, 800 cache read, 50 output; the raw usage is kept.
- A cloud timeout or dropped response stops retries for that run and marks the
  task `needs_review` / `remote_state_unknown`; known usage from completed
  tasks is retained and unknown usage stays unknown.
- The Batch C “faster” comparison is against **all-cloud sequential**, not
  all-cloud concurrent. Subscription cash amount is always `unknown`; no price
  is invented.
- `outer_agent_usage` is `unknown` in exports. The plugin’s planning cloud
  calls being `0` is not the whole user-session token use.

## Doctor and redacted export

```powershell
python -m lcr doctor
python -m lcr doctor --model-call
python -m lcr export --out .\reports\test-result.json
```

`doctor` reports each layer: Python, project, MCP server startup, local endpoint,
capability record, optional local model call, cloud executor, state writability.

## Repository boundary

Only source, config templates, sanitized fixtures, bank/probes, tests and docs
are published. `runs/`, `state/`, `reports/`, local absolute paths, credentials,
raw sessions and user material are excluded. Build a portable source archive
with:

```powershell
python .\scripts\build_release.py
```

The archive contains `VERSION`, `SOURCE_COMMIT`, `RELEASE_MANIFEST.json` and the
tracked source tree; it can be traced to the review commit.

## License

**No license has been selected.** See `LICENSE-NOT-SELECTED.md`. The copyright
holder must choose a license before redistribution or production use. No
third-party source is vendored.
