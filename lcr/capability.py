"""Machine/model discovery and the persistent capability record.

This module only observes.  Any field it cannot verify is stored as
``"unknown"`` / null and is labelled as such in the report.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from .config import PROJECT_ROOT
from .services import local_provider, local_service_id

DEFAULT_STORE = PROJECT_ROOT / "state" / "capabilities.json"
SCHEMA_VERSION = "0.2"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _http_json(url: str, payload: dict | None = None, timeout: float = 30.0):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _ollama_version(endpoint: str) -> str:
    base = endpoint.rsplit("/api/", 1)[0]
    try:
        return str(_http_json(base + "/api/version", timeout=5).get("version") or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


def _cpu_name() -> str:
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"],
                capture_output=True, timeout=10, text=True,
            )
            name = (proc.stdout or "").strip()
            if name:
                return name
        except Exception:  # noqa: BLE001
            pass
    return platform.processor() or platform.machine() or "unknown"


def _gpu_info() -> dict:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"available": False, "source": "nvidia-smi not found", "devices": []}
    try:
        proc = subprocess.run(
            [smi, "--query-gpu=name,memory.total,memory.used,driver_version", "--format=csv,noheader"],
            capture_output=True, timeout=10, text=True,
        )
        devices = []
        for line in (proc.stdout or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 4:
                devices.append({
                    "name": parts[0],
                    "memory_total": parts[1],
                    "memory_used": parts[2],
                    "driver": parts[3],
                })
        return {"available": bool(devices), "source": "nvidia-smi", "devices": devices}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "source": f"nvidia-smi error: {exc}", "devices": []}


def _context_length(model_info: dict) -> int | None:
    values = []
    for key, value in (model_info or {}).items():
        if "context_length" in str(key) and isinstance(value, (int, float)):
            values.append(int(value))
    return max(values) if values else None


def _parameter_count(model_info: dict) -> int | None:
    for key, value in (model_info or {}).items():
        if "parameter_count" in str(key) and isinstance(value, (int, float)):
            return int(value)
    return None


def discover_machine(config: dict) -> dict:
    endpoint = config["local"]["endpoint"]
    base = endpoint.rsplit("/api/", 1)[0]
    provider = local_provider(config)
    if provider == "openai":
        openai_cfg = config.get("local", {}).get("openai") or {}
        ollama = {
            "version": "unknown (OpenAI-compatible local service)",
            "endpoint": str(openai_cfg.get("base_url") or "unconfigured"),
            "source": "configured OpenAI-compatible base_url",
        }
    else:
        ollama = {
            "version": _ollama_version(endpoint),
            "endpoint": endpoint,
            "source": "GET /api/version",
        }
    machine = {
        "os": {
            "platform": platform.platform(),
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        },
        "cpu": {
            "name": _cpu_name(),
            "logical_cores": os.cpu_count(),
            "source": "Get-CimInstance Win32_Processor" if os.name == "nt" else "platform.processor",
        },
        "gpu": _gpu_info(),
        "ollama": ollama,
        "local_service": {
            "provider": provider,
            "service_id": local_service_id(config),
        },
        "backend": {
            "provider": provider,
            "gpu_visible": bool(_gpu_info().get("available")),
            "verifiable_runtime": (
                "unknown until a model is loaded; /api/ps processor is recorded after probes"
                if provider == "ollama"
                else "unknown: OpenAI-compatible protocol does not expose runtime backend"
            ),
        },
        "discovered_at": now_iso(),
        "hostname": socket.gethostname(),
    }
    return machine


def _show_model(base: str, name: str) -> dict:
    try:
        return _http_json(base + "/api/show", {"model": name}, timeout=60)
    except Exception as exc:  # noqa: BLE001
        return {"_error": str(exc)}


def _discover_openai_models(config: dict) -> list[dict]:
    section = config["local"].get("openai") or {}
    base = str(section.get("base_url") or "").rstrip("/")
    if not base:
        return [{"name": "unknown", "error": "local OpenAI-compatible base_url is not configured"}]
    headers = {}
    if section.get("api_key"):
        headers["Authorization"] = f"Bearer {section['api_key']}"
    elif section.get("api_key_env") and os.environ.get(section["api_key_env"]):
        headers["Authorization"] = f"Bearer {os.environ[section['api_key_env']]}"
    names: list[str] = []
    discovery_error = None
    try:
        req = urllib.request.Request(base + "/models", headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        names = [str(item.get("id")) for item in (payload.get("data") or []) if item.get("id")]
    except Exception as exc:  # noqa: BLE001
        discovery_error = f"{type(exc).__name__}: {exc}"
    configured = str(section.get("model") or "")
    if not names and configured:
        names = [configured]
    if not names:
        return [{"name": "unknown", "error": f"cannot list OpenAI-compatible models: {discovery_error or 'empty list'}"}]
    service_id = local_service_id(config)
    return [{
        "name": name,
        "service_id": service_id,
        "digest": "unknown",
        "size_bytes": "unknown",
        "modified_at": "unknown",
        "format": "unknown",
        "family": "unknown",
        "families": [],
        "parameter_size": "unknown",
        "parameter_count": "unknown",
        "quantization": "unknown",
        "declared_max_context": "unknown",
        "configured_num_ctx": int(section.get("num_ctx", 8192)),
        "runner_think_setting": False,
        "model_capabilities": [],
        "show_error": discovery_error,
        "runtime": {
            "loaded": "unknown",
            "context": "unknown",
            "processor": "unknown",
            "backend": "unknown",
            "size_vram": "unknown",
            "source": "OpenAI-compatible /models; runtime not exposed",
        },
        "identity_source": "GET /v1/models (or configured model)",
    } for name in names]


def discover_models(config: dict) -> list[dict]:
    if local_provider(config) == "openai":
        return _discover_openai_models(config)
    endpoint = config["local"]["endpoint"]
    base = endpoint.rsplit("/api/", 1)[0]
    service_id = local_service_id(config)
    try:
        tags = _http_json(base + "/api/tags", timeout=10).get("models") or []
    except Exception as exc:  # noqa: BLE001
        return [{"name": "unknown", "error": f"cannot list Ollama models: {exc}"}]
    ps_contexts: dict[str, dict] = {}
    try:
        ps = _http_json(base + "/api/ps", timeout=10).get("models") or []
        for item in ps:
            ps_contexts[str(item.get("name") or item.get("model"))] = item
    except Exception:  # noqa: BLE001
        pass
    records = []
    for tag in tags:
        name = str(tag.get("name") or tag.get("model") or "")
        if not name:
            continue
        show = _show_model(base, name)
        details = dict(tag.get("details") or show.get("details") or {})
        model_info = show.get("model_info") or {}
        cfg = (config["local"].get("models") or {}).get(name) or {}
        configured_ctx = cfg.get("num_ctx")
        if configured_ctx is None:
            configured_ctx = config["local"].get("num_ctx")
        if configured_ctx is None:
            configured_ctx = 8192
        ps_info = ps_contexts.get(name) or {}
        size_vram = ps_info.get("size_vram") or 0
        runtime_backend = "GPU" if size_vram and int(size_vram) > 0 else ("CPU/unknown" if ps_info else "unknown")
        records.append({
            "name": name,
            "service_id": service_id,
            "digest": str(tag.get("digest") or "unknown"),
            "size_bytes": tag.get("size"),
            "modified_at": tag.get("modified_at"),
            "format": details.get("format") or "unknown",
            "family": details.get("family") or "unknown",
            "families": details.get("families") or [],
            "parameter_size": details.get("parameter_size") or "unknown",
            "parameter_count": _parameter_count(model_info),
            "quantization": details.get("quantization_level") or "unknown",
            "declared_max_context": _context_length(model_info) or "unknown",
            "configured_num_ctx": int(configured_ctx),
            "runner_think_setting": False,
            "model_capabilities": show.get("capabilities") or [],
            "show_error": show.get("_error"),
            "runtime": {
                "loaded": bool(ps_info),
                "context": ps_info.get("context_length") or ps_info.get("context") or "unknown",
                "processor": ps_info.get("processor") or ("GPU VRAM allocated" if runtime_backend == "GPU" else "unknown"),
                "backend": runtime_backend,
                "size_vram": ps_info.get("size_vram") or "unknown",
                "source": "GET /api/ps" if ps_info else "not loaded at discovery",
            },
            "identity_source": "GET /api/tags + POST /api/show",
        })
    return records


def new_store(config: dict) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_iso(),
        "source": "local-cloud-runner capability discovery",
        "machine": discover_machine(config),
        "models": {},
        "notes": [
            "unknown means the value was not verifiable with the current local tooling",
            "declared_max_context is a model metadata field, not a reliable working range",
            "runtime context/processor is recorded from Ollama /api/ps only after a model is loaded",
        ],
    }


def _merge_model(store: dict, discovered: dict) -> dict:
    name = discovered["name"]
    service_id = str(discovered.get("service_id") or "ollama-local")
    key = name
    if service_id and not service_id.startswith("ollama-local"):
        key = f"{service_id}::{name}"
    elif service_id.startswith("ollama-local") and name not in store.setdefault("models", {}):
        # Keep the v0.2 key for the existing Ollama service so old records
        # remain readable; bind it with service metadata.
        key = name
    existing = store.setdefault("models", {}).get(key) or {}
    identity_keys = (
        "name", "model", "service_id", "digest", "size_bytes", "modified_at", "format", "family", "families",
        "parameter_size", "parameter_count", "quantization", "declared_max_context",
        "configured_num_ctx", "runner_think_setting", "model_capabilities", "show_error",
        "runtime", "identity_source",
    )
    for field in identity_keys:
        if field in discovered:
            existing[field] = discovered[field]
    existing["name"] = name
    existing["model"] = name
    existing["service_id"] = service_id
    existing.setdefault("tests", {})
    existing.setdefault("qualifications", {})
    existing.setdefault("source", "discovered")
    store["models"][key] = existing
    return existing


def save_store(store: dict, path: str | Path | None = None) -> Path:
    path = Path(path) if path else DEFAULT_STORE
    path.parent.mkdir(parents=True, exist_ok=True)
    store["generated_at"] = now_iso()
    path.write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def load_store(path: str | Path | None = None) -> dict | None:
    path = Path(path) if path else DEFAULT_STORE
    if not path.exists():
        return None
    try:
        store = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    # v0.2 records predate service binding: bind them to the local Ollama
    # service explicitly rather than letting same-named models collide.
    for key, record in (store.get("models") or {}).items():
        if not record.get("service_id"):
            record["service_id"] = "ollama-local"
        record.setdefault("name", key.split("::")[-1])
        record.setdefault("model", key.split("::")[-1])
    return store


def discover_and_save(config: dict, path: str | Path | None = None) -> tuple[dict, Path]:
    store = load_store(path) or new_store(config)
    store["machine"] = discover_machine(config)
    for model in discover_models(config):
        if model.get("name") == "unknown":
            store.setdefault("discovery_errors", []).append(model.get("error"))
            continue
        _merge_model(store, model)
    out = save_store(store, path)
    return store, out


def _matches_service(record: dict, service_id: str | None) -> bool:
    if not service_id:
        return True
    actual = str(record.get("service_id") or "ollama-local")
    if actual == service_id:
        return True
    return actual.startswith("ollama-local") and service_id.startswith("ollama-local")


def model_record(store: dict | None, model: str, service_id: str | None = None) -> dict | None:
    if not store:
        return None
    models = store.get("models") or {}
    exact = models.get(f"{service_id}::{model}") if service_id else None
    if exact is not None:
        return exact
    direct = models.get(model)
    if direct is not None and _matches_service(direct, service_id):
        return direct
    for record in models.values():
        if str(record.get("name") or record.get("model") or "") == model and _matches_service(record, service_id):
            return record
    return None


def metric(store: dict | None, model: str, test: str, service_id: str | None = None) -> dict | None:
    record = model_record(store, model, service_id)
    if not record:
        return None
    return (record.get("tests") or {}).get(test)


def update_test(store: dict, model: str, test: str, data: dict, service_id: str | None = None) -> dict:
    record = model_record(store, model, service_id)
    if not record:
        key = f"{service_id}::{model}" if service_id and not service_id.startswith("ollama-local") else model
        record = {"name": model, "model": model, "service_id": service_id or "ollama-local", "tests": {}, "qualifications": {}}
        store.setdefault("models", {})[key] = record
    record.setdefault("tests", {})[test] = data
    _recompute_qualifications(record)
    return record


def _recompute_qualifications(record: dict) -> None:
    tests = record.get("tests") or {}
    q = record.setdefault("qualifications", {})
    cls = tests.get("classification") or {}
    rew = tests.get("rewrite") or {}
    log = tests.get("log_localization") or {}
    ctx = tests.get("context") or {}
    dev = tests.get("dev_edit") or {}
    q["classification"] = bool(cls.get("accuracy") is not None and cls.get("accuracy") >= 0.95)
    q["rewrite"] = bool(rew.get("score") is not None and rew.get("score") >= 0.95)
    q["log_localization"] = bool(log.get("correct") is True)
    q["parallel_background"] = bool(q["classification"] or q["log_localization"] or q["rewrite"])
    q["long_context_input_tokens"] = ctx.get("probe_passed_max_input_tokens", ctx.get("reliable_max_input_tokens", "unknown"))
    q["probe_passed_max_input_tokens"] = q["long_context_input_tokens"]
    semantic_rate = dev.get("semantic_pass_rate")
    end_to_end_rate = dev.get("end_to_end_pass_rate")
    policy = dev.get("validation_policy")
    q["dev_edit_validation_policy"] = policy or "legacy"
    q["dev_edit_legacy"] = not bool(policy)
    q["dev_edit_format"] = bool(dev.get("format_pass_rate") == 1.0)
    q["dev_edit_semantic"] = bool(policy == "isolated-v1" and semantic_rate == 1.0)
    q["dev_edit_semantic_pass_rate"] = semantic_rate
    q["dev_edit_end_to_end"] = bool(policy == "isolated-v1" and end_to_end_rate == 1.0)
    q["dev_edit_end_to_end_pass_rate"] = end_to_end_rate
    q["dev_edit_structural"] = bool(dev.get("structural_pass_rate", 1.0 if dev.get("structural_pass") else 0.0) == 1.0)
    q["main_dev"] = bool(q["dev_edit_end_to_end"])
    q["simulated"] = bool(record.get("simulated", False))
    if q["main_dev"]:
        q["role"] = "candidate local main for verified dev edits"
    elif q["classification"] or q["log_localization"]:
        q["role"] = "candidate local worker / background task"
    else:
        q["role"] = "not yet qualified by measured tests"


def capabilities_for_planner(store: dict | None, model: str, service_id: str | None = None) -> dict | None:
    """Compact view used by estimation/planner."""
    if not store:
        return None
    record = model_record(store, model, service_id)
    if not record:
        return None
    return {
        "model": model,
        "service_id": record.get("service_id"),
        "digest": record.get("digest"),
        "configured_num_ctx": record.get("configured_num_ctx"),
        "runtime": record.get("runtime"),
        "tests": record.get("tests") or {},
        "qualifications": record.get("qualifications") or {},
        "simulated": bool(record.get("simulated", False)),
    }


def add_simulated_profile(store: dict, model: str = "sim-32b") -> dict:
    """Create a clearly-labelled simulated profile for planning tests only."""
    record = {
        "name": model,
        "digest": "SIMULATED-NOT-A-REAL-MODEL",
        "quantization": "simulated",
        "declared_max_context": 32768,
        "configured_num_ctx": 32768,
        "runner_think_setting": False,
        "runtime": {"loaded": False, "processor": "simulated", "context": 32768, "source": "simulation"},
        "simulated": True,
        "source": "planning-logic simulation; NOT a real model result",
        "tests": {},
        "qualifications": {},
    }
    store.setdefault("models", {})[model] = record
    update_test(store, model, "classification", {
        "samples": 12, "correct": 12, "accuracy": 1.0, "cold_start_seconds": 0.5,
        "warm_seconds": 1.0, "source": "SIMULATED profile", "measured_at": now_iso(), "calibrated": True,
    })
    update_test(store, model, "rewrite", {
        "score": 1.0, "passed": True, "seconds": 3.0, "samples": 1,
        "source": "SIMULATED profile", "measured_at": now_iso(), "calibrated": True,
    })
    update_test(store, model, "log_localization", {
        "correct": True, "seconds": 2.0, "samples": 1, "cold_start_seconds": 0.5,
        "source": "SIMULATED profile", "measured_at": now_iso(), "calibrated": True,
    })
    update_test(store, model, "context", {
        "tested_max_input_tokens": 32768, "reliable_max_input_tokens": 32768, "samples": 1,
        "source": "SIMULATED profile", "measured_at": now_iso(),
    })
    update_test(store, model, "dev_edit", {
        "tested": True, "format_pass": True, "format_pass_rate": 1.0,
        "structural_pass": True, "structural_pass_rate": 1.0,
        "semantic_pass": True, "semantic_pass_rate": 1.0,
        "end_to_end": True, "end_to_end_pass_rate": 1.0,
        "validation_policy": "isolated-v1", "semantic_verified": True,
        "seconds": 8.0, "samples": 1, "cold_start_seconds": 0.5,
        "source": "SIMULATED profile", "measured_at": now_iso(), "calibrated": True,
    })
    record["simulated"] = True
    _recompute_qualifications(record)
    return record
