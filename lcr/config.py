"""Configuration loading and path resolution."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from .timeutil import parse_duration


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "default.json"


def project_root() -> Path:
    return PROJECT_ROOT


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load_config(path: str | Path | None = None) -> dict:
    path = Path(path) if path else DEFAULT_CONFIG_PATH
    config = json.loads(path.read_text(encoding="utf-8"))
    defaults = json.loads(DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))
    config = _deep_merge(defaults, config)
    config["_config_path"] = str(path.resolve())
    # Normalize optional scheduler values once, so every downstream component
    # sees either a float or None.
    sched = config.setdefault("scheduler", {})
    for key in ("default_balanced_extra_wait_seconds", "economy_max_extra_wait_seconds"):
        if key in sched:
            sched[key] = parse_duration(sched[key])
    overlay = config.get("cloud", {}).get("overlay")
    if overlay and not Path(overlay).is_absolute():
        config["cloud"]["overlay"] = str(PROJECT_ROOT / overlay)
    workspace = config.get("cloud", {}).get("workspace")
    if workspace and not Path(workspace).is_absolute():
        config["cloud"]["workspace"] = str(PROJECT_ROOT / workspace)
    return config


def config_summary(config: dict) -> dict:
    return {
        "config_path": config.get("_config_path"),
        "local_model": config["local"]["default_model"],
        "cloud_model": config["cloud"]["model"],
        "cloud_provider": config["cloud"]["provider"],
        "local_concurrency": config["scheduler"].get("local_concurrency", 1),
        "cloud_concurrency": config["scheduler"].get("cloud_concurrency", config["cloud"].get("max_concurrency", 1)),
    }
