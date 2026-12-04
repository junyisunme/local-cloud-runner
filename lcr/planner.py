"""Deterministic, local-only planning for the three decision goals.

The planner never invokes a paid model.  It reads the manifest, prior
calibration, configured concurrency and the user's wait tolerance, then
enumerates route assignments and simulates the local/cloud resources.
"""

from __future__ import annotations

import heapq
import itertools
from typing import Iterable

from .estimation import build_options, cost_view, estimate_metadata
from .manifest import Manifest, Task
from .services import cloud_available, cloud_service_id, local_service_id


MODE_ORDER = ("economy", "fast", "balanced")


def _assignment_label(assignment: dict[str, str]) -> str:
    return ", ".join(f"{task_id}={route}" for task_id, route in assignment.items())


def _enumerate_assignments(manifest: Manifest, options: dict[str, dict[str, dict]], max_exhaustive: int = 10) -> list[dict[str, str]]:
    task_ids = [task.id for task in manifest.tasks]
    choices = [sorted(options[task_id].keys()) for task_id in task_ids]
    total = 1
    for c in choices:
        total *= max(1, len(c))
    if total <= (1 << min(max_exhaustive, 20)):
        return [
            dict(zip(task_ids, combo))
            for combo in itertools.product(*choices)
        ]

    # Large batches: a small, explainable candidate set instead of 2^N.
    candidates: list[dict[str, str]] = []
    baseline = {task_id: ("cloud" if "cloud" in options[task_id] else sorted(options[task_id])[0]) for task_id in task_ids}
    candidates.append(baseline)
    local_possible = {task_id: ("local" if "local" in options[task_id] else ("script" if "script" in options[task_id] else "cloud")) for task_id in task_ids}
    candidates.append(local_possible)
    for preference in ("fastest", "cheapest"):
        picked: dict[str, str] = {}
        for task_id in task_ids:
            opts = options[task_id]
            if preference == "fastest":
                picked[task_id] = min(opts, key=lambda r: (opts[r].get("seconds") is None, opts[r].get("seconds") or 10**9, r))
            else:
                picked[task_id] = min(opts, key=lambda r: (opts[r].get("usage") is not None, cost_view(opts[r].get("usage"), {"cost": {"quota_proxy_weights": {"new_input": 1, "output": 3, "cache_read": 0.1}}})["quota_proxy"] or 0, r))
        candidates.append(picked)
    # De-duplicate.
    seen: set[tuple[tuple[str, str], ...]] = set()
    unique: list[dict[str, str]] = []
    for candidate in candidates:
        key = tuple(sorted(candidate.items()))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def schedule_assignment(
    manifest: Manifest,
    assignment: dict[str, str],
    options: dict[str, dict[str, dict]],
    config: dict,
) -> tuple[list[dict], float]:
    """Simulate one assignment on one local slot and N cloud slots."""
    local_slots = max(1, int(config["scheduler"].get("local_concurrency", 1)))
    cloud_slots = max(1, int(config["scheduler"].get("cloud_concurrency", config["cloud"].get("max_concurrency", 1))))
    cloud_startup = float(config["cloud"].get("startup_seconds", 0.0))
    cold_start = float(config["local"].get("cold_start_seconds", 0.0))
    local_free = [0.0] * local_slots
    cloud_free = [0.0] * cloud_slots
    local_loaded = False
    ends: dict[str, float] = {}
    rows: list[dict] = []

    for task in manifest.topo_order():
        route = assignment[task.id]
        opt = options[task.id][route]
        dep_ready = max((ends.get(dep, 0.0) for dep in task.dependencies), default=0.0)
        if route in ("local", "script"):
            slot = min(range(local_slots), key=lambda i: local_free[i])
            start = max(dep_ready, local_free[slot])
            task_cold = 0.0
            if route == "local" and not local_loaded:
                task_cold = float(opt.get("cold_start_seconds") or cold_start)
            duration = float(opt.get("seconds") or 0.0) + task_cold
            end = start + duration
            local_free[slot] = end
            if route == "local":
                local_loaded = True
            row = {
                "task_id": task.id,
                "type": task.type,
                "route": route,
                "model": opt["model"],
                "start": round(start, 3),
                "end": round(end, 3),
                "duration": round(duration, 3),
                "queue_seconds": round(max(0.0, start - dep_ready), 3),
                "cold_start_seconds": round(task_cold, 3),
                "quality": opt["quality"],
                "calibrated": opt["calibrated"],
                "evidence": opt["evidence"],
                "usage": cost_view(None, config),
                "min_quality": opt["min_quality"],
                "requires_review": opt["requires_review"],
                "expected_attempts": opt.get("expected_attempts", 1.0),
                "capability": opt.get("capability"),
            }
        else:
            slot = min(range(cloud_slots), key=lambda i: cloud_free[i])
            start = max(dep_ready, cloud_free[slot])
            local_artifact_deps = [
                dep for dep in task.dependencies
                if assignment.get(dep) in ("local", "script")
            ]
            artifact_tokens = len(local_artifact_deps) * int(config["cloud"].get("artifact_tokens_per_local_dep", 0))
            artifact_seconds = len(local_artifact_deps) * float(config["cloud"].get("artifact_seconds_per_local_dep", 0.0))
            duration = float(opt.get("seconds") or 0.0) + cloud_startup + artifact_seconds
            usage = opt.get("usage")
            if usage is not None and artifact_tokens:
                usage = dict(usage)
                usage["new_input"] = (None if usage.get("new_input") is None else usage["new_input"] + artifact_tokens)
            end = start + duration
            cloud_free[slot] = end
            row = {
                "task_id": task.id,
                "type": task.type,
                "route": "cloud",
                "model": opt["model"],
                "start": round(start, 3),
                "end": round(end, 3),
                "duration": round(duration, 3),
                "queue_seconds": round(max(0.0, start - dep_ready), 3),
                "cold_start_seconds": 0.0,
                "quality": opt["quality"],
                "calibrated": opt["calibrated"],
                "evidence": opt["evidence"],
                "usage": cost_view(usage, config),
                "min_quality": opt["min_quality"],
                "requires_review": opt["requires_review"],
                "expected_attempts": opt.get("expected_attempts", 1.0),
                "capability": opt.get("capability"),
                "dependency_artifact_tokens": artifact_tokens,
                "dependency_artifact_seconds": round(artifact_seconds, 3),
            }
        ends[task.id] = end
        rows.append(row)
    makespan = max(ends.values(), default=0.0)
    return rows, round(makespan, 3)


