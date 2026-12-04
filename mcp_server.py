#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal MCP stdio server exposing capabilities / plan / run.

The protocol is newline-delimited JSON-RPC 2.0.  No log line is ever written
to stdout; diagnostics go to stderr so the MCP transport stays clean.
"""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lcr import __version__  # noqa: E402
from lcr.agent_api import capabilities, plan, run  # noqa: E402

SERVER_NAME = "local-cloud-runner"
INSTRUCTIONS = (
    "Use capabilities to inspect measured local-model ability. Use plan to get "
    "economy/fast/balanced plan IDs; planning never calls a paid model. Use run "
    "with a plan_id. If the user only asks to see plans, do not call run."
)

TOOLS = [
    {
        "name": "capabilities",
        "description": (
            "Inspect or explicitly update this machine's local-model capability record. "
            "action=show is read-only and never re-runs tests; action=discover discovers "
            "the configured local service; action=test runs the shared quick/context/dev suite."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["show", "discover", "test"], "default": "show"},
                "models": {"type": "array", "items": {"type": "string"}},
                "suite": {"type": "string", "enum": ["quick", "context", "dev", "full"], "default": "quick"},
                "structure_only": {"type": "boolean"},
                "detail": {"type": "boolean", "default": False, "description": "Include the full raw store; default returns a compact summary."},
                "config": {"type": "string"},
                "capabilities": {"type": "string"},
                "out": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "plan",
        "description": (
            "Build economy/fast/balanced plans with stable plan IDs. Accepts a manifest path "
            "or a structured tasks array. This tool never calls a paid model."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "manifest": {"type": "string"},
                "tasks": {"type": "array", "items": {"type": "object"}},
                "workdir": {"type": "string"},
                "batch_id": {"type": "string"},
                "extra_wait": {"type": ["string", "number"]},
                "economy_max_extra_wait": {"type": ["string", "number"]},
                "local_model": {"type": "string"},
                "local_only": {"type": "boolean", "default": False},
                "config": {"type": "string"},
                "capabilities": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "run",
        "description": (
            "Execute a previously planned plan ID. Reuses a completed run for the same plan ID; "
            "refuses to resend when a previous execution has an unconfirmed remote state."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan_id": {"type": "string"},
                "config": {"type": "string"},
                "capabilities": {"type": "string"},
                "local_model": {"type": "string"},
            },
            "required": ["plan_id"],
            "additionalProperties": False,
        },
    },
]


def _result(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id, code: int, message: str, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": err}


def _handle(message: dict):
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        return _result(request_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": INSTRUCTIONS,
        })
    if method in ("notifications/initialized", "notifications/cancelled", "notifications/roots/list_changed"):
        return None
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})
    if method == "resources/list":
        return _result(request_id, {"resources": []})
    if method == "resources/templates/list":
        return _result(request_id, {"resourceTemplates": []})
    if method == "prompts/list":
        return _result(request_id, {"prompts": []})
    if method == "logging/setLevel":
        return _result(request_id, {})
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            if name == "capabilities":
                payload = capabilities(arguments)
            elif name == "plan":
                payload = plan(arguments)
            elif name == "run":
                payload = run(arguments)
            else:
                raise ValueError(f"unknown tool {name}")
            return _result(request_id, {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "structuredContent": payload,
                "isError": False,
            })
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            payload = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            return _result(request_id, {
                "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                "isError": True,
            })
    if request_id is None:
        return None
    return _error(request_id, -32601, f"method not found: {method}")


def main() -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            print(f"invalid JSON from client: {line[:200]}", file=sys.stderr)
            continue
        messages = message if isinstance(message, list) else [message]
        responses = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            response = _handle(item)
            if response is not None:
                responses.append(response)
        if responses:
            sys.stdout.write(json.dumps(responses if isinstance(message, list) else responses[0], ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
