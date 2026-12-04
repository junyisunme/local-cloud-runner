"""Route-estimate construction from prior measurements and capability probes.

Every number carries its evidence and calibration status.  Estimates are not
cash prices; the subscription account has no reliable per-token bill.
"""

from __future__ import annotations

from .capability import capabilities_for_planner
from .config import config_summary
from .services import local_service_id

CAPABILITY_TEST = {
    "classification": "classification",
    "rewrite": "rewrite",
    "log_localization": "log_localization",
    "dev_edit": "dev_edit",
}


def _route_key(route: str, model: str) -> str:
    return f"{route}:{model}"


def _profile(task, config: dict) -> tuple[dict, str]:
    profiles = config["calibration"]["profiles"]
    if task.type in profiles:
        return profiles[task.type], task.type
    return profiles["unknown"], "unknown"


def quality_gate(task, profile: dict, config: dict) -> float:
    if task.min_quality is not None:
        return task.min_quality
    if "min_quality" in profile:
        return float(profile["min_quality"])
    return float(config["calibration"].get("min_quality", 0.95))


def _capability_metric(capability_store: dict | None, model: str, task_type: str, service_id: str | None = None) -> dict | None:
    if not capability_store:
        return None
    cap = capabilities_for_planner(capability_store, model, service_id)
    if not cap:
        return None
    test_name = CAPABILITY_TEST.get(task_type)
    if not test_name:
        return None
    metric = (cap.get("tests") or {}).get(test_name)
    if not isinstance(metric, dict):
        return None
    return metric


def _capability_quality(metric: dict, task_type: str) -> tuple[float | None, bool, bool]:
    """Return (quality, calibrated, requires_review)."""
    if task_type == "classification":
        accuracy = metric.get("accuracy")
        return (None if accuracy is None else float(accuracy), True, False)
    if task_type == "rewrite":
        score = metric.get("score")
        if score is not None:
            return float(score), True, False
        if metric.get("passed") is True:
            return 1.0, True, False
        return 0.0, True, False
    if task_type == "log_localization":
        return (1.0 if metric.get("correct") is True else 0.0), True, False
    if task_type == "dev_edit":
        policy = metric.get("validation_policy")
        if policy != "isolated-v1":
            # Legacy or static-only evidence cannot qualify semantic dev work.
            return 0.5, False, True
        rate = metric.get("end_to_end_pass_rate")
        if rate is None:
            rate = metric.get("semantic_pass_rate")
        if rate is not None:
            return float(rate), True, bool(rate < 1.0)
        if metric.get("semantic_pass") is True:
            return 1.0, True, False
        if metric.get("semantic_pass") is False:
            return 0.0, True, False
        # Structure-only evidence must not raise semantic accuracy.
        return 0.5, False, True
    return None, False, True


def _capability_seconds(metric: dict, task_type: str) -> float | None:
    if task_type == "classification":
        value = metric.get("warm_seconds")
        if value is None:
            value = metric.get("seconds")
        return None if value is None else float(value)
    value = metric.get("seconds")
    return None if value is None else float(value)


def estimate_script_option(task, config: dict) -> dict:
    return {
        "task_id": task.id,
        "type": task.type,
        "route": "script",
        "model": "deterministic-script",
        "available": True,
        "quality": 1.0,
        "calibrated": True,
        "seconds": float(config.get("script", {}).get("seconds", 0.05)),
        "cold_start_seconds": 0.0,
        "usage": None,
        "expected_attempts": 1.0,
        "evidence": "deterministic local script; preferred over a model for mechanical steps",
        "source": "manifest script",
        "profile": "script",
        "min_quality": 1.0,
        "requires_review": False,
        "item_factor": 1.0,
        "capability": None,
    }