def _sum_usage(rows: Iterable[dict]) -> dict:
    values = {"new_input": 0.0, "output": 0.0, "cache_read": 0.0}
    complete = True
    any_cloud = False
    for row in rows:
        if row["route"] != "cloud":
            continue
        any_cloud = True
        for key in values:
            value = row["usage"].get(key)
            if value is None:
                complete = False
            else:
                values[key] += float(value)
    if not any_cloud:
        return {"new_input": 0, "output": 0, "cache_read": 0, "usage_complete": True, "cloud_calls": 0}
    calls = sum(float(row.get("expected_attempts", 1.0)) for row in rows if row["route"] == "cloud")
    calls = int(calls) if float(calls).is_integer() else round(calls, 2)
    return {
        "new_input": round(values["new_input"], 2) if complete else None,
        "output": round(values["output"], 2) if complete else None,
        "cache_read": round(values["cache_read"], 2) if complete else None,
        "usage_complete": complete,
        "cloud_calls": calls,
    }


def evaluate_assignment(
    manifest: Manifest,
    assignment: dict[str, str],
    options: dict[str, dict[str, dict]],
    config: dict,
) -> dict:
    rows, makespan = schedule_assignment(manifest, assignment, options, config)
    reasons: list[str] = []
    quality_values: list[float] = []
    requires_review = False
    for task in manifest.tasks:
        opt = options[task.id][assignment[task.id]]
        quality_values.append(float(opt["quality"]))
        if not opt.get("available", True):
            reasons.append(f"{task.id}: no available {assignment[task.id]} route")
        if float(opt["quality"]) < float(opt["min_quality"]):
            reasons.append(
                f"{task.id}: {assignment[task.id]} expected quality {opt['quality']:.2f} "
                f"below gate {opt['min_quality']:.2f}"
            )
        if opt.get("requires_review") or not opt.get("calibrated"):
            requires_review = True
    usage = _sum_usage(rows)
    proxy = None
    if usage.get("usage_complete") and usage.get("cloud_calls", 0) > 0:
        weights = config["cost"]["quota_proxy_weights"]
        proxy = (
            float(usage["new_input"]) * float(weights["new_input"])
            + float(usage["output"]) * float(weights["output"])
            + float(usage["cache_read"]) * float(weights["cache_read"])
        )
    elif usage.get("cloud_calls", 0) == 0:
        proxy = 0.0
    local_rows = [r for r in rows if r["route"] == "local"]
    script_rows = [r for r in rows if r["route"] == "script"]
    cloud_rows = [r for r in rows if r["route"] == "cloud"]
    return {
        "assignment": dict(assignment),
        "label": _assignment_label(assignment),
        "feasible": not reasons,
        "reasons": reasons,
        "quality_min": round(min(quality_values), 4) if quality_values else 0.0,
        "quality_avg": round(sum(quality_values) / len(quality_values), 4) if quality_values else 0.0,
        "requires_review": requires_review,
        "estimated": {
            "wall_seconds": makespan,
            "local_tasks": len(local_rows),
            "script_tasks": len(script_rows),
            "cloud_tasks": len(cloud_rows),
            "cloud_calls": usage.get("cloud_calls", 0),
            "cloud_usage": {
                "new_input": usage["new_input"],
                "output": usage["output"],
                "cache_read": usage["cache_read"],
                "usage_complete": usage["usage_complete"],
            },
            "quota_proxy": round(proxy, 2) if proxy is not None else None,
            "cash_amount": config["cost"].get("cash_amount", "unknown"),
            "cash_note": config["cost"].get("note", "unknown"),
            "quality_min": round(min(quality_values), 4) if quality_values else 0.0,
        },
        "tasks": rows,
    }


