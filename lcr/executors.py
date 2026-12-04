"""Local Ollama, DSH headless cloud, and controllable mock executors."""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import time
import uuid
import http.client
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .timeutil import now_iso, safe_round


def _uncertain_http_exception(exc: Exception) -> bool:
    """Whether a failed HTTP call may still have completed remotely."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, (ConnectionRefusedError, socket.gaierror, FileNotFoundError, ssl.SSLError)):
        return False
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionResetError, ConnectionAbortedError,
                        http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (ConnectionRefusedError, socket.gaierror, FileNotFoundError, ssl.SSLError)):
            return False
        return True
    # Once a request has been attempted, an unclassified transport failure is
    # treated conservatively as unknown rather than resent.
    return True


@dataclass
class AttemptResult:
    output: str
    engine: str
    route: str
    model: str
    started_at: str
    ended_at: str
    wall_seconds: float
    error: str | None = None
    exit_code: int | None = None
    session_id: str | None = None
    load_seconds: float | None = None
    prompt_eval_count: int | None = None
    eval_count: int | None = None
    prompt_eval_cached_count: int | None = None
    usage: dict | None = None
    actual_model: str | None = None
    remote_state_unknown: bool = False
    paths: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)

    def usage_view(self) -> dict:
        if self.engine == "script":
            return {"new_input": 0, "output": 0, "cache_read": 0, "source": "deterministic script"}
        if self.engine == "openai-compatible":
            return {
                "new_input": (self.usage or {}).get("inputTokens"),
                "output": (self.usage or {}).get("outputTokens"),
                "cache_read": (self.usage or {}).get("cacheReadTokens"),
                "raw": self.usage,
                "source": "OpenAI-compatible usage.prompt_tokens/completion_tokens/cached_tokens",
            }
        if self.engine == "ollama" or (self.engine == "mock" and self.route == "local"):
            return {
                "new_input": self.prompt_eval_count,
                "output": self.eval_count,
                "cache_read": self.prompt_eval_cached_count,
                "source": "ollama prompt_eval_count / eval_count / prompt_eval_cached_count",
            }
        if self.usage:
            return {
                "new_input": self.usage.get("inputTokens"),
                "output": self.usage.get("outputTokens"),
                "cache_read": self.usage.get("cacheReadTokens"),
                "source": "dsh headless status.usage",
                "raw": self.usage,
            }
        return {"new_input": None, "output": None, "cache_read": None, "source": "usage missing from DSH events"}


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_json(path: Path, obj) -> None:
    _write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def delivery_hint(task) -> str:
    if task.type == "classification":
        labels = task.delivery.get("labels") or []
        ids = task.delivery.get("required_ids") or []
        return (
            "交付要求：只输出一个 JSON 数组，不要 Markdown 围栏。每项只含 id 和 label。"
            f"必须覆盖全部 {len(ids)} 个 ID，label 只能取：{'/'.join(str(x) for x in labels)}。"
        )
    if task.type == "qa":
        answers = task.delivery.get("answers") or []
        if answers:
            hint = (
                '交付要求：只输出一个 JSON 对象，格式为 {"answers":[{"id":"Q1","answer":"..."}]}，'
                f"必须回答全部 ID：{','.join(str(x) for x in answers)}。不要 Markdown 围栏。"
            )
        else:
            hint = '交付要求：只输出一个 JSON 对象，格式为 {"answers":[{"id":"Q1","answer":"..."}]}。'
        return hint
    if task.type == "dev_edit":
        files = task.delivery.get("files") or []
        return (
            "交付要求：只输出 JSON 对象，格式为 {\"files\":{\"<文件名>\":\"<完整文件内容>\"}}；"
            f"本次只允许提交这些文件：{','.join(str(x) for x in files)}。不要 Markdown 围栏。"
        )
    if task.type == "log_localization":
        return '交付要求：只输出 JSON 对象，格式为 {"culprit":"E-xxx"}。'
    return "交付要求：按任务说明给出最终产物；不要把过程说明当作结果。"


def project_material(task) -> str:
    if task.project_path is None:
        return task.read_material()
    parts = []
    for path in sorted(task.project_path.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            rel = path.relative_to(task.project_path).as_posix()
            parts.append(f"===== {rel} =====\n{path.read_text(encoding='utf-8', errors='replace')}")
    return "\n\n".join(parts)


def build_prompt(
    task,
    material: str,
    config: dict,
    *,
    dependency_text: str = "",
    feedback: str = "",
    cloud: bool = False,
) -> str:
    parts = [task.instruction.strip(), delivery_hint(task)]
    if material.strip():
        parts.append("材料：\n" + material.rstrip())
    if dependency_text.strip():
        parts.append("前置任务产物（必须等待并据此完成）：\n" + dependency_text.rstrip())
    if feedback.strip():
        parts.append("上一次输出未通过验收，原因如下；请严格修正并重新交付：\n" + feedback.strip())
    prompt = "\n\n".join(p for p in parts if p.strip())
    if cloud:
        guard = str(config["cloud"].get("prompt_guard") or "").strip()
        if guard:
            prompt = guard + "\n\n" + prompt
    return prompt


class OllamaExecutor:
    engine = "ollama"

    def __init__(self, config: dict, local_model: str | None = None):
        self.config = config
        self.model = local_model or config["local"]["default_model"]
        self.endpoint = config["local"]["endpoint"]

    def execute(self, task, *, attempt: int, attempt_dir: Path, dependency_text: str = "", feedback: str = "") -> AttemptResult:
        material = project_material(task)
        prompt = build_prompt(task, material, self.config, dependency_text=dependency_text, feedback=feedback, cloud=False)
        model_cfg = self.config["local"]["models"].get(self.model, {})
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "options": {
                "num_ctx": int(model_cfg.get("num_ctx", 8192)),
                "num_predict": int(model_cfg.get("num_predict", 2048)),
            },
            "keep_alive": model_cfg.get("keep_alive", "30m"),
        }
        req_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_path = attempt_dir / "request.json"
        prompt_path = attempt_dir / "prompt.txt"
        raw_path = attempt_dir / "response.json"
        _write(prompt_path, prompt)
        req_path.write_bytes(req_bytes)
        started_at = now_iso()
        t0 = time.perf_counter()
        raw = b""
        status = None
        error = None
        try:
            req = urllib.request.Request(
                self.endpoint,
                data=req_bytes,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
            with urllib.request.urlopen(req, timeout=1800) as response:
                status = response.status
                raw = response.read()
        except Exception as exc:  # noqa: BLE001 - recorded, not hidden
            error = f"{type(exc).__name__}: {exc}"
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        raw_path.write_bytes(raw)

        output = ""
        meta: dict = {}
        if error is None:
            try:
                obj = json.loads(raw.decode("utf-8"))
                output = str((obj.get("message") or {}).get("content") or "")
                thinking = str((obj.get("message") or {}).get("thinking") or "")
                meta = {
                    "actual_model_field": obj.get("model"),
                    "done": obj.get("done"),
                    "done_reason": obj.get("done_reason"),
                    "prompt_eval_count": obj.get("prompt_eval_count"),
                    "prompt_eval_cached_count": obj.get("prompt_eval_cached_count"),
                    "eval_count": obj.get("eval_count"),
                    "load_seconds": safe_round((obj.get("load_duration") or 0) / 1e9, 3),
                    "prompt_eval_seconds": safe_round((obj.get("prompt_eval_duration") or 0) / 1e9, 3),
                    "eval_seconds": safe_round((obj.get("eval_duration") or 0) / 1e9, 3),
                    "ollama_total_seconds": safe_round((obj.get("total_duration") or 0) / 1e9, 3),
                    "thinking_chars": len(thinking),
                }
                _write(attempt_dir / "thinking.txt", thinking)
            except Exception as exc:  # noqa: BLE001
                error = f"decode error: {type(exc).__name__}: {exc}"
        _write(attempt_dir / "output.txt", output)
        _write_json(attempt_dir / "meta.json", {
            "engine": self.engine,
            "route": "local",
            "model": self.model,
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 3),
            "http_status": status,
            "error": error,
            **meta,
        })
        return AttemptResult(
            output=output,
            engine=self.engine,
            route="local",
            model=self.model,
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall,
            error=error,
            load_seconds=meta.get("load_seconds"),
            prompt_eval_count=meta.get("prompt_eval_count"),
            eval_count=meta.get("eval_count"),
            prompt_eval_cached_count=meta.get("prompt_eval_cached_count"),
            actual_model=meta.get("actual_model_field"),
            paths={"prompt": str(prompt_path), "request": str(req_path), "response": str(raw_path), "output": str(attempt_dir / "output.txt")},
            raw=meta,
        )


def _parse_dsh_events(stdout: str) -> tuple[list[dict], dict | None, str, dict | None, str, str]:
    events: list[dict] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    final = next((e for e in reversed(events) if e.get("type") == "final"), None)
    usage = None
    for event in reversed(events):
        if event.get("type") == "status" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
            break
    answer = str((final or {}).get("text") or "")
    if not answer:
        answer = "".join(str(e.get("text") or "") for e in events if e.get("type") == "text")
    thinking = "".join(str(e.get("text") or "") for e in events if e.get("type") == "thinking")
    session_id = str((final or {}).get("sessionId") or "")
    return events, final, answer, usage, thinking, session_id


class DshExecutor:
    engine = "dsh-headless"

    def __init__(self, config: dict):
        self.config = config
        cloud = config["cloud"]
        self.exe = cloud.get("exe") or os.environ.get("DSH_NODE_EXECUTABLE", "")
        install_dir = os.environ.get("DSH_INSTALL_DIR", "")
        self.bin = cloud.get("dsh_bin") or (str(Path(install_dir) / "lib" / "bin.js") if install_dir else "")
        self.overlay = cloud["overlay"]
        self.model = cloud["model"]
        self.workspace = Path(cloud["workspace"])
        self.timeout = int(cloud.get("timeout_seconds", 3600))
        if not self.exe or not self.bin or not Path(self.exe).exists():
            raise ValueError("DSH headless is not configured; set cloud.exe/cloud.dsh_bin or DSH_NODE_EXECUTABLE/DSH_INSTALL_DIR")

    def execute(self, task, *, attempt: int, attempt_dir: Path, dependency_text: str = "", feedback: str = "") -> AttemptResult:
        material = project_material(task)
        prompt = build_prompt(task, material, self.config, dependency_text=dependency_text, feedback=feedback, cloud=True)
        _write(attempt_dir / "prompt.txt", prompt)
        cwd = self.workspace / f"{task.id}-{attempt}-{uuid.uuid4().hex[:8]}"
        cwd.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["ELECTRON_RUN_AS_NODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        args = [
            self.exe, self.bin, "headless",
            "--patch", self.overlay,
            "--json",
            "--approval-policy", "never",
            "-",
        ]
        started_at = now_iso()
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                args,
                input=prompt.encode("utf-8"),
                cwd=str(cwd),
                env=env,
                capture_output=True,
                timeout=self.timeout,
            )
            stdout_bytes, stderr_bytes, returncode = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as exc:
            stdout_bytes = exc.stdout or b""
            stderr_bytes = exc.stderr or b""
            returncode = -1
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        stdout = stdout_bytes.decode("utf-8", "replace")
        stderr = stderr_bytes.decode("utf-8", "replace")
        _write(attempt_dir / "events.jsonl", stdout)
        _write(attempt_dir / "stderr.txt", stderr)
        events, final, output, usage, thinking, session_id = _parse_dsh_events(stdout)
        if thinking:
            _write(attempt_dir / "thinking.txt", thinking)
        _write(attempt_dir / "output.txt", output)
        reason = (final or {}).get("reason") or {}
        error = None
        final_confirmed = bool(final is not None and output.strip())
        remote_state_unknown = bool(returncode == -1 or not final_confirmed)
        if returncode != 0:
            error = f"DSH exit code {returncode}" + (" (timeout)" if returncode == -1 else "")
        if not output.strip() and not error:
            error = "DSH returned no final event or final answer"
        meta = {
            "engine": self.engine,
            "route": "cloud",
            "model": self.model,
            "provider": self.config["cloud"].get("account_provider", "deepseek-account"),
            "reasoning_effort": self.config["cloud"]["reasoning_effort"],
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 3),
            "exit_code": returncode,
            "session_id": session_id,
            "reason": reason,
            "ended_kind": reason.get("kind") if isinstance(reason, dict) else None,
            "usage": usage,
            "error": error,
            "final_confirmed": final_confirmed,
            "remote_state_unknown": remote_state_unknown,
            "event_count": len(events),
        }
        _write_json(attempt_dir / "meta.json", meta)
        return AttemptResult(
            output=output,
            engine=self.engine,
            route="cloud",
            model=self.model,
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall,
            error=error,
            exit_code=returncode,
            session_id=session_id,
            usage=usage,
            remote_state_unknown=remote_state_unknown,
            paths={
                "prompt": str(attempt_dir / "prompt.txt"),
                "events": str(attempt_dir / "events.jsonl"),
                "stderr": str(attempt_dir / "stderr.txt"),
                "output": str(attempt_dir / "output.txt"),
            },
            raw=meta,
        )


class OpenAICompatibleExecutor:
    """Local or cloud OpenAI-compatible chat-completions adapter."""

    engine = "openai-compatible"

    def __init__(self, config: dict, route: str, model: str | None = None):
        self.config = config
        self.route = route
        section = config["local"]["openai"] if route == "local" else config["cloud"]["openai"]
        self.base_url = str(section.get("base_url") or "").rstrip("/")
        if not self.base_url:
            raise ValueError(f"{route} OpenAI-compatible base_url is not configured")
        self.model = model or section.get("model") or (config["local"].get("default_model") if route == "local" else "")
        if not self.model:
            raise ValueError(f"{route} OpenAI-compatible model is not configured")
        self.api_key_env = str(section.get("api_key_env") or "")
        self.api_key = str(section.get("api_key") or (os.environ.get(self.api_key_env, "") if self.api_key_env else ""))
        self.num_predict = int(section.get("num_predict", 2048))
        self.num_ctx = int(section.get("num_ctx", 8192))
        self.extra_body = dict(section.get("extra_body") or {})

    def execute(self, task, *, attempt: int, attempt_dir: Path, dependency_text: str = "", feedback: str = "") -> AttemptResult:
        material = project_material(task)
        prompt = build_prompt(task, material, self.config, dependency_text=dependency_text, feedback=feedback, cloud=self.route == "cloud")
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "max_tokens": self.num_predict,
        }
        payload.update(self.extra_body)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        _write(attempt_dir / "prompt.txt", prompt)
        (attempt_dir / "request.json").write_bytes(req_bytes)
        started_at = now_iso()
        t0 = time.perf_counter()
        raw = b""
        status = None
        http_reason = None
        error = None
        request_attempted = False
        response_opened = False
        remote_state_unknown = False
        try:
            req = urllib.request.Request(
                self.base_url + "/chat/completions", data=req_bytes,
                headers=headers, method="POST",
            )
            request_attempted = True
            with urllib.request.urlopen(req, timeout=1800) as response:
                response_opened = True
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            http_reason = str(exc.reason)
            error = f"HTTP {exc.code} {exc.reason}"
            try:
                raw = exc.read()
            except Exception:
                raw = b""
            finally:
                exc.close()
            # A gateway timeout means the upstream may have accepted the
            # request even though no usable result came back.
            remote_state_unknown = self.route == "cloud" and exc.code == 504
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
            if self.route == "cloud":
                if response_opened:
                    # The server began a response; a read failure may still
                    # leave a remote completion behind.
                    remote_state_unknown = True
                else:
                    remote_state_unknown = _uncertain_http_exception(exc)
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        (attempt_dir / "response.json").write_bytes(raw)
        content = ""
        usage_raw = {}
        if error is None:
            try:
                obj = json.loads(raw.decode("utf-8"))
                usage_raw = obj.get("usage") or {}
                choices = obj.get("choices") or []
                if not isinstance(choices, list) or not choices:
                    error = "response has no choices"
                    remote_state_unknown = self.route == "cloud"
                else:
                    content = str(((choices[0] or {}).get("message") or {}).get("content") or "")
            except Exception as exc:  # noqa: BLE001
                error = f"decode error: {type(exc).__name__}: {exc}"
                # A malformed/truncated body after a complete request is not a
                # confirmed remote failure; do not retry it automatically.
                remote_state_unknown = self.route == "cloud"
        _write(attempt_dir / "output.txt", content)
        usage = {
            "inputTokens": None,
            "outputTokens": usage_raw.get("completion_tokens"),
            "cacheReadTokens": None,
            "promptTokens": usage_raw.get("prompt_tokens"),
            "totalTokens": usage_raw.get("total_tokens"),
            "raw": usage_raw,
        }
        prompt_tokens = usage_raw.get("prompt_tokens")
        cached_tokens = (usage_raw.get("prompt_tokens_details") or {}).get("cached_tokens")
        if isinstance(prompt_tokens, (int, float)) and isinstance(cached_tokens, (int, float)):
            usage["inputTokens"] = max(0, prompt_tokens - cached_tokens)
            usage["cacheReadTokens"] = cached_tokens
        # If cached_tokens is absent, the split is unknown; do not turn the
        # total prompt count into "all new input" or into zero cache.  The raw
        # prompt_tokens/totalTokens remain available above.
        _write_json(attempt_dir / "meta.json", {
            "engine": self.engine,
            "route": self.route,
            "model": self.model,
            "base_url": self.base_url,
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 3),
            "http_status": status,
            "http_reason": http_reason,
            "request_sent": request_attempted,
            "response_opened": response_opened,
            "error": error,
            "diagnostic": error,
            "response_body": raw.decode("utf-8", "replace")[:4000],
            "usage": usage,
            "remote_state_unknown": remote_state_unknown,
        })
        return AttemptResult(
            output=content,
            engine=self.engine,
            route=self.route,
            model=self.model,
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall,
            error=error,
            usage=usage,
            remote_state_unknown=remote_state_unknown,
            paths={"prompt": str(attempt_dir / "prompt.txt"), "request": str(attempt_dir / "request.json"),
                   "response": str(attempt_dir / "response.json"), "output": str(attempt_dir / "output.txt")},
            raw={"base_url": self.base_url, "usage": usage,
                 "http_status": status, "http_reason": http_reason, "error": error},
        )


class MockExecutor:
    """Controllable executor for scheduler tests and dry demonstrations."""

    engine = "mock"

    def __init__(self, config: dict, timings: dict, route: str):
        self.config = config
        self.timings = timings or {}
        self.route = route
        self.speed = float(self.timings.get("speed", 1.0))

    def _seconds(self, task, route: str) -> float:
        by_task = (self.timings.get("tasks") or {}).get(task.id) or {}
        if route in by_task:
            return float(by_task[route])
        by_type = (self.timings.get("types") or {}).get(task.type) or {}
        if route in by_type:
            return float(by_type[route])
        return 1.0

    def _mock_output(self, task) -> str:
        if task.mock_output:
            return task.mock_output
        key_path = task.acceptance.get("key_path")
        if key_path and Path(key_path).exists():
            key = json.loads(Path(key_path).read_text(encoding="utf-8"))
            if task.type == "classification":
                answers = key.get("answers") or {}
                return json.dumps([{"id": k, "label": v} for k, v in answers.items()], ensure_ascii=False)
            if task.type == "qa" and key.get("mock_answer"):
                return str(key["mock_answer"])
        return '{"answers":[]}' if task.type == "qa" else "[]"

    def execute(self, task, *, attempt: int, attempt_dir: Path, dependency_text: str = "", feedback: str = "") -> AttemptResult:
        material = project_material(task)
        prompt = build_prompt(task, material, self.config, dependency_text=dependency_text, feedback=feedback, cloud=self.route == "cloud")
        _write(attempt_dir / "prompt.txt", prompt)
        seconds = self._seconds(task, self.route) * self.speed
        fail_first = int((self.timings.get("fail_first") or {}).get(task.id, 0))
        route_fail = ((self.timings.get("fail_first_by_route") or {}).get(task.id) or {}).get(self.route)
        if route_fail is not None:
            fail_first = int(route_fail)
        started_at = now_iso()
        t0 = time.perf_counter()
        if seconds > 0:
            time.sleep(seconds)
        output = self._mock_output(task)
        if attempt <= fail_first:
            output = "{bad json"
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        _write(attempt_dir / "output.txt", output)
        usage = None
        if self.route == "cloud":
            raw_usage = self.timings.get("cloud_usage", {}).get(task.type) or self.timings.get("cloud_usage", {}).get(task.id)
            if raw_usage:
                usage = {
                    "inputTokens": raw_usage[0] if isinstance(raw_usage, list) else raw_usage.get("new_input"),
                    "outputTokens": raw_usage[1] if isinstance(raw_usage, list) else raw_usage.get("output"),
                    "cacheReadTokens": raw_usage[2] if isinstance(raw_usage, list) else raw_usage.get("cache_read"),
                }
        meta = {
            "engine": "mock",
            "route": self.route,
            "model": "mock-local" if self.route == "local" else "mock-cloud",
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 6),
            "simulated_seconds": seconds,
            "speed": self.speed,
            "attempt": attempt,
            "usage": usage,
        }
        _write_json(attempt_dir / "meta.json", meta)
        return AttemptResult(
            output=output,
            engine="mock",
            route=self.route,
            model=meta["model"],
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall,
            usage=usage,
            prompt_eval_count=len(prompt) // 2 if self.route == "local" else None,
            eval_count=len(output) // 2 if self.route == "local" else None,
            prompt_eval_cached_count=0 if self.route == "local" else None,
            raw=meta,
            paths={"prompt": str(attempt_dir / "prompt.txt"), "output": str(attempt_dir / "output.txt")},
        )


class ScriptExecutor:
    """Run a deterministic local script instead of spending a model call."""

    engine = "script"

    def __init__(self, config: dict):
        self.config = config

    def execute(self, task, *, attempt: int, attempt_dir: Path, dependency_text: str = "", feedback: str = "") -> AttemptResult:
        if task.script_path is None:
            raise RuntimeError(f"task {task.id} has no script path")
        started_at = now_iso()
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, str(task.script_path), *task.script_args],
            cwd=str(task.script_path.parent),
            capture_output=True, text=True, timeout=300,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        output = proc.stdout or ""
        _write(attempt_dir / "stdout.txt", output)
        _write(attempt_dir / "stderr.txt", proc.stderr or "")
        _write(attempt_dir / "output.txt", output)
        meta = {
            "engine": "script",
            "route": "script",
            "model": "deterministic-script",
            "script": str(task.script_path),
            "args": task.script_args,
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 3),
            "exit_code": proc.returncode,
            "error": None if proc.returncode == 0 else f"script exit code {proc.returncode}",
        }
        _write_json(attempt_dir / "meta.json", meta)
        return AttemptResult(
            output=output,
            engine="script",
            route="script",
            model="deterministic-script",
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall,
            error=meta["error"],
            exit_code=proc.returncode,
            usage={"new_input": 0, "output": 0, "cache_read": 0},
            raw=meta,
            paths={"output": str(attempt_dir / "output.txt"), "stderr": str(attempt_dir / "stderr.txt")},
        )


class Router:
    def __init__(self, local: OllamaExecutor, cloud: DshExecutor):
        self.local = local
        self.cloud = cloud

    def for_route(self, route: str):
        return self.local if route == "local" else self.cloud

    def for_engine(self, engine: str):
        return self.local if engine == "ollama" else self.cloud
