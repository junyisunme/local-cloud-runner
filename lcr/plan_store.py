"""Stable plan IDs, material fingerprints and durable run intent/results."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from .config import PROJECT_ROOT


def state_dir() -> Path:
    return Path(os.environ.get("LCR_STATE_DIR") or (PROJECT_ROOT / "state")).resolve()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def material_fingerprint(manifest) -> dict:
    tasks = {}
    for task in manifest.tasks:
        entry = {
            "id": task.id,
            "type": task.type,
            "instruction": task.instruction,
            "delivery": task.delivery,
            "acceptance": task.acceptance,
            "dependencies": task.dependencies,
            "items": task.items,
            "local_allowed": task.local_allowed,
            "min_quality": task.min_quality,
        }
        if task.material_path is not None:
            entry["material_sha256"] = _file_hash(task.material_path) if task.material_path.exists() else "missing"
        if task.material_text is not None:
            entry["material_sha256"] = _sha(task.material_text)
        if task.project_path is not None:
            files = {}
            for path in sorted(task.project_path.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts:
                    files[path.relative_to(task.project_path).as_posix()] = _file_hash(path)
            entry["project_files"] = files
        if task.script_path is not None:
            entry["script_sha256"] = _file_hash(task.script_path) if task.script_path.exists() else "missing"
            entry["script_args"] = task.script_args
            input_hashes = {}
            for path in task.script_inputs:
                input_hashes[path.name] = _file_hash(path) if path.exists() else "missing"
            # Compatibility: existing fixtures declare no inputs, so hash any
            # argument that resolves to a file next to the script.
            for arg in task.script_args:
                candidate = Path(arg)
                if not candidate.is_absolute():
                    candidate = task.script_path.parent / candidate
                if candidate.exists() and candidate.is_file():
                    input_hashes[str(candidate)] = _file_hash(candidate)
            entry["script_inputs"] = input_hashes
        key_path = task.acceptance.get("key_path")
        if key_path:
            p = Path(key_path)
            entry["key_sha256"] = _file_hash(p) if p.exists() else "missing"
        else:
            entry["key_sha256"] = None
        tasks[task.id] = entry
    return {"batch_id": manifest.batch_id, "tasks": tasks}


def config_fingerprint(config: dict) -> str:
    payload = {
        "local": config.get("local"),
        "scheduler": config.get("scheduler"),
        "cloud": {
            k: v for k, v in (config.get("cloud") or {}).items()
            if k not in ("api_key", "openai", "exe", "dsh_bin", "dsh_overlay", "overlay", "workspace")
        },
        "cloud_openai": {
            k: v for k, v in ((config.get("cloud") or {}).get("openai") or {}).items()
            if k not in ("api_key",)
        },
        "cost": config.get("cost"),
        "calibration": config.get("calibration"),
    }
    return _sha(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))


def capability_fingerprint(store: dict | None) -> str:
    if not store:
        return "none"
    payload = {
        "models": {
            key: {
                "service_id": value.get("service_id"),
                "digest": value.get("digest"),
                "tests": value.get("tests"),
                "simulated": bool(value.get("simulated")),
            }
            for key, value in (store.get("models") or {}).items()
        },
        "machine": {
            "os": (store.get("machine") or {}).get("os"),
            "gpu": (store.get("machine") or {}).get("gpu"),
            "ollama": (store.get("machine") or {}).get("ollama"),
        },
    }
    return _sha(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str))


def plan_id_for(manifest, mode: dict, config: dict, capability_store: dict | None,
                local_only: bool, extra_wait: float | None) -> str:
    payload = {
        "material": material_fingerprint(manifest),
        "mode": mode["mode"],
        "selection": mode["selection"],
        "config": config_fingerprint(config),
        "capabilities": capability_fingerprint(capability_store),
        "local_only": bool(local_only),
        "extra_wait": extra_wait,
    }
    return "plan-" + _sha(json.dumps(payload, ensure_ascii=False, sort_keys=True))[:16]


def persist_bundle(bundle: dict, manifest, config: dict, capability_store: dict | None,
                   local_only: bool, extra_wait: float | None) -> dict:
    root = state_dir() / "plans"
    root.mkdir(parents=True, exist_ok=True)
    material = material_fingerprint(manifest)
    for mode_name, mode in (bundle.get("modes") or {}).items():
        plan_id = plan_id_for(manifest, mode, config, capability_store, local_only, extra_wait)
        mode["plan_id"] = plan_id
        record = {
            "schema_version": "0.1",
            "plan_id": plan_id,
            "mode": mode_name,
            "created_at": now_iso(),
            "manifest_path": str(manifest.path),
            "batch_id": manifest.batch_id,
            "material_fingerprint": material,
            "config_fingerprint": config_fingerprint(config),
            "capability_fingerprint": capability_fingerprint(capability_store),
            "local_only": bool(local_only),
            "extra_wait": extra_wait,
            "local_model": config["local"].get("default_model"),
            "selection": mode["selection"],
            "estimated": mode["estimated"],
            "quality_min": mode.get("quality_min"),
            "plan": mode,
        }
        (root / f"{plan_id}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bundle


def load_plan(plan_id: str) -> dict | None:
    path = state_dir() / "plans" / f"{plan_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def validate_plan(record: dict, manifest, config: dict, capability_store: dict | None) -> dict:
    current_material = material_fingerprint(manifest)
    if current_material != record.get("material_fingerprint"):
        return {"valid": False, "status": "material_changed", "reason": "material or delivery changed since plan"}
    if config_fingerprint(config) != record.get("config_fingerprint"):
        return {"valid": False, "status": "config_changed", "reason": "configuration changed since plan"}
    if capability_fingerprint(capability_store) != record.get("capability_fingerprint"):
        return {"valid": False, "status": "capability_changed", "reason": "capability record changed since plan"}
    return {"valid": True, "status": "ok"}


def run_paths(plan_id: str) -> tuple[Path, Path, Path]:
    root = state_dir() / "runs" / plan_id
    return root, root / "intent.json", root / "result.json"


def read_run(plan_id: str) -> dict | None:
    _, _, result = run_paths(plan_id)
    if not result.exists():
        return None
    try:
        return json.loads(result.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def read_run_error(plan_id: str) -> str | None:
    _, _, result = run_paths(plan_id)
    if not result.exists():
        return None
    try:
        json.loads(result.read_text(encoding="utf-8"))
        return None
    except Exception as exc:  # noqa: BLE001
        return f"run result is corrupt or unreadable: {type(exc).__name__}: {exc}"


def read_intent(plan_id: str) -> dict | None:
    _, intent, _ = run_paths(plan_id)
    if not intent.exists():
        return None
    try:
        return json.loads(intent.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def read_intent_error(plan_id: str) -> str | None:
    _, intent, _ = run_paths(plan_id)
    if not intent.exists():
        return None
    try:
        json.loads(intent.read_text(encoding="utf-8"))
        return None
    except Exception as exc:  # noqa: BLE001
        return f"run intent is corrupt or unreadable: {type(exc).__name__}: {exc}"


def write_intent(plan_id: str, data: dict) -> Path:
    root, intent, _ = run_paths(plan_id)
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write(intent, data)
    return intent


def write_run_result(plan_id: str, data: dict) -> Path:
    root, _, result = run_paths(plan_id)
    root.mkdir(parents=True, exist_ok=True)
    _atomic_write(result, data)
    return result


def acquire_run_lock(plan_id: str) -> Path | None:
    """Atomically claim execution. Returns None when another process holds it."""
    root, _, _ = run_paths(plan_id)
    root.mkdir(parents=True, exist_ok=True)
    lock = root / "run.lock"
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"pid": os.getpid(), "at": now_iso()}))
        handle.flush()
        os.fsync(handle.fileno())
    return lock


def release_run_lock(lock: Path | None) -> None:
    if lock is not None:
        try:
            lock.unlink()
        except FileNotFoundError:
            pass