def estimate_option(task, route: str, config: dict, local_model: str | None = None,
                    capability_store: dict | None = None) -> dict:
    if route == "script":
        return estimate_script_option(task, config)
    profile, profile_name = _profile(task, config)
    model = (local_model or config["local"]["default_model"]) if route == "local" else config["cloud"]["model"]
    key = _route_key(route, model)
    route_data = (profile.get("routes") or {}).get(key)
    capability = None
    if route == "local":
        capability = _capability_metric(capability_store, model, task.type, local_service_id(config))
    if route_data is None and route == "local" and capability is None:
        # A model can be installed without a task-type calibration.  Keep it
        # visible and explicitly uncalibrated instead of silently dropping it;
        # its 0.90 default stays below the 0.95 gate unless the task lowers it.
        route_data = dict(config["calibration"].get("uncalibrated_local") or {})
        route_data["evidence"] = str(route_data.get("evidence") or f"no calibration entry for {key}")
    if route_data is None and capability is None:
        return {
            "task_id": task.id,
            "type": task.type,
            "route": route,
            "model": model,
            "available": False,
            "quality": 0.0,
            "calibrated": False,
            "seconds": None,
            "usage": None,
            "evidence": f"no calibration entry for {key}",
            "profile": profile_name,
            "min_quality": quality_gate(task, profile, config),
            "requires_review": True,
        }

    scale_items = max(1, int(profile.get("scale_items", config["calibration"].get("scale_items", 20))))
    samples = None
    quality = None
    calibrated = False
    requires_review = False
    seconds = None
    usage = None
    evidence = ""
    source = ""
    cold_start_seconds = None
    if capability is not None:
        measured_quality, calibrated, requires_review = _capability_quality(capability, task.type)
        if measured_quality is not None:
            quality = measured_quality
        samples = capability.get("samples")
        if task.type == "classification":
            scale_items = max(1, int(samples or 12))
        seconds = _capability_seconds(capability, task.type)
        cold_start_seconds = capability.get("cold_start_seconds")
        source = str(capability.get("source") or "capability store")
        evidence = f"{source}; samples={samples if samples is not None else 'unknown'}"
        if capability.get("structure_only"):
            evidence += "; structure-only evidence, semantic accuracy stays unknown"
    if quality is None:
        quality = float(route_data.get("quality", 0.0))
        calibrated = bool(route_data.get("calibrated", False))
        requires_review = (not calibrated) or profile_name == "unknown"
        seconds = route_data.get("seconds")
        usage = route_data.get("usage")
        evidence = str(route_data.get("evidence") or profile.get("source") or "no evidence")
        source = str(profile.get("source") or "")
        cold_start_seconds = config["local"].get("cold_start_seconds") if route == "local" else None
    if seconds is None:
        seconds = None
    else:
        seconds = float(seconds)
        if task.type == "classification":
            item_factor = max(1.0, task.items / scale_items)
        else:
            item_factor = 1.0
        seconds = seconds * item_factor
        attempts = 1.0 + max(0.0, 1.0 - quality)
        seconds += float(config["calibration"].get("rework_seconds_per_failed_attempt", 0.0)) * (attempts - 1.0)
    usage = usage if usage is not None else None
    attempts = 1.0 + max(0.0, 1.0 - quality)
    if usage is not None:
        usage = {
            "new_input": (None if usage.get("new_input") is None else round(float(usage["new_input"]) * attempts, 2)),
            "output": (None if usage.get("output") is None else round(float(usage["output"]) * attempts, 2)),
            "cache_read": (None if usage.get("cache_read") is None else round(float(usage["cache_read"]) * attempts, 2)),
        }
    min_q = quality_gate(task, profile, config)
    return {
        "task_id": task.id,
        "type": task.type,
        "route": route,
        "model": model,
        "available": True,
        "quality": quality,
        "calibrated": calibrated,
        "seconds": round(seconds, 3) if seconds is not None else None,
        "cold_start_seconds": cold_start_seconds,
        "usage": usage,
        "expected_attempts": round(attempts, 4),
        "evidence": evidence,
        "source": source,
        "profile": profile_name,
        "min_quality": min_q,
        "requires_review": requires_review,
        "item_factor": item_factor if seconds is not None else 1.0,
        "capability": capability,
    }


def build_options(task, config: dict, local_model: str | None = None,
                  capability_store: dict | None = None) -> dict[str, dict]:
    if task.script_path is not None:
        return {"script": estimate_script_option(task, config)}
    options: dict[str, dict] = {}
    if task.local_allowed:
        options["local"] = estimate_option(task, "local", config, local_model, capability_store)
    options["cloud"] = estimate_option(task, "cloud", config, local_model, capability_store)
    return options


def cost_view(usage: dict | None, config: dict) -> dict:
    weights = config["cost"]["quota_proxy_weights"]
    if usage is None:
        return {"new_input": None, "output": None, "cache_read": None, "quota_proxy": None, "usage_complete": False}
    complete = all(usage.get(k) is not None for k in ("new_input", "output", "cache_read"))
    proxy = None
    if complete:
        proxy = (
            float(usage["new_input"]) * float(weights["new_input"])
            + float(usage["output"]) * float(weights["output"])
            + float(usage["cache_read"]) * float(weights["cache_read"])
        )
    return {
        "new_input": usage.get("new_input"),
        "output": usage.get("output"),
        "cache_read": usage.get("cache_read"),
        "quota_proxy": round(proxy, 2) if proxy is not None else None,
        "usage_complete": complete,
        "weights": {
            "new_input": weights["new_input"],
            "output": weights["output"],
            "cache_read": weights["cache_read"],
        },
    }


def estimate_metadata(config: dict, capability_store: dict | None = None) -> dict:
    models = {}
    if capability_store:
        for name, record in (capability_store.get("models") or {}).items():
            models[name] = {
                "digest": record.get("digest"),
                "simulated": bool(record.get("simulated")),
                "qualifications": record.get("qualifications") or {},
            }
    return {
        "config": config_summary(config),
        "calibration_source": "capability store when present; otherwise local-delegation-exp 2026-12-04 baseline",
        "cost_basis": "No reliable cash price on the subscription account. Amount is unknown. quota_proxy is an explicit weighting, not money.",
        "quota_proxy_weights": config["cost"]["quota_proxy_weights"],
        "planning_cloud_calls": 0,
        "capability_models": models,
    }
