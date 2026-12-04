"""Explicit isolation policy for executing model-generated code.

A temporary directory plus a normal subprocess is **not** an isolation backend.
The default is static-only.  A semantic dev test runs only when the user has
configured a real backend; Docker is implemented here because its network and
filesystem isolation are explicit and verifiable.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def backend(config: dict | None) -> str:
    if not config:
        return "none"
    return str((config.get("isolation") or {}).get("backend") or "none").lower()


def isolated_available(config: dict | None) -> tuple[bool, str]:
    name = backend(config)
    if name == "none":
        return False, "no isolation backend configured (default is static-only)"
    if name == "docker":
        if not shutil.which("docker"):
            return False, "docker isolation requested but docker is not on PATH"
        return True, "docker isolation configured"
    return False, f"unknown isolation backend: {name}"


def run_tests(config: dict | None, work: Path, test_args: list[str] | None = None) -> tuple[bool | None, str, str, str]:
    """Return (semantic_pass, returncode, stdout, stderr) or unknown if no backend."""
    ok, reason = isolated_available(config)
    if not ok:
        return None, "not-run", "", reason
    section = config.get("isolation") or {}
    image = str(section.get("image") or "")
    if not image:
        return None, "not-run", "", "docker isolation configured without an image"
    args = test_args or ["python", "-m", "unittest", "-q"]
    command = [
        "docker", "run", "--rm", "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "-v", f"{work}:/work:rw", "-w", "/work",
        image, *args,
    ]
    try:
        proc = subprocess.run(command, capture_output=True, text=True, timeout=180)
        return proc.returncode == 0, str(proc.returncode), proc.stdout[-4000:], proc.stderr[-4000:]
    except Exception as exc:  # noqa: BLE001
        return None, "error", "", f"{type(exc).__name__}: {exc}"