def _mode_unknowns(mode: str, extra_wait: float | None, config: dict) -> list[str]:
    notes = [
        "cash amount is unknown: subscription account has no reliable per-token price",
        "planned figures use the capability store when present; otherwise they fall back to the 2026-12-04 prior runs",
        "cache-read tokens for a fresh DSH session can differ from the prior run",
        "local cold start and per-task timing are measured estimates; a warm model can finish sooner",
        "provider-side queueing/rate limits are not observable from this host",
    ]
    if mode == "economy":
        notes.append("economy has no extra-wait cap" if extra_wait is None else f"economy cap: fastest + {extra_wait:g}s")
    if mode == "balanced":
        notes.append(f"balanced tolerance: fastest + {extra_wait:g}s")
    return notes


def _evidence_notes(manifest: Manifest, assignment: dict[str, str], options: dict[str, dict[str, dict]]) -> list[str]:
    notes: list[str] = []
    for task in manifest.tasks:
        opt = options[task.id][assignment[task.id]]
        notes.append(f"{task.id}/{task.type}: {opt['route']} {opt['model']} -> {opt['evidence']}")
    return notes


def _with_deltas(plan: dict, baseline: dict) -> dict:
    base = baseline["estimated"]
    est = plan["estimated"]
    def delta(key: str):
        a, b = est["cloud_usage"].get(key), base["cloud_usage"].get(key)
        return round(a - b, 2) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else None
    plan["vs_all_cloud"] = {
        "wall_seconds_delta": round(est["wall_seconds"] - base["wall_seconds"], 3),
        "new_input_delta": delta("new_input"),
        "output_delta": delta("output"),
        "cache_read_delta": delta("cache_read"),
        "quota_proxy_delta": (
            round(est["quota_proxy"] - base["quota_proxy"], 2)
            if isinstance(est["quota_proxy"], (int, float)) and isinstance(base["quota_proxy"], (int, float))
            else None
        ),
        "quality_delta": round(est["quality_min"] - base["quality_min"], 4),
        "cash_amount": "unknown",
        "sign": "negative means the plan uses less cloud quota / less wall time than all-cloud",
    }
    return plan


