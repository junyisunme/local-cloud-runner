"""Provider selection for local inference and cloud execution.

The scheduler/planner stay provider-neutral.  This module is the only place
that knows how a configured service is turned into an executor or probe.
"""

from __future__ import annotations

import os
from pathlib import Path

from .executors import DshExecutor, OllamaExecutor, OpenAICompatibleExecutor


def local_provider(config: dict) -> str:
    return str(config.get("local", {}).get("provider") or "ollama").lower()


def cloud_provider(config: dict) -> str:
    return str(config.get("cloud", {}).get("provider") or "dsh-headless").lower()


def local_service_id(config: dict) -> str:
    explicit = config.get("local", {}).get("service_id")
    if explicit:
        return str(explicit)
    if local_provider(config) == "openai":
        base = str(config["local"].get("openai", {}).get("base_url") or "unconfigured").rstrip("/")
        return f"openai-local:{base}"
    endpoint = str(config["local"].get("endpoint") or "").rsplit("/api/", 1)[0]
    return f"ollama-local:{endpoint}"


def cloud_service_id(config: dict) -> str:
    if cloud_provider(config) == "openai":
        base = str(config["cloud"].get("openai", {}).get("base_url") or "unconfigured").rstrip("/")
        return f"openai-cloud:{base}"
    return f"dsh-headless:{config['cloud'].get('account_provider', 'deepseek-account')}"


def resolve_dsh_paths(config: dict) -> tuple[str, str]:
    cloud = config.get("cloud", {})
    exe = str(cloud.get("exe") or os.environ.get("DSH_NODE_EXECUTABLE", ""))
    install_dir = os.environ.get("DSH_INSTALL_DIR", "")
    binary = str(cloud.get("dsh_bin") or (str(Path(install_dir) / "lib" / "bin.js") if install_dir else ""))
    return exe, binary


def _has_key(section: dict) -> bool:
    if section.get("api_key"):
        return True
    env_name = str(section.get("api_key_env") or "")
    return bool(env_name and os.environ.get(env_name))


def cloud_available(config: dict) -> tuple[bool, str]:
    provider = cloud_provider(config)
    if provider == "openai":
        section = config["cloud"].get("openai") or {}
        if not section.get("base_url") or not section.get("model"):
            return False, "cloud OpenAI-compatible base_url/model is not configured"
        if not _has_key(section):
            return False, f"cloud API key is not set (env {section.get('api_key_env') or 'unknown'})"
        return True, "cloud OpenAI-compatible endpoint configured"
    exe, binary = resolve_dsh_paths(config)
    if not exe or not binary:
        return False, "DSH headless path is not configured (cloud.exe/cloud.dsh_bin or DSH_* env)"
    if not Path(exe).exists():
        return False, "configured DSH executable does not exist"
    overlay = config["cloud"].get("overlay")
    if overlay and not Path(str(overlay)).exists():
        return False, f"DSH overlay not found: {overlay}"
    # The CLI binary may live inside app.asar; normal Python stat cannot see
    # it, but Electron can execute it. Existence is verified at run time.
    return True, "DSH headless configured (existing account route)"


def cloud_requires_key(config: dict) -> bool:
    return cloud_provider(config) == "openai"


def make_local_executor(config: dict, model: str | None = None):
    if local_provider(config) == "openai":
        return OpenAICompatibleExecutor(config, "local", model)
    return OllamaExecutor(config, model)


def make_cloud_executor(config: dict):
    if cloud_provider(config) == "openai":
        return OpenAICompatibleExecutor(config, "cloud")
    return DshExecutor(config)


def make_probe(config: dict, model: str):
    if local_provider(config) == "openai":
        from .probes import OpenAICompatibleProbe
        return OpenAICompatibleProbe(config, model)
    from .probes import OllamaProbe
    return OllamaProbe(config, model)


def local_endpoint_health(config: dict) -> tuple[bool, str]:
    import json
    import urllib.request

    provider = local_provider(config)
    try:
        if provider == "openai":
            section = config["local"].get("openai") or {}
            base = str(section.get("base_url") or "").rstrip("/")
            if not base:
                return False, "local OpenAI-compatible base_url is not configured"
            headers = {}
            key = section.get("api_key") or (os.environ.get(section.get("api_key_env", ""), "") if section.get("api_key_env") else "")
            if key:
                headers["Authorization"] = f"Bearer {key}"
            req = urllib.request.Request(base + "/models", headers=headers)
            with urllib.request.urlopen(req, timeout=5) as response:
                json.loads(response.read().decode("utf-8"))
            return True, f"OpenAI-compatible endpoint reachable: {base}"
        endpoint = str(config["local"].get("endpoint") or "")
        base = endpoint.rsplit("/api/", 1)[0]
        with urllib.request.urlopen(base + "/api/version", timeout=5) as response:
            version = json.loads(response.read().decode("utf-8")).get("version", "unknown")
        return True, f"Ollama reachable: version {version}"
    except Exception as exc:  # noqa: BLE001
        return False, f"local endpoint not reachable: {type(exc).__name__}: {exc}"
