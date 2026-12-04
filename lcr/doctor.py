"""Layered diagnostics for the agent-facing service."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .capability import DEFAULT_STORE, load_store
from .config import PROJECT_ROOT, load_config
from .services import (
    cloud_available,
    cloud_service_id,
    local_endpoint_health,
    local_service_id,
    make_probe,
)

MCP_SERVER = PROJECT_ROOT / "mcp_server.py"


def _check(name: str, status: str, detail: str, fix: str = "") -> dict:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def _mcp_check() -> dict:
    if not MCP_SERVER.exists():
        return _check("mcp_server", "fail", f"missing {MCP_SERVER}", "restore mcp_server.py from the repo")
    try:
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(MCP_SERVER)],
            cwd=str(PROJECT_ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
        )
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "doctor", "version": "1"},
            }},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        init = json.loads(proc.stdout.readline())
        tools = json.loads(proc.stdout.readline())
        proc.terminate()
        names = [tool.get("name") for tool in tools.get("result", {}).get("tools", [])]
        if init.get("result", {}).get("serverInfo", {}).get("name") != "local-cloud-runner":
            return _check("mcp_server", "fail", "unexpected initialize response")
        if not {"capabilities", "plan", "run"}.issubset(set(names)):
            return _check("mcp_server", "fail", f"missing tools: {names}")
        return _check("mcp_server", "ok", f"stdio MCP server starts; tools={names}")
    except Exception as exc:  # noqa: BLE001
        return _check("mcp_server", "fail", f"{type(exc).__name__}: {exc}", "run python -X utf8 mcp_server.py manually")


def doctor(config: dict | None = None, model_call: bool = False) -> dict:
    config = config or load_config()
    checks = []
    checks.append(_check("python", "ok", sys.version.split()[0]))
    checks.append(_check("project_root", "ok", str(PROJECT_ROOT)))
    checks.append(_mcp_check())

    local_ok, local_detail = local_endpoint_health(config)
    checks.append(_check("local_endpoint", "ok" if local_ok else "fail", local_detail,
                         "start Ollama or set local.openai.base_url"))
    store = load_store(DEFAULT_STORE)
    if store is None:
        checks.append(_check("capability_record", "warn", "no capability record",
                             "run `lcr capability discover` then `lcr capability test`"))
    else:
        service = local_service_id(config)
        matching = [r for r in (store.get("models") or {}).values()
                    if str(r.get("service_id") or "").startswith(service.split(":http")[0])]
        checks.append(_check(
            "capability_record", "ok" if matching else "warn",
            f"{len(matching)} model record(s) for {service}",
            "run `lcr capability test --models <model>`",
        ))

    if model_call and local_ok:
        try:
            model = config["local"]["default_model"]
            probe = make_probe(config, model)
            result = probe.chat("Reply with exactly: OK", num_predict=8, timeout=120)
            if result.get("error"):
                checks.append(_check("local_model_call", "fail", result["error"], "check the local model ID and service"))
            elif not result.get("content", "").strip():
                checks.append(_check("local_model_call", "fail", "empty response", "check the local model"))
            else:
                checks.append(_check("local_model_call", "ok", f"{model}: {result['wall_seconds']}s"))
        except Exception as exc:  # noqa: BLE001
            checks.append(_check("local_model_call", "fail", f"{type(exc).__name__}: {exc}"))
    else:
        checks.append(_check("local_model_call", "skipped", "not requested (use --model-call)"))

    cloud_ok, cloud_reason = cloud_available(config)
    checks.append(_check(
        "cloud_executor", "ok" if cloud_ok else "warn",
        f"{cloud_service_id(config)}: {cloud_reason}",
        "configure DSH headless or cloud.openai; pure-local runs do not need this",
    ))
    try:
        probe = PROJECT_ROOT / "state" / ".doctor-write-test"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(_check("state_writable", "ok", str(probe.parent)))
    except Exception as exc:  # noqa: BLE001
        checks.append(_check("state_writable", "fail", str(exc), "fix permissions or set LCR_STATE_DIR"))
    states = [c["status"] for c in checks]
    overall = "fail" if "fail" in states else ("warn" if "warn" in states else "ok")
    return {
        "status": overall,
        "version": __import__("lcr").__version__,
        "os": platform_text(),
        "local_service": local_service_id(config),
        "cloud_service": cloud_service_id(config),
        "checks": checks,
    }


def platform_text() -> str:
    import platform
    return f"{platform.system()} {platform.release()} ({platform.machine()})"
