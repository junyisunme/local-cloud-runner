"""Agent-facing service layer shared by the MCP server and CLI helpers."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .acceptance import acceptance_preflight
from .capability import (
    DEFAULT_STORE,
    discover_and_save,
    load_store,
    new_store,
    save_store,
)
from .config import PROJECT_ROOT, load_config
from .executors import ScriptExecutor
from .manifest import load_manifest
from .plan_store import (
    acquire_run_lock,
    capability_fingerprint,
    config_fingerprint,
    load_plan,
    material_fingerprint,
    persist_bundle,
    read_intent,
    read_intent_error,
    read_run,
    read_run_error,
    release_run_lock,
    run_paths,
    validate_plan,
    write_intent,
    write_run_result,
)
from .planner import build_plan_bundle
from .probes import run_all
from .scheduler import Scheduler
from .services import (
    cloud_available,
    cloud_service_id,
    local_endpoint_health,
    local_service_id,
    make_cloud_executor,
    make_local_executor,
)
from .timeutil import parse_duration

_NO_SECRET = ("api_key", "authorization", "token", "password", "secret")


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _capability_summary(store: dict | None) -> dict:
    if not store:
        return {"available": False, "store": None, "models": []}
    models = []
    for key, record in sorted((store.get("models") or {}).items()):
        tests = record.get("tests") or {}
        cls = tests.get("classification") or {}
        rew = tests.get("rewrite") or {}
        log = tests.get("log_localization") or {}
        ctx = tests.get("context") or {}
        dev = tests.get("dev_edit") or {}
        models.append({
            "key": key,
            "model": record.get("name") or record.get("model"),
            "service_id": record.get("service_id", "unknown"),
            "digest": record.get("digest", "unknown"),
            "quantization": record.get("quantization", "unknown"),
            "configured_num_ctx": record.get("configured_num_ctx", "unknown"),
            "runtime": record.get("runtime", {}),
            "classification": {
                "correct": cls.get("correct", "unknown"),
                "samples": cls.get("samples", "unknown"),
                "accuracy": cls.get("accuracy", "unknown"),
                "cold_start_seconds": cls.get("cold_start_seconds", "unknown"),
                "warm_seconds": cls.get("warm_seconds", "unknown"),
            },
            "rewrite": {
                "score": rew.get("score", "unknown"),
                "passed": rew.get("passed", "unknown"),
                "seconds": rew.get("seconds", "unknown"),
            },
            "log_localization": {
                "correct": log.get("correct", "unknown"),
                "seconds": log.get("seconds", "unknown"),
            },
            "context": {
                "probe_passed_max_input_tokens": ctx.get("reliable_max_input_tokens", "unknown"),
                "tested_max_input_tokens": ctx.get("tested_max_input_tokens", "unknown"),
                "samples": ctx.get("samples", "unknown"),
            },
            "dev_edit": {
                "format_pass_rate": dev.get("format_pass_rate", "unknown"),
                "structural_pass": dev.get("structural_pass", "unknown"),
                "semantic_pass": dev.get("semantic_pass", "unknown"),
                "semantic_pass_rate": dev.get("semantic_pass_rate", "unknown"),
                "end_to_end": dev.get("end_to_end", "unknown"),
                "validation_policy": dev.get("validation_policy", "legacy"),
                "semantic_verified": dev.get("semantic_verified", False),
                "end_to_end_pass_rate": dev.get("end_to_end_pass_rate", "unknown"),
                "samples": dev.get("samples", "unknown"),
                "seconds": dev.get("seconds", "unknown"),
            },
            "qualifications": record.get("qualifications", {}),
            "simulated": bool(record.get("simulated", False)),
        })
    return {"available": True, "store": str(DEFAULT_STORE), "models": models}


def capabilities(args: dict) -> dict:
    action = str(args.get("action") or "show")
    config = load_config(args.get("config"))
    path = args.get("capabilities") or DEFAULT_STORE
    store = load_store(path)
    if action == "discover":
        store, out = discover_and_save(config, path)
        return {"status": "ok", "action": "discover", "store": str(out), "summary": _capability_summary(store)}
    if action == "test":
        if store is None:
            store, _ = discover_and_save(config, path)
        models_arg = args.get("models")
        if isinstance(models_arg, str):
            models = [x.strip() for x in models_arg.split(",") if x.strip()]
        elif isinstance(models_arg, list):
            models = [str(x) for x in models_arg]
        else:
            models = sorted((store.get("models") or {}).keys())
        if not models:
            return {"status": "error", "error": "no models discovered; run capabilities action=discover first"}
        suite = str(args.get("suite") or "quick")
        outdir = Path(args.get("out") or (PROJECT_ROOT / "runs" / "capability" / "mcp")).resolve()
        result = run_all(
            config, store, models, outdir,
            quick=suite in ("quick", "full"),
            context=suite in ("context", "full"),
            dev=suite in ("dev", "full"),
            structure_only=bool(args.get("structure_only", False)),
        )
        save_store(store, path)
        return {
            "status": "ok",
            "action": "test",
            "suite": suite,
            "store": str(path),
            "raw_dir": str(outdir),
            "result": result,
            "summary": _capability_summary(store),
        }
    if store is None:
        return {
            "status": "no_record",
            "action": "show",
            "hint": "No capability record. Call capabilities with action=discover, then action=test.",
            "summary": _capability_summary(None),
        }
    result = {"status": "ok", "action": "show", "store": str(path), "summary": _capability_summary(store)}
    if args.get("detail"):
        result["raw_store"] = store
    return result


def _resolve_task_paths(tasks: list[dict], workdir: Path) -> list[dict]:
    resolved = []
    for task in tasks:
        task = json.loads(json.dumps(task))
        material = task.get("material")
        if isinstance(material, str):
            material = {"path": material}
            task["material"] = material
        if isinstance(material, dict) and material.get("path"):
            p = Path(material["path"])
            if not p.is_absolute():
                material["path"] = str((workdir / p).resolve())
        acceptance = task.get("acceptance")
        if isinstance(acceptance, dict) and acceptance.get("key_path"):
            p = Path(acceptance["key_path"])
            if not p.is_absolute():
                acceptance["key_path"] = str((workdir / p).resolve())
        if task.get("project"):
            p = Path(task["project"])
            if not p.is_absolute():
                task["project"] = str((workdir / p).resolve())
        if task.get("script"):
            script = task["script"]
            if isinstance(script, str):
                script = {"path": script}
                task["script"] = script
            p = Path(script["path"])
            if not p.is_absolute():
                script["path"] = str((workdir / p).resolve())
        resolved.append(task)
    return resolved


def _manifest_from_tasks(tasks: list[dict], workdir: Path, batch_id: str | None) -> Path:
    import hashlib
    payload = json.dumps(tasks, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    manifest = {
        "schema_version": "0.1",
        "batch_id": batch_id or f"agent-{digest}",
        "title": batch_id or f"Agent tasks {digest}",
        "tasks": _resolve_task_paths(tasks, workdir),
    }
    out = (PROJECT_ROOT / "state" / "manifests" / f"{manifest['batch_id']}-{digest}.json")
    _write_json(out, manifest)
    return out


def plan(args: dict) -> dict:
    config = load_config(args.get("config"))
    local_model = args.get("local_model")
    if local_model:
        config["local"]["default_model"] = local_model
    local_only = bool(args.get("local_only", False))
    manifest_arg = args.get("manifest")
    workdir = Path(args.get("workdir") or os.getcwd()).resolve()
    if manifest_arg:
        manifest_path = Path(manifest_arg)
        if not manifest_path.is_absolute():
            manifest_path = workdir / manifest_path
        manifest = load_manifest(manifest_path)
    elif isinstance(args.get("tasks"), list) and args["tasks"]:
        manifest = load_manifest(_manifest_from_tasks(args["tasks"], workdir, args.get("batch_id")))
    else:
        return {"status": "error", "error": "provide manifest path or a non-empty tasks array"}
    extra_wait = parse_duration(args.get("extra_wait"))
    economy_cap = parse_duration(args.get("economy_max_extra_wait"))
    store = load_store(args.get("capabilities") or DEFAULT_STORE)
    bundle = build_plan_bundle(
        manifest, config,
        extra_wait=extra_wait,
        economy_max_extra_wait=economy_cap,
        local_model=local_model,
        capability_store=store,
        allow_cloud=not local_only,
    )
    persist_bundle(bundle, manifest, config, store, local_only=local_only, extra_wait=extra_wait)
    plans = []
    for mode in ("economy", "fast", "balanced"):
        selected = bundle["modes"][mode]
        plans.append({
            "plan_id": selected.get("plan_id"),
            "mode": mode,
            "selection": selected["selection"],
            "estimated_wall_seconds": selected["estimated"]["wall_seconds"],
            "cloud_calls": selected["estimated"]["cloud_calls"],
            "cloud_usage": selected["estimated"]["cloud_usage"],
            "quota_proxy": selected["estimated"]["quota_proxy"],
            "cash_amount": selected["estimated"]["cash_amount"],
            "quality_min": selected.get("quality_min"),
            "unverified_capabilities": selected.get("unverified_capabilities", []),
            "trial_available": selected.get("trial_available", []),
            "evidence_notes": selected.get("evidence_notes", []),
            "unknowns": selected.get("unknowns", []),
            "tasks": [
                {
                    "task_id": task["task_id"],
                    "route": task["route"],
                    "model": task["model"],
                    "quality": task["quality"],
                    "start": task["start"],
                    "end": task["end"],
                    "queue_seconds": task["queue_seconds"],
                    "evidence": task["evidence"],
                }
                for task in selected.get("tasks", [])
            ],
        })
    return {
        "status": "ok",
        "batch_id": manifest.batch_id,
        "manifest": str(manifest.path),
        "plans": plans,
        "recommended_mode": "balanced",
        "local_only": local_only,
        "cloud_available": bundle["meta"].get("cloud_available"),
        "cloud_reason": bundle["meta"].get("cloud_reason"),
        "local_service": bundle["meta"].get("local_service"),
        "cloud_service": bundle["meta"].get("cloud_service"),
        "planning_cloud_calls": 0,
    }


def _public_run(result: dict, plan_id: str, run_dir: Path, cached: bool = False) -> dict:
    return {
        "status": "ok" if result.get("exit_code") == 0 else ("needs_review" if result.get("exit_code") == 3 else "failed"),
        "plan_id": plan_id,
        "run_id": f"run-{plan_id}",
        "cached": cached,
        "exit_code": result.get("exit_code"),
        "wall_seconds": result.get("wall_seconds"),
        "cloud_calls": result.get("totals", {}).get("cloud_calls"),
        "cloud_usage": result.get("totals", {}).get("cloud_usage"),
        "local_usage": result.get("totals", {}).get("local_usage"),
        "cash_amount": result.get("totals", {}).get("cash_amount", "unknown"),
        "status_counts": result.get("totals", {}).get("status_counts"),
        "max_overlap_seconds": result.get("totals", {}).get("max_overlap_seconds"),
        "rework": result.get("totals", {}).get("rework"),
        "remote_state_unknown": any(t.get("remote_state_unknown") for t in result.get("tasks", [])),
        "tasks": [
            {
                "id": task["task_id"],
                "status": task["status"],
                "planned_route": task["planned_route"],
                "final_route": task["final_route"],
                "quality": task.get("quality"),
                "cloud_calls": task["cloud_calls"],
                "local_calls": task.get("local_calls"),
                "attempts": len(task.get("attempts") or []),
                "cloud_usage": task.get("cloud_usage"),
                "local_usage": task.get("local_usage"),
                "remote_state_unknown": bool(task.get("remote_state_unknown")),
                "output_path": task.get("final_output_path"),
                "stdout_path": task.get("stdout_path"),
                "stderr_path": task.get("stderr_path"),
                "exit_code": task.get("exit_code"),
                "http_status": task.get("http_status"),
                "http_reason": task.get("http_reason"),
                "error": task.get("error"),
                "errors": (task.get("final_validation") or {}).get("errors") or [],
                "artifacts": task.get("artifact_dir"),
            }
            for task in result.get("tasks", [])
        ],
        "artifacts": {
            "run_dir": str(run_dir),
            "result_json": str(run_dir / "result.json"),
            "result_public_json": str(run_dir / "result.public.json"),
        },
    }


def run(args: dict) -> dict:
    plan_id = str(args.get("plan_id") or "").strip()
    if not plan_id:
        return {"status": "error", "error": "plan_id is required; call plan first"}
    record = load_plan(plan_id)
    if not record:
        return {"status": "plan_not_found", "plan_id": plan_id, "error": "plan ID is not in this workspace state"}

    config = load_config(args.get("config"))
    if args.get("local_model"):
        config["local"]["default_model"] = args["local_model"]
    manifest = load_manifest(record["manifest_path"])
    store = load_store(args.get("capabilities") or DEFAULT_STORE)
    validation = validate_plan(record, manifest, config, store)
    if not validation["valid"]:
        return {"status": validation["status"], "plan_id": plan_id, "error": validation["reason"]}

    for task in manifest.tasks:
        preflight = acceptance_preflight(task)
        if not preflight["ok"]:
            return {
                "status": "acceptance_config_error",
                "plan_id": plan_id,
                "task_id": task.id,
                "error": preflight["error"],
                "executor_called": False,
            }

    run_dir, _, _ = run_paths(plan_id)
    corrupt = read_run_error(plan_id)
    if corrupt:
        return {"status": "result_corrupt", "plan_id": plan_id, "error": corrupt, "run_dir": str(run_dir)}
    cached = read_run(plan_id)
    if cached:
        return _public_run(cached, plan_id, run_dir, cached=True)
    corrupt_intent = read_intent_error(plan_id)
    if corrupt_intent:
        return {"status": "intent_corrupt", "plan_id": plan_id, "error": corrupt_intent, "run_dir": str(run_dir)}
    intent = read_intent(plan_id)
    if intent and intent.get("status") == "running":
        return {
            "status": "remote_state_unknown",
            "plan_id": plan_id,
            "error": "a previous execution started but no result was persisted; remote state is unconfirmed, refusing automatic resend",
            "intent": intent,
        }

    local_ok, local_detail = local_endpoint_health(config)
    plan_mode = record["plan"]
    plan_tasks = plan_mode.get("tasks", [])
    uses_local = any(task.get("route") == "local" for task in plan_tasks)
    uses_cloud = any(task.get("route") == "cloud" for task in plan_tasks)
    if uses_local and not local_ok:
        return {"status": "local_endpoint_unavailable", "plan_id": plan_id, "error": local_detail}

    allow_cloud = bool(plan_mode.get("allow_cloud", True))
    max_escalations = int(config.get("scheduler", {}).get("max_escalations", 1))
    needs_cloud = allow_cloud and (uses_cloud or (uses_local and max_escalations > 0))
    cloud_note = None
    if needs_cloud:
        cloud_ok, cloud_reason = cloud_available(config)
        if not cloud_ok and uses_cloud:
            return {"status": "cloud_unavailable", "plan_id": plan_id, "error": cloud_reason}
        if not cloud_ok:
            allow_cloud = False
            cloud_note = f"cloud unavailable; failure escalation disabled: {cloud_reason}"
            plan_mode["allow_cloud"] = False

    run_dir.mkdir(parents=True, exist_ok=True)
    lock = acquire_run_lock(plan_id)
    if lock is None:
        # Another host process owns execution. Never call an executor in this
        # branch; return its saved result or an explicit uncertain/busy state.
        cached = read_run(plan_id)
        if cached:
            return _public_run(cached, plan_id, run_dir, cached=True)
        corrupt = read_run_error(plan_id)
        if corrupt:
            return {"status": "result_corrupt", "plan_id": plan_id, "error": corrupt, "run_dir": str(run_dir)}
        intent = read_intent(plan_id)
        if intent:
            return {
                "status": "remote_state_unknown" if plan_mode.get("allow_cloud", True) else "runner_busy",
                "plan_id": plan_id,
                "error": "another process is running this plan; no new executor was started",
                "intent": intent,
            }
        return {"status": "runner_busy", "plan_id": plan_id, "error": "another process holds the execution lock"}
    try:
        write_intent(plan_id, {
            "status": "running",
            "plan_id": plan_id,
            "run_id": f"run-{plan_id}",
            "started_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "pid": os.getpid(),
            "cloud_planned": record.get("estimated", {}).get("cloud_calls", 0),
            "local_service": local_service_id(config),
            "cloud_service": cloud_service_id(config),
            "cloud_note": cloud_note,
        })
        plan_mode["allow_cloud"] = allow_cloud
        local_executor = make_local_executor(config, record.get("local_model"))
        cloud_executor = None
        if needs_cloud and allow_cloud:
            try:
                cloud_executor = make_cloud_executor(config)
            except Exception as exc:  # noqa: BLE001
                if uses_cloud:
                    return {
                        "status": "cloud_unavailable",
                        "plan_id": plan_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                allow_cloud = False
                plan_mode["allow_cloud"] = False
                cloud_note = f"cloud unavailable; failure escalation disabled: {type(exc).__name__}: {exc}"
        scheduler = Scheduler(
            manifest, plan_mode, config, local_executor, cloud_executor, run_dir,
            script_executor=ScriptExecutor(config),
        )
        result = scheduler.run()
        result["plan_id"] = plan_id
        result["run_id"] = f"run-{plan_id}"
        result["engine"] = "real"
        if cloud_note:
            result["cloud_note"] = cloud_note
        write_run_result(plan_id, result)
        public = _public_run(result, plan_id, run_dir)
        if cloud_note:
            public["cloud_note"] = cloud_note
        _write_json(run_dir / "result.public.json", public)
        return public
    except Exception as exc:  # noqa: BLE001
        uncertain = bool(uses_cloud or (needs_cloud and allow_cloud))
        result = {
            "status": "needs_review" if uncertain else "failed",
            "plan_id": plan_id,
            "exit_code": 3 if uncertain else 2,
            "remote_state_unknown": uncertain,
            "error": f"{type(exc).__name__}: {exc}",
            "cloud_note": cloud_note,
        }
        write_run_result(plan_id, result)
        return result
    finally:
        release_run_lock(lock)