def build_plan_bundle(
    manifest: Manifest,
    config: dict,
    extra_wait: float | None = None,
    economy_max_extra_wait: float | None = None,
    local_model: str | None = None,
    capability_store: dict | None = None,
    allow_cloud: bool = True,
) -> dict:
    cloud_ok, cloud_reason = cloud_available(config) if allow_cloud else (False, "local-only requested; cloud disabled")
    options = {task.id: build_options(task, config, local_model, capability_store) for task in manifest.tasks}
    if not cloud_ok:
        for task_id, opts in options.items():
            if "local" in opts and "cloud" in opts:
                opts.pop("cloud")
            elif "cloud" in opts:
                opts["cloud"]["available"] = False
                opts["cloud"]["quality"] = 0.0
                opts["cloud"]["evidence"] = cloud_reason
                opts["cloud"]["requires_review"] = True
    assignments = _enumerate_assignments(manifest, options)
    candidates = [evaluate_assignment(manifest, assignment, options, config) for assignment in assignments]

    all_cloud_assignment = {}
    for task in manifest.tasks:
        opts = options[task.id]
        preferred = next((route for route in ("cloud", "local", "script") if route in opts and opts[route].get("available", True)), None)
        if preferred is None:
            preferred = next(iter(opts))
        all_cloud_assignment[task.id] = preferred
    all_cloud = evaluate_assignment(manifest, all_cloud_assignment, options, config)
    feasible = [c for c in candidates if c["feasible"]]
    if not feasible:
        # Still return an explainable, review-required fallback rather than
        # silently pretending there is a compliant route.
        fallback = max(candidates, key=lambda c: (c["quality_min"], c["estimated"]["quota_proxy"] is None, -(c["estimated"]["quota_proxy"] or 0)))
        feasible = [fallback]
        for candidate in feasible:
            candidate["reasons"].append("no route met all quality gates; fallback needs review")
            candidate["requires_review"] = True

    fastest = min(
        feasible,
        key=lambda c: (
            c["estimated"]["wall_seconds"],
            c["estimated"]["local_tasks"],
            c["estimated"]["quota_proxy"] if c["estimated"]["quota_proxy"] is not None else 10**15,
            c["label"],
        ),
    )
    economy_limit = None
    if economy_max_extra_wait is not None:
        economy_limit = fastest["estimated"]["wall_seconds"] + float(economy_max_extra_wait)
    economy_pool = [c for c in feasible if economy_limit is None or c["estimated"]["wall_seconds"] <= economy_limit]
    economy = min(
        economy_pool,
        key=lambda c: (
            c["estimated"]["quota_proxy"] if c["estimated"]["quota_proxy"] is not None else 10**15,
            c["estimated"]["wall_seconds"],
            c["estimated"]["cloud_calls"],
            c["label"],
        ),
    )

    if extra_wait is None:
        extra_wait = config["scheduler"].get("default_balanced_extra_wait_seconds")
    if extra_wait is None:
        extra_wait = 30.0
    balanced_limit = fastest["estimated"]["wall_seconds"] + float(extra_wait)
    balanced_pool = [c for c in feasible if c["estimated"]["wall_seconds"] <= balanced_limit]
    if not balanced_pool:
        balanced_pool = [fastest]
    balanced = min(
        balanced_pool,
        key=lambda c: (
            c["estimated"]["quota_proxy"] if c["estimated"]["quota_proxy"] is not None else 10**15,
            c["estimated"]["wall_seconds"],
            c["estimated"]["cloud_calls"],
            c["label"],
        ),
    )

    mode_specs = {
        "economy": {
            "objective": "minimise estimated cloud quota proxy among deliverable plans; local queue is allowed; no cash price is invented",
            "extra_wait_seconds": economy_max_extra_wait,
            "choice": economy,
            "rule": "min(quota_proxy), then wall, then cloud calls",
        },
        "fast": {
            "objective": "minimise wall-clock time to the last qualified delivery; all-cloud, all-local and mixed are all allowed",
            "extra_wait_seconds": None,
            "choice": fastest,
            "rule": "min(wall), tie-break fewer local cold starts, then quota proxy",
        },
        "balanced": {
            "objective": "take the fastest plan, then minimise cloud quota proxy inside the user's explicit extra-wait tolerance",
            "extra_wait_seconds": float(extra_wait),
            "choice": balanced,
            "rule": "min(quota_proxy) within fastest + extra_wait",
        },
    }
    modes: dict[str, dict] = {}
    for mode, spec in mode_specs.items():
        choice = spec["choice"]
        unverified = []
        trial_available = []
        for task in manifest.tasks:
            opt = options[task.id][choice["assignment"][task.id]]
            if opt.get("requires_review") or not opt.get("calibrated"):
                unverified.append(task.id)
                if opt.get("route") == "local":
                    trial_available.append({
                        "task_id": task.id,
                        "type": task.type,
                        "model": opt.get("model"),
                        "command": f"python -m lcr capability trial --models {opt.get('model')} --type {task.type}",
                    })
        plan = {
            "mode": mode,
            "objective": spec["objective"],
            "rule": spec["rule"],
            "allow_cloud": allow_cloud,
            "extra_wait_seconds": spec["extra_wait_seconds"],
            "selection": choice["assignment"],
            "label": choice["label"],
            "feasible": choice["feasible"],
            "requires_review": choice["requires_review"],
            "quality_min": choice["quality_min"],
            "quality_avg": choice["quality_avg"],
            "estimated": choice["estimated"],
            "tasks": choice["tasks"],
            "unverified_capabilities": unverified,
            "trial_available": trial_available,
            "unknowns": _mode_unknowns(mode, spec["extra_wait_seconds"], config),
            "evidence_notes": _evidence_notes(manifest, choice["assignment"], options),
            "candidate_reasons": choice["reasons"],
        }
        modes[mode] = _with_deltas(plan, all_cloud)

    selected = {mode: modes[mode]["label"] for mode in MODE_ORDER}
    all_same = len(set(selected.values())) == 1
    comparisons = {
        "all_three_same": all_same,
        "selected_labels": selected,
        "note": (
            "All three modes chose the same assignment; no difference was forced. "
            "Candidate deltas are still listed for audit."
            if all_same else
            "The modes differ because their objective/tolerance differs; see candidate table."
        ),
        "fastest_wall_seconds": fastest["estimated"]["wall_seconds"],
        "balanced_limit_seconds": round(balanced_limit, 3),
        "economy_limit_seconds": (round(economy_limit, 3) if economy_limit is not None else None),
    }

    # Keep the candidate table useful without dumping an exponential list.
    compact = []
    for candidate in sorted(candidates, key=lambda c: (not c["feasible"], c["estimated"]["wall_seconds"], c["label"])):
        compact.append({
            "assignment": candidate["assignment"],
            "label": candidate["label"],
            "feasible": candidate["feasible"],
            "reasons": candidate["reasons"],
            "wall_seconds": candidate["estimated"]["wall_seconds"],
            "quota_proxy": candidate["estimated"]["quota_proxy"],
            "cloud_calls": candidate["estimated"]["cloud_calls"],
            "cloud_usage": candidate["estimated"]["cloud_usage"],
            "quality_min": candidate["quality_min"],
        })
    if len(compact) > 24:
        compact = compact[:24]

    meta = estimate_metadata(config, capability_store)
    meta.update({
        "local_only": not allow_cloud,
        "cloud_available": cloud_ok,
        "cloud_reason": cloud_reason,
        "local_service": local_service_id(config),
        "cloud_service": cloud_service_id(config),
    })
    return {
        "schema_version": "0.1",
        "batch": {
            "id": manifest.batch_id,
            "title": manifest.title,
            "description": manifest.description,
            "manifest": str(manifest.path),
            "tasks": [
                {
                    "id": task.id,
                    "type": task.type,
                    "title": task.title,
                    "items": task.items,
                    "dependencies": task.dependencies,
                    "material": task.material_label,
                    "material_bytes": task.material_size_bytes(),
                    "local_allowed": task.local_allowed,
                }
                for task in manifest.tasks
            ],
        },
        "modes": modes,
        "comparisons": comparisons,
        "candidates": compact,
        "all_cloud_baseline": {
            "label": all_cloud["label"],
            "feasible": all_cloud["feasible"],
            "reasons": all_cloud["reasons"],
            "estimated": all_cloud["estimated"],
            "quality_min": all_cloud["quality_min"],
        },
        "meta": meta,
    }
