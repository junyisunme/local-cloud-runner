"""Redacted, reproducible test-result export for another environment."""

from __future__ import annotations

import json
import os
import platform
import socket
from datetime import datetime
from pathlib import Path

from .capability import load_store
from .config import PROJECT_ROOT, load_config
from .doctor import doctor
from .services import cloud_service_id, local_service_id


def _redact(value, replacements: list[tuple[str, str]]):
    if isinstance(value, str):
        out = value
        for old, new in replacements:
            if old:
                out = out.replace(old, new)
        return out
    if isinstance(value, list):
        return [_redact(x, replacements) for x in value]
    if isinstance(value, dict):
        return {k: _redact(v, replacements) for k, v in value.items()}
    return value


def build_export(config: dict | None = None, run_result: dict | None = None) -> dict:
    config = config or load_config()
    store = load_store()
    home = str(Path.home())
    host = socket.gethostname()
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    replacements = [
        (str(PROJECT_ROOT), "<repo>"),
        (home, "<home>"),
        (host, "<host>"),
        (user, "<user>") if user else ("", ""),
    ]
    models = []
    for key, record in ((store or {}).get("models") or {}).items():
        models.append({
            "key": key,
            "model": record.get("name") or record.get("model"),
            "service_id": record.get("service_id"),
            "digest": record.get("digest"),
            "quantization": record.get("quantization"),
            "configured_num_ctx": record.get("configured_num_ctx"),
            "tests": record.get("tests"),
            "qualifications": record.get("qualifications"),
            "simulated": bool(record.get("simulated")),
        })
    payload = {
        "schema_version": "0.1",
        "generated_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "version": __import__("lcr").__version__,
        "os": {
            "platform": platform.platform(),
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "host": "<host>",
        "local_service": local_service_id(config),
        "cloud_service": cloud_service_id(config),
        "models": models,
        "config": {
            "local_provider": config.get("local", {}).get("provider"),
            "cloud_provider": config.get("cloud", {}).get("provider"),
            "default_balanced_extra_wait_seconds": (config.get("scheduler") or {}).get("default_balanced_extra_wait_seconds"),
            "cloud_concurrency": (config.get("scheduler") or {}).get("cloud_concurrency"),
            "local_concurrency": (config.get("scheduler") or {}).get("local_concurrency"),
            "cash_amount": (config.get("cost") or {}).get("cash_amount", "unknown"),
        },
        "doctor": doctor(config, model_call=False),
        "run": run_result,
        "outer_agent_usage": "unknown",
        "plugin_planning_cloud_calls": 0,
        "note": "Plugin planning makes 0 paid calls; this is not the outer Agent's full-session token usage. No API keys or material text are included.",
    }
    return _redact(payload, replacements)


def export_to(path: str | Path, config: dict | None = None, run_result: dict | None = None) -> Path:
    path = Path(path)
    payload = build_export(config, run_result)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
