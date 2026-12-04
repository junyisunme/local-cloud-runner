"""Local model capability probes.

The probe bank and scoring live in ``capability/`` so Windows, Linux and macOS
use the same questions.  This file owns the Ollama-specific transport and the
timing/usage capture; report generation is separate.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .acceptance import extract_json
from .capability import (
    metric,
    model_record,
    now_iso,
    update_test,
)
from .config import PROJECT_ROOT
from .isolation import isolated_available, run_tests
from .services import local_service_id, make_probe

BANK = PROJECT_ROOT / "capability" / "bank"
CONTEXT_TEMPLATE = PROJECT_ROOT / "capability" / "context" / "template.json"
DEV_PROJECT = PROJECT_ROOT / "capability" / "dev_project"


class ProbeError(RuntimeError):
    pass


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


class OllamaProbe:
    def __init__(self, config: dict, model: str):
        self.config = config
        self.model = model
        self.endpoint = config["local"]["endpoint"]
        cfg = (config["local"].get("models") or {}).get(model) or {}
        self.num_ctx = int(cfg.get("num_ctx", config["local"].get("num_ctx", 8192)))
        self.num_predict = int(cfg.get("num_predict", 2048))

    def unload(self) -> None:
        try:
            subprocess.run(["ollama", "stop", self.model], capture_output=True, timeout=30)
        except Exception:  # noqa: BLE001
            pass

    def chat(self, prompt: str, *, num_ctx: int | None = None, num_predict: int = 512,
             keep_alive: str = "10m", timeout: float = 1800) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "options": {
                "num_ctx": int(num_ctx if num_ctx is not None else self.num_ctx),
                "num_predict": int(num_predict),
            },
            "keep_alive": keep_alive,
        }
        req_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        started_at = now_iso()
        t0 = time.perf_counter()
        raw = b""
        status = None
        error = None
        try:
            req = urllib.request.Request(
                self.endpoint, data=req_bytes,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as response:
                status = response.status
                raw = response.read()
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        content = ""
        thinking = ""
        meta: dict = {}
        if error is None:
            try:
                obj = json.loads(raw.decode("utf-8"))
                message = obj.get("message") or {}
                content = str(message.get("content") or "")
                thinking = str(message.get("thinking") or "")
                meta = {
                    "actual_model": obj.get("model"),
                    "done": obj.get("done"),
                    "done_reason": obj.get("done_reason"),
                    "prompt_eval_count": obj.get("prompt_eval_count"),
                    "prompt_eval_cached_count": obj.get("prompt_eval_cached_count"),
                    "eval_count": obj.get("eval_count"),
                    "load_seconds": round((obj.get("load_duration") or 0) / 1e9, 3),
                    "prompt_eval_seconds": round((obj.get("prompt_eval_duration") or 0) / 1e9, 3),
                    "eval_seconds": round((obj.get("eval_duration") or 0) / 1e9, 3),
                    "ollama_total_seconds": round((obj.get("total_duration") or 0) / 1e9, 3),
                }
            except Exception as exc:  # noqa: BLE001
                error = f"decode error: {type(exc).__name__}: {exc}"
        return {
            "model": self.model,
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 3),
            "http_status": status,
            "error": error,
            "content": content,
            "thinking": thinking,
            "prompt": prompt,
            "request": payload,
            "response": raw.decode("utf-8", "replace") if raw else "",
            "usage": meta,
        }

    def runtime_state(self) -> dict:
        base = self.endpoint.rsplit("/api/", 1)[0]
        try:
            with urllib.request.urlopen(base + "/api/ps", timeout=10) as response:
                data = json.loads(response.read().decode("utf-8"))
            for item in data.get("models") or []:
                if str(item.get("name") or item.get("model")) == self.model:
                    size_vram = item.get("size_vram") or 0
                    processor = item.get("processor") or (
                        "GPU VRAM allocated" if size_vram and int(size_vram) > 0 else "CPU/unknown"
                    )
                    return {
                        "loaded": True,
                        "processor": processor,
                        "backend": "GPU" if size_vram and int(size_vram) > 0 else "CPU/unknown",
                        "context": item.get("context_length") or item.get("context") or "unknown",
                        "size_vram": size_vram or "unknown",
                        "source": "GET /api/ps (size_vram is the verifiable backend evidence)",
                    }
        except Exception:  # noqa: BLE001
            pass
        return {"loaded": False, "processor": "unknown", "context": "unknown", "size_vram": "unknown", "source": "GET /api/ps"}


class OpenAICompatibleProbe:
    """Probe adapter for LM Studio, llama.cpp, vLLM and similar /v1 servers."""

    def __init__(self, config: dict, model: str):
        self.config = config
        self.model = model
        section = config["local"].get("openai") or {}
        self.base_url = str(section.get("base_url") or "").rstrip("/")
        self.num_ctx = int(section.get("num_ctx", 8192))
        self.num_predict = int(section.get("num_predict", 2048))
        self.api_key = str(section.get("api_key") or "")
        self.api_key_env = str(section.get("api_key_env") or "")
        self.extra_body = dict(section.get("extra_body") or {})
        if not self.api_key and self.api_key_env:
            self.api_key = os.environ.get(self.api_key_env, "")

    def unload(self) -> None:
        # The protocol has no unload operation.  A cold measurement is unknown.
        return None

    def chat(self, prompt: str, *, num_ctx: int | None = None, num_predict: int = 512,
             keep_alive: str = "10m", timeout: float = 1800) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "max_tokens": int(num_predict),
        }
        payload.update(self.extra_body)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        started_at = now_iso()
        t0 = time.perf_counter()
        raw = b""
        status = None
        error = None
        try:
            req = urllib.request.Request(
                self.base_url + "/chat/completions", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers, method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as response:
                status = response.status
                raw = response.read()
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
        wall = time.perf_counter() - t0
        ended_at = now_iso()
        content = ""
        usage: dict = {
            "load_seconds": "unknown",
            "prompt_eval_count": None,
            "eval_count": None,
            "prompt_eval_seconds": "unknown",
            "eval_seconds": "unknown",
            "actual_model": self.model,
            "done_reason": "unknown",
        }
        if error is None:
            try:
                obj = json.loads(raw.decode("utf-8"))
                choices = obj.get("choices") or []
                content = str(((choices[0] or {}).get("message") or {}).get("content") or "") if choices else ""
                raw_usage = obj.get("usage") or {}
                usage.update({
                    "prompt_eval_count": raw_usage.get("prompt_tokens"),
                    "eval_count": raw_usage.get("completion_tokens"),
                    "done_reason": (choices[0] or {}).get("finish_reason") if choices else "unknown",
                })
            except Exception as exc:  # noqa: BLE001
                error = f"decode error: {type(exc).__name__}: {exc}"
        return {
            "model": self.model,
            "started_at": started_at,
            "ended_at": ended_at,
            "wall_seconds": round(wall, 3),
            "http_status": status,
            "error": error,
            "content": content,
            "thinking": "",
            "prompt": prompt,
            "request": payload,
            "response": raw.decode("utf-8", "replace") if raw else "",
            "usage": usage,
        }

    def runtime_state(self) -> dict:
        return {
            "loaded": "unknown",
            "processor": "unknown",
            "backend": "unknown",
            "context": "unknown",
            "size_vram": "unknown",
            "source": "OpenAI-compatible protocol does not expose runtime backend",
        }


def score_classification(output: str, bank: dict) -> dict:
    expected = bank["answers"]
    labels = set(bank["labels"])
    value, _, note = extract_json(output)
    result = {
        "accuracy": 0.0,
        "correct": 0,
        "samples": len(expected),
        "id_complete": False,
        "labels_legal": False,
        "missing_ids": list(expected),
        "wrong": {},
        "format": "json_array",
        "cleanup": note,
    }
    if not isinstance(value, list):
        return result
    actual: dict[str, str] = {}
    for item in value:
        if isinstance(item, dict) and "id" in item and "label" in item:
            actual[str(item["id"]).strip()] = str(item["label"]).strip()
    correct = sum(1 for key, label in expected.items() if actual.get(key) == label)
    result.update({
        "accuracy": round(correct / len(expected), 4),
        "correct": correct,
        "id_complete": set(actual) == set(expected),
        "labels_legal": all(label in labels for label in actual.values()),
        "missing_ids": [key for key in expected if key not in actual],
        "wrong": {key: {"expected": expected[key], "actual": actual.get(key)} for key in expected if actual.get(key) != expected[key]},
    })
    return result


def score_rewrite(output: str, bank: dict) -> dict:
    text = output.strip()
    checks = []
    for check in bank.get("checks") or []:
        groups_ok = []
        for group in check.get("required") or []:
            alternatives = group if isinstance(group, list) else [group]
            groups_ok.append(any(__import__("re").search(str(pattern), text, __import__("re").IGNORECASE) for pattern in alternatives))
        forbidden = [p for p in check.get("forbidden") or [] if __import__("re").search(str(p), text, __import__("re").IGNORECASE)]
        ok = all(groups_ok) and not forbidden
        checks.append({"id": check.get("id"), "passed": ok, "forbidden_hits": forbidden})
    passed = sum(1 for c in checks if c["passed"])
    score = passed / len(checks) if checks else 0.0
    chinese_chars = len(__import__("re").findall(r"[\u4e00-\u9fff]", text))
    within = int(bank.get("min_chars", 0)) <= chinese_chars <= int(bank.get("max_chars", 10**9))
    forbidden_any = any(c["forbidden_hits"] for c in checks)
    return {
        "score": round(score, 4),
        "passed": bool(score >= float(bank.get("score_threshold", 0.95)) and within and not forbidden_any),
        "checks_passed": passed,
        "checks_total": len(checks),
        "chinese_chars": chinese_chars,
        "within_length": within,
        "forbidden_hits": [hit for c in checks for hit in c["forbidden_hits"]],
        "checks": checks,
    }


def score_log(output: str, bank: dict) -> dict:
    value, _, note = extract_json(output)
    candidate = ""
    if isinstance(value, dict):
        candidate = str(value.get("culprit") or "").strip()
    if not candidate:
        import re
        match = re.search(r"E-\d+", output)
        candidate = match.group(0) if match else ""
    return {
        "answer": candidate,
        "expected": bank["answer"],
        "correct": candidate == bank["answer"],
        "cleanup": note,
    }


def score_context(output: str, expected: str) -> dict:
    value, _, note = extract_json(output)
    candidate = ""
    if isinstance(value, dict):
        candidate = str(value.get("answer") or "").strip()
    if not candidate:
        import re
        match = re.search(r"R-\d+", output)
        candidate = match.group(0) if match else ""
    return {"answer": candidate, "expected": expected, "correct": candidate == expected, "cleanup": note}


def _filler(template: dict, min_chars: int) -> str:
    parts: list[str] = []
    total = 0
    pool = template.get("filler") or ["记录。"]
    index = 0
    while total < min_chars:
        part = str(pool[index % len(pool)])
        parts.append(part)
        total += len(part) + 1
        index += 1
    return "\n".join(parts)


def make_context_text(template: dict, level_chars: int, position: str) -> dict:
    header = "项目运维记录（本地时间；按时间顺序归档）\n"
    target = str(template["target_line"])
    stale = "\n".join(str(x) for x in template.get("stale_lines") or [])
    cascade = "\n".join(str(x) for x in template.get("cascade_lines") or [])
    question = str(template["question"])
    if position == "start":
        body = header + target + "\n" + stale + "\n" + _filler(template, max(0, level_chars - len(header) - len(target) - len(stale))) + "\n" + cascade
    elif position == "mid":
        prefix = _filler(template, max(0, level_chars // 2 - len(header)))
        suffix = _filler(template, max(0, level_chars // 2 - len(stale) - len(target) - len(cascade)))
        body = header + prefix + "\n" + stale + "\n" + target + "\n" + cascade + "\n" + suffix
    elif position == "end":
        prefix = _filler(template, max(0, level_chars - len(header) - len(stale) - len(cascade) - len(target)))
        body = header + stale + "\n" + prefix + "\n" + cascade + "\n" + target
    else:
        raise ValueError(f"unknown position {position}")
    prompt = body + "\n\n" + question
    target_index = prompt.find(target)
    return {
        "prompt": prompt,
        "target_char_index": target_index,
        "target_position": position,
        "level_chars": level_chars,
        "stale_included": "R-198" in prompt,
        "cascade_included": "E-12" in prompt,
    }


def _save_probe(outdir: Path, name: str, probe: dict) -> None:
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / f"{name}.prompt.txt").write_text(probe.get("prompt", ""), encoding="utf-8")
    (outdir / f"{name}.response.json").write_text(probe.get("response", ""), encoding="utf-8")
    _write(outdir / f"{name}.meta.json", json.dumps({
        "model": probe.get("model"),
        "started_at": probe.get("started_at"),
        "ended_at": probe.get("ended_at"),
        "wall_seconds": probe.get("wall_seconds"),
        "error": probe.get("error"),
        "usage": probe.get("usage"),
    }, ensure_ascii=False, indent=2) + "\n")


def _truncation(view: dict, input_chars: int, num_ctx: int) -> tuple[bool | str, str]:
    prompt_tokens = view.get("prompt_eval_count")
    if prompt_tokens is None:
        return "unknown", "prompt_eval_count missing"
    approx = input_chars / 2.0
    if prompt_tokens >= num_ctx and approx > num_ctx * 1.2:
        return True, f"prompt_eval_count={prompt_tokens} reached num_ctx={num_ctx} with ~{approx:.0f} estimated input tokens"
    if prompt_tokens < num_ctx * 0.9:
        return False, f"prompt_eval_count={prompt_tokens} below num_ctx={num_ctx}"
    return "unknown", f"prompt_eval_count={prompt_tokens} near num_ctx={num_ctx}; truncation cannot be proven from the response alone"


def seed_priors(store: dict, config: dict) -> None:
    """Attach matching prior experiment numbers with sample counts/sources."""
    profiles = (config.get("calibration") or {}).get("profiles") or {}
    for task_type, profile in profiles.items():
        for route_key, data in (profile.get("routes") or {}).items():
            if not route_key.startswith("local:"):
                continue
            model = route_key.split(":", 1)[1]
            record = (store.get("models") or {}).get(model)
            if not record:
                continue
            tests = record.setdefault("tests", {})
            if task_type == "classification":
                tests.setdefault("classification", {})
                tests["classification"].setdefault("prior", {
                    "samples": 20,
                    "accuracy": data.get("quality"),
                    "seconds": data.get("seconds"),
                    "source": data.get("evidence") or profile.get("source") or "config calibration",
                    "calibrated": data.get("calibrated", False),
                })
            elif task_type == "qa":
                tests.setdefault("short_qa", {})
                tests["short_qa"].setdefault("prior", {
                    "samples": 1,
                    "accuracy": data.get("quality"),
                    "seconds": data.get("seconds"),
                    "source": data.get("evidence") or profile.get("source") or "config calibration",
                    "calibrated": data.get("calibrated", False),
                })


def _runtime_update(store: dict, model: str, runtime: dict) -> None:
    record = (store.get("models") or {}).get(model)
    if record is not None:
        record["runtime"] = runtime


def run_quick_suite(store: dict, config: dict, models: list[str], outdir: Path) -> dict:
    classification = load_json(BANK / "classification.json")
    rewrite = load_json(BANK / "rewrite.json")
    dev_log = load_json(BANK / "dev_log.json")
    results = {}
    sid = local_service_id(config)
    for model in models:
        record = model_record(store, model, sid)
        if not record:
            results[model] = {"error": "model not discovered"}
            continue
        probe = make_probe(config, model)
        model_dir = outdir / model.replace(":", "_").replace("/", "_")
        try:
            probe.unload()
            time.sleep(0.5)
            cold_prompt = classification["instruction"] + "\n\n材料：\n" + json.dumps(classification["items"], ensure_ascii=False, indent=2)
            cold = probe.chat(cold_prompt, num_predict=2048, keep_alive="10m")
            _save_probe(model_dir, "classification_cold", cold)
            warm = probe.chat(cold_prompt, num_predict=2048, keep_alive="10m")
            _save_probe(model_dir, "classification_warm", warm)
            cls_score = score_classification(warm["content"], classification)
            update_test(store, model, "classification", {
                "samples": classification.get("samples", len(classification["answers"])),
                "correct": cls_score["correct"],
                "accuracy": cls_score["accuracy"],
                "cold_start_seconds": cold["usage"].get("load_seconds"),
                "cold_wall_seconds": cold["wall_seconds"],
                "warm_seconds": warm["wall_seconds"],
                "prompt_tokens": warm["usage"].get("prompt_eval_count"),
                "output_tokens": warm["usage"].get("eval_count"),
                "output_space_exhausted": bool(
                    isinstance(warm["usage"].get("eval_count"), (int, float))
                    and warm["usage"]["eval_count"] >= 2048
                ),
                "source": "capability/bank/classification.json (12 items)",
                "measured_at": now_iso(),
                "raw_dir": str(model_dir),
                "calibrated": True,
                "details": cls_score,
            })

            rewrite_prompt = rewrite["instruction"] + "\n\n材料：\n" + rewrite["source"]
            rew = probe.chat(rewrite_prompt, num_predict=600, keep_alive="10m")
            _save_probe(model_dir, "rewrite", rew)
            rew_score = score_rewrite(rew["content"], rewrite)
            update_test(store, model, "rewrite", {
                "score": rew_score["score"],
                "passed": rew_score["passed"],
                "chinese_chars": rew_score["chinese_chars"],
                "within_length": rew_score["within_length"],
                "seconds": rew["wall_seconds"],
                "prompt_tokens": rew["usage"].get("prompt_eval_count"),
                "output_tokens": rew["usage"].get("eval_count"),
                "eval_seconds": rew["usage"].get("eval_seconds"),
                "output_tokens_per_second": (
                    round(rew["usage"]["eval_count"] / rew["usage"]["eval_seconds"], 2)
                    if isinstance(rew["usage"].get("eval_count"), (int, float))
                    and isinstance(rew["usage"].get("eval_seconds"), (int, float))
                    and rew["usage"]["eval_seconds"] > 0
                    else None
                ),
                "source": "capability/bank/rewrite.json (1 sample)",
                "measured_at": now_iso(),
                "raw_dir": str(model_dir),
                "calibrated": True,
                "details": rew_score,
            })

            log_prompt = dev_log["instruction"] + "\n\n日志：\n" + dev_log["log"]
            log = probe.chat(log_prompt, num_predict=160, keep_alive="10m")
            _save_probe(model_dir, "dev_log", log)
            log_score = score_log(log["content"], dev_log)
            update_test(store, model, "log_localization", {
                "correct": log_score["correct"],
                "answer": log_score["answer"],
                "expected": log_score["expected"],
                "samples": 1,
                "seconds": log["wall_seconds"],
                "prompt_tokens": log["usage"].get("prompt_eval_count"),
                "output_tokens": log["usage"].get("eval_count"),
                "source": "capability/bank/dev_log.json (1 sample)",
                "measured_at": now_iso(),
                "raw_dir": str(model_dir),
                "calibrated": True,
                "details": log_score,
            })
            runtime = probe.runtime_state()
            _runtime_update(store, model, runtime)
            results[model] = {
                "classification": cls_score,
                "rewrite": rew_score,
                "log_localization": log_score,
                "runtime": runtime,
            }
        except Exception as exc:  # noqa: BLE001
            results[model] = {"error": f"{type(exc).__name__}: {exc}"}
    return results


def run_context_suite(store: dict, config: dict, models: list[str], outdir: Path) -> dict:
    template = load_json(CONTEXT_TEMPLATE)
    levels = [int(x) for x in template.get("levels_chars") or [1500, 5000, 10000]]
    positions = list(template.get("positions") or ["start", "mid", "end"])
    over = int(template.get("over_level_chars") or 0)
    jobs = [(level, position) for level in levels for position in positions]
    if over:
        jobs.append((over, "end"))
    results = {}
    sid = local_service_id(config)
    for model in models:
        record = model_record(store, model, sid)
        if not record:
            results[model] = {"error": "model not discovered"}
            continue
        probe = make_probe(config, model)
        model_dir = outdir / model.replace(":", "_").replace("/", "_")
        rows = []
        try:
            for level, position in jobs:
                material = make_context_text(template, level, position)
                probe_result = probe.chat(material["prompt"], num_predict=256, keep_alive="10m")
                _save_probe(model_dir, f"context_{level}_{position}", probe_result)
                score = score_context(probe_result["content"], template["target_answer"])
                usage = probe_result["usage"]
                truncated, truncation_note = _truncation(usage, len(material["prompt"]), probe.num_ctx)
                output_exhausted = bool(
                    usage.get("done_reason") == "length"
                    or (usage.get("eval_count") is not None and usage.get("eval_count") >= 256)
                )
                row = {
                    "level_chars": level,
                    "position": position,
                    "input_chars": len(material["prompt"]),
                    "target_char_index": material["target_char_index"],
                    "prompt_eval_count": usage.get("prompt_eval_count"),
                    "eval_count": usage.get("eval_count"),
                    "num_ctx": probe.num_ctx,
                    "num_predict": 256,
                    "truncated": truncated,
                    "truncation_note": truncation_note,
                    "output_space_exhausted": output_exhausted,
                    "done_reason": usage.get("done_reason"),
                    "answer": score["answer"],
                    "expected": score["expected"],
                    "correct": score["correct"],
                    "seconds": probe_result["wall_seconds"],
                    "prompt_eval_seconds": usage.get("prompt_eval_seconds"),
                    "eval_seconds": usage.get("eval_seconds"),
                    "error": probe_result.get("error"),
                    "status": ("rejected_before_eval" if probe_result.get("error") and usage.get("prompt_eval_count") is None else "evaluated"),
                    "raw_dir": str(model_dir),
                }
                rows.append(row)
            # A level is reliable only if all tested positions at that level pass.
            reliable = 0
            tested_max = 0
            for level in levels:
                level_rows = [r for r in rows if r["level_chars"] == level and r["position"] in positions]
                if len(level_rows) == len(positions) and all(r["correct"] and r["truncated"] is not True and not r["output_space_exhausted"] for r in level_rows):
                    reliable = max(reliable, max(int(r["prompt_eval_count"] or 0) for r in level_rows))
            for row in rows:
                tested_max = max(tested_max, int(row["prompt_eval_count"] or 0))
            position_summary = {}
            for position in positions + (["end_over"] if over else []):
                selected = [r for r in rows if r["position"] == ("end" if position == "end_over" else position)]
                if position == "end_over":
                    selected = [r for r in rows if r["level_chars"] == over and r["position"] == "end"]
                position_summary[position] = {
                    "tested": len(selected),
                    "correct": sum(1 for r in selected if r["correct"]),
                    "truncated_true": sum(1 for r in selected if r["truncated"] is True),
                }
            update_test(store, model, "context", {
                "tested_max_input_tokens": tested_max,
                "reliable_max_input_tokens": reliable,
                "levels_chars": levels,
                "over_level_chars": over or None,
                "positions": positions,
                "position_summary": position_summary,
                "rows": rows,
                "samples": len(rows),
                "rejected_before_eval": sum(1 for r in rows if r.get("status") == "rejected_before_eval"),
                "source": "capability/context/template.json",
                "measured_at": now_iso(),
                "note": "reliable range is the highest full-position level that passed without detected truncation/output exhaustion; beyond that is unknown",
            })
            runtime = probe.runtime_state()
            _runtime_update(store, model, runtime)
            results[model] = {"tested_max_input_tokens": tested_max, "reliable_max_input_tokens": reliable, "rows": len(rows)}
        except Exception as exc:  # noqa: BLE001
            results[model] = {"error": f"{type(exc).__name__}: {exc}"}
    return results


def _extract_file_output(content: str, filename: str) -> tuple[str | None, dict]:
    value, _, note = extract_json(content)
    if not isinstance(value, dict):
        return None, {"format": "not_json", "note": note}
    files = value.get("files")
    if not isinstance(files, dict):
        return None, {"format": "missing_files", "note": note}
    text = files.get(filename)
    if not isinstance(text, str):
        return None, {"format": "missing_file", "note": note}
    return text, {"format": "ok", "note": note}


def run_dev_suite(store: dict, config: dict, models: list[str], outdir: Path, structure_only: bool = False) -> dict:
    source_files = {
        "calc.py": (DEV_PROJECT / "calc.py").read_text(encoding="utf-8"),
        "test_calc.py": (DEV_PROJECT / "test_calc.py").read_text(encoding="utf-8"),
        "README.md": (DEV_PROJECT / "README.md").read_text(encoding="utf-8"),
    }
    prompt = (
        "你在一个隔离的小项目中工作。读取下面的文件，按 README 的需求修复 calc.py。"
        "只修改 calc.py，不改测试，不改变 apply_discount 的签名。"
        "只输出 JSON 对象，格式为 {\"files\":{\"calc.py\":\"<完整修正后的文件内容>\"}}，不要 Markdown 围栏。\n\n"
        + "\n\n".join(f"===== {name} =====\n{text}" for name, text in source_files.items())
    )
    results = {}
    sid = local_service_id(config)
    for model in models:
        record = model_record(store, model, sid)
        if not record:
            results[model] = {"error": "model not discovered"}
            continue
        probe = make_probe(config, model)
        model_dir = outdir / model.replace(":", "_").replace("/", "_")
        try:
            probe_result = probe.chat(prompt, num_predict=1200, keep_alive="10m")
            _save_probe(model_dir, "dev_edit", probe_result)
            file_text, structure = _extract_file_output(probe_result["content"], "calc.py")
            structural = False
            test_stdout = ""
            test_stderr = ""
            semantic = None
            test_returncode = None
            if file_text is not None:
                try:
                    ast.parse(file_text)
                    structural = "def apply_discount(" in file_text
                except SyntaxError as exc:
                    structural = False
                    structure["syntax_error"] = str(exc)
            validation_policy = "static-v1"
            if structural and not structure_only:
                isolation_ok, isolation_reason = isolated_available(config)
                if not isolation_ok:
                    test_stderr = isolation_reason
                else:
                    with tempfile.TemporaryDirectory(prefix="lcr-dev-") as tmp:
                        tmp_path = Path(tmp)
                        shutil.copy(DEV_PROJECT / "test_calc.py", tmp_path / "test_calc.py")
                        _write(tmp_path / "calc.py", file_text)
                        semantic, returncode, stdout, stderr = run_tests(config, tmp_path)
                        test_returncode = returncode
                        test_stdout = stdout
                        test_stderr = stderr
                        validation_policy = "isolated-v1"
            if structure_only:
                validation_policy = "static-v1"
            previous = metric(store, model, "dev_edit") or {}
            history = list(previous.get("history") or [])
            if not history and previous.get("tested"):
                history.append({
                    "format_pass": previous.get("format_pass", previous.get("structural_pass")),
                    "structural_pass": previous.get("structural_pass"),
                    "semantic_pass": previous.get("semantic_pass"),
                    "end_to_end": previous.get("end_to_end", previous.get("semantic_pass")),
                    "seconds": previous.get("seconds"),
                    "source": previous.get("source"),
                    "measured_at": previous.get("measured_at"),
                })
            history.append({
                "format_pass": file_text is not None,
                "structural_pass": structural,
                "semantic_pass": semantic,
                "end_to_end": bool(structural and semantic is True),
                "validation_policy": validation_policy,
                "seconds": probe_result["wall_seconds"],
                "raw_dir": str(model_dir),
                "measured_at": now_iso(),
            })
            semantic_attempts = [
                h for h in history
                if h.get("semantic_pass") is not None and h.get("validation_policy") == "isolated-v1"
            ]
            semantic_rate = (
                sum(1 for h in semantic_attempts if h.get("semantic_pass") is True) / len(semantic_attempts)
                if semantic_attempts else None
            )
            format_rate = sum(1 for h in history if h.get("format_pass") is True) / len(history)
            structural_rate = sum(1 for h in history if h.get("structural_pass") is True) / len(history)
            isolated_history = [h for h in history if h.get("validation_policy") == "isolated-v1"]
            end_to_end_rate = (
                sum(1 for h in isolated_history if h.get("end_to_end") is True) / len(isolated_history)
                if isolated_history else 0.0
            )
            update_test(store, model, "dev_edit", {
                "tested": True,
                "structure_only": structure_only,
                "format_pass": file_text is not None,
                "format_pass_rate": round(format_rate, 4),
                "structural_pass": bool(structural_rate == 1.0),
                "structural_pass_rate": round(structural_rate, 4),
                "semantic_pass": (True if semantic_rate == 1.0 else (False if semantic_rate is not None else None)) if validation_policy == "isolated-v1" else None,
                "semantic_pass_rate": (round(semantic_rate, 4) if semantic_rate is not None else None) if validation_policy == "isolated-v1" else None,
                "end_to_end": bool(validation_policy == "isolated-v1" and structural and semantic is True),
                "end_to_end_pass_rate": round(end_to_end_rate, 4),
                "semantic_unknown": None if semantic is not None else True,
                "semantic_verified": semantic is not None,
                "validation_policy": validation_policy,
                "samples": len(history),
                "seconds": probe_result["wall_seconds"],
                "prompt_tokens": probe_result["usage"].get("prompt_eval_count"),
                "output_tokens": probe_result["usage"].get("eval_count"),
                "source": "capability/dev_project (calc.py + independent test_calc.py)",
                "measured_at": now_iso(),
                "raw_dir": str(model_dir),
                "structure": structure,
                "test_returncode": test_returncode,
                "test_stdout": test_stdout[-4000:],
                "test_stderr": test_stderr[-4000:],
                "history": history,
            })
            results[model] = {
                "structural_pass": structural,
                "semantic_pass": semantic,
                "seconds": probe_result["wall_seconds"],
                "test_returncode": test_returncode,
            }
        except Exception as exc:  # noqa: BLE001
            results[model] = {"error": f"{type(exc).__name__}: {exc}"}
    return results


def run_all(config: dict, store: dict, models: list[str], outdir: Path,
            quick: bool = True, context: bool = True, dev: bool = False,
            structure_only: bool = False) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    result = {"started_at": now_iso(), "models": models, "outdir": str(outdir), "quick": {}, "context": {}, "dev": {}}
    if quick:
        result["quick"] = run_quick_suite(store, config, models, outdir)
    if context:
        result["context"] = run_context_suite(store, config, models, outdir)
    if dev:
        result["dev"] = run_dev_suite(store, config, models, outdir, structure_only=structure_only)
    result["ended_at"] = now_iso()
    return result

