"""DAG scheduler with one local slot, configurable cloud slots, and acceptance."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path

from .acceptance import acceptance_preflight, validate
from .executors import AttemptResult
from .manifest import Manifest, Task
from .timeutil import now_iso, safe_round


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_json(path: Path, obj) -> None:
    _write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _sum_usage(attempts: list[dict], route: str | None = None) -> dict:
    rows = [a for a in attempts if route is None or a["route"] == route]
    vals = {"new_input": 0, "output": 0, "cache_read": 0}
    complete = True
    for row in rows:
        usage = row.get("usage") or {}
        for key in vals:
            value = usage.get(key)
            if value is None:
                complete = False
            else:
                vals[key] += int(value)
    return {
        "new_input": vals["new_input"] if complete else None,
        "output": vals["output"] if complete else None,
        "cache_read": vals["cache_read"] if complete else None,
        "usage_complete": complete,
    }


def _validation_feedback(validation: dict) -> str:
    errors = validation.get("errors") or []
    metrics = validation.get("metrics") or {}
    parts = list(errors)
    if metrics.get("wrong_labels"):
        parts.append(f"错误标签：{json.dumps(metrics['wrong_labels'], ensure_ascii=False)[:800]}")
    if metrics.get("critical_failures"):
        parts.append(f"关键判断失败：{metrics['critical_failures']}")
    if validation.get("cleanup_note"):
        parts.append(f"格式问题：{validation['cleanup_note']}")
    return "\n".join(parts)[:1800] or "输出未通过独立验收"


class Scheduler:
    def __init__(self, manifest: Manifest, plan: dict, config: dict, local_executor, cloud_executor, outdir: Path, script_executor=None):
        self.manifest = manifest
        self.plan = plan
        self.config = config
        self.local = local_executor
        self.cloud = cloud_executor
        self.script = script_executor
        self.outdir = Path(outdir)
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.local_slots = threading.Semaphore(max(1, int(config["scheduler"].get("local_concurrency", 1))))
        self.cloud_slots = threading.Semaphore(max(1, int(config["scheduler"].get("cloud_concurrency", config["cloud"].get("max_concurrency", 1)))))
        self._lock = threading.Lock()
        self.records: dict[str, dict] = {}

    def _semaphore(self, route: str):
        return self.cloud_slots if route == "cloud" else self.local_slots

    def _execute_attempt(self, task: Task, route: str, attempt_no: int, attempt_dir: Path,
                         dependency_text: str, feedback: str) -> tuple[dict, str]:
        if route == "script":
            executor = self.script
        else:
            executor = self.local if route == "local" else self.cloud
        if executor is None:
            raise RuntimeError(f"no executor configured for route {route}")
        sem = self._semaphore(route)
        queue_started = time.perf_counter()
        sem.acquire()
        queue_seconds = time.perf_counter() - queue_started
        started_perf = time.perf_counter()
        started_at = now_iso()
        try:
            result: AttemptResult = executor.execute(
                task, attempt=attempt_no, attempt_dir=attempt_dir,
                dependency_text=dependency_text, feedback=feedback,
            )
        except Exception as exc:  # noqa: BLE001 - a failed task is data, not a crash
            ended_at = now_iso()
            result = AttemptResult(
                output="",
                engine="unknown",
                route=route,
                model="unknown",
                started_at=started_at,
                ended_at=ended_at,
                wall_seconds=time.perf_counter() - started_perf,
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            sem.release()
        ended_perf = time.perf_counter()
        validation = validate(task, result.output, self.config, result.exit_code)
        _write_json(attempt_dir / "validation.json", validation)
        if validation.get("used_cleanup") and validation.get("cleaned_output") is not None:
            _write(attempt_dir / "output.cleaned.txt", validation["cleaned_output"])
        usage = result.usage_view()
        usage = {k: usage.get(k) for k in ("new_input", "output", "cache_read")} | {"source": usage.get("source")}
        attempt = {
            "attempt": attempt_no,
            "route": route,
            "engine": result.engine,
            "model": result.model,
            "started_at": result.started_at,
            "ended_at": result.ended_at,
            "queue_seconds": round(queue_seconds, 3),
            "exec_seconds": round(ended_perf - started_perf, 3),
            "reported_wall_seconds": round(result.wall_seconds, 3),
            "load_seconds": safe_round(result.load_seconds),
            "usage": usage,
            "raw_usage": result.usage_view().get("raw"),
            "validation": validation,
            "passed": bool(validation.get("passed")),
            "requires_review": bool(validation.get("requires_review")),
            "remote_state_unknown": bool(result.remote_state_unknown),
            "config_error": bool(validation.get("config_error")),
            "output": result.output,
            "error": result.error,
            "exit_code": result.exit_code,
            "http_status": (result.raw or {}).get("http_status"),
            "http_reason": (result.raw or {}).get("http_reason"),
            "session_id": result.session_id,
            "artifact_dir": str(attempt_dir),
            "output_path": str(attempt_dir / "output.txt"),
            "session_paths": result.paths,
        }
        _write_json(attempt_dir / "attempt.json", attempt)
        return attempt, started_at

    def _dependency_context(self, task: Task) -> tuple[str, float, list[str]]:
        parts: list[str] = []
        blocked: list[str] = []
        ready_started = time.perf_counter()
        for dep in task.dependencies:
            rec = self.records.get(dep)
            if rec is None or rec.get("status") != "success":
                blocked.append(dep)
                continue
            parts.append(f"[{dep}]\n{rec.get('final_output') or ''}")
        return "\n\n".join(parts), time.perf_counter() - ready_started, blocked

    def _run_task(self, task: Task, waited_for_dependencies: float = 0.0) -> dict:
        plan_assignment = self.plan.get("selection") or {}
        planned_route = plan_assignment.get(task.id, "cloud")
        task_dir = self.outdir / "tasks" / task.id
        task_dir.mkdir(parents=True, exist_ok=True)
        attempts: list[dict] = []
        escalations = 0
        format_cleaned = 0
        dependency_text, dependency_wait, blocked = self._dependency_context(task)
        if blocked:
            record = {
                "task_id": task.id,
                "type": task.type,
                "title": task.title,
                "planned_route": planned_route,
                "final_route": None,
                "status": "blocked",
                "attempts": [],
                "final_output": "",
                "final_validation": None,
                "quality": {},
                "rework": {"attempts": 0, "escalations": 0, "format_cleaned": 0},
                "queue_seconds": 0.0,
                "exec_seconds": 0.0,
                "load_seconds": None,
                "dependency_wait_seconds": round(waited_for_dependencies + dependency_wait, 3),
                "blocked_by": blocked,
                "cloud_calls": 0,
                "local_calls": 0,
                "cloud_usage": {"new_input": 0, "output": 0, "cache_read": 0, "usage_complete": True},
                "local_usage": {"new_input": 0, "output": 0, "cache_read": 0, "usage_complete": True},
                "error": f"dependency not successful: {blocked}",
                "artifact_dir": str(task_dir),
                "final_output_path": None,
            }
            _write_json(task_dir / "task.json", record)
            return record

        preflight = acceptance_preflight(task)
        if not preflight["ok"]:
            record = {
                "task_id": task.id,
                "type": task.type,
                "title": task.title,
                "planned_route": planned_route,
                "final_route": None,
                "status": "failed",
                "attempts": [],
                "final_output": "",
                "final_validation": None,
                "quality": {},
                "rework": {"attempts": 0, "escalations": 0, "format_cleaned": 0},
                "queue_seconds": 0.0,
                "exec_seconds": 0.0,
                "load_seconds": None,
                "dependency_wait_seconds": round(waited_for_dependencies + dependency_wait, 3),
                "cloud_calls": 0,
                "local_calls": 0,
                "cloud_usage": {"new_input": None, "output": None, "cache_read": None, "usage_complete": False},
                "local_usage": {"new_input": None, "output": None, "cache_read": None, "usage_complete": False},
                "config_error": True,
                "error": f"acceptance configuration error (executor not called): {preflight['error']}",
                "artifact_dir": str(task_dir),
                "final_output_path": None,
            }
            _write_json(task_dir / "task.json", record)
            return record

        route = planned_route
        max_attempts = max(1, int(self.config["scheduler"].get("max_attempts", 2)))
        max_escalations = max(0, int(self.config["scheduler"].get("max_escalations", 1)))
        attempt_no = 0
        final_validation = None
        feedback = ""
        while True:
            attempt_no += 1
            attempt_dir = task_dir / f"attempt_{attempt_no:02d}"
            attempt, _ = self._execute_attempt(task, route, attempt_no, attempt_dir, dependency_text, feedback)
            attempts.append(attempt)
            final_validation = attempt["validation"]
            if attempt["passed"]:
                break
            if attempt.get("remote_state_unknown"):
                # The remote request may have been accepted; retrying or
                # escalating can duplicate work. Stop here and report review.
                break
            if attempt["validation"].get("used_cleanup"):
                format_cleaned += 1
            same_route_attempts = sum(1 for a in attempts if a["route"] == route)
            if same_route_attempts < max_attempts:
                feedback = _validation_feedback(attempt["validation"])
                continue
            if route == "local" and escalations < max_escalations and self.plan.get("allow_cloud", True):
                escalations += 1
                route = "cloud"
                feedback = _validation_feedback(attempt["validation"])
                continue
            break

        final = attempts[-1] if attempts else None
        remote_unknown = any(a.get("remote_state_unknown") for a in attempts)
        status = "failed"
        if final and final["passed"]:
            status = "needs_review" if (final.get("requires_review") or task.type == "unknown") else "success"
        if remote_unknown:
            status = "needs_review"
        cloud_attempts = [a for a in attempts if a["route"] == "cloud"]
        local_attempts = [a for a in attempts if a["route"] == "local"]
        first_failure = next((a for a in attempts if not a["passed"]), None)
        record = {
            "task_id": task.id,
            "type": task.type,
            "title": task.title,
            "planned_route": planned_route,
            "final_route": final["route"] if final else None,
            "status": status,
            "attempts": attempts,
            "first_failure": first_failure,
            "final_output": final.get("output") if final else "",
            "final_validation": final_validation,
            "remote_state_unknown": remote_unknown,
            "quality": (final_validation or {}).get("metrics") or {},
            "rework": {
                "attempts": len(attempts),
                "escalations": escalations,
                "format_cleaned": format_cleaned,
                "retried": len(attempts) > 1,
            },
            "queue_seconds": round(sum(a["queue_seconds"] for a in attempts), 3),
            "exec_seconds": round(sum(a["exec_seconds"] for a in attempts), 3),
            "load_seconds": safe_round(sum((a.get("load_seconds") or 0) for a in attempts), 3) if attempts else None,
            "dependency_wait_seconds": round(waited_for_dependencies + dependency_wait, 3),
            "cloud_calls": len(cloud_attempts),
            "local_calls": len(local_attempts),
            "cloud_usage": _sum_usage(attempts, "cloud"),
            "local_usage": _sum_usage(attempts, "local"),
            "error": final.get("error") if final else None,
            "exit_code": final.get("exit_code") if final else None,
            "http_status": final.get("http_status") if final else None,
            "http_reason": final.get("http_reason") if final else None,
            "stdout_path": final.get("output_path") if final else None,
            "stderr_path": (final.get("session_paths") or {}).get("stderr") if final else None,
            "artifact_dir": str(task_dir),
            "final_output_path": str(task_dir / f"attempt_{len(attempts):02d}" / "output.txt"),
        }
        _write_json(task_dir / "task.json", record)
        # Avoid keeping multi-KB outputs in every parent record; dependency
        # prompts read final_output from this record during the same run.
        _write(task_dir / "final_output.txt", record["final_output"])
        return record

    def run(self) -> dict:
        t0 = time.perf_counter()
        run_started_at = now_iso()
        futures: dict[Future, Task] = {}
        with ThreadPoolExecutor(max_workers=max(4, len(self.manifest.tasks) + 2)) as pool:
            for task in self.manifest.tasks:
                # Wait for dependencies inside the worker; this preserves true
                # concurrency for independent tasks and avoids a global barrier.
                futures[pool.submit(self._run_after_dependencies, task)] = task
            for future in as_completed(futures):
                record = future.result()
                with self._lock:
                    self.records[record["task_id"]] = record
        wall = time.perf_counter() - t0
        run_ended_at = now_iso()

        ordered = [self.records[task.id] for task in self.manifest.tasks]
        status_counts = {
            "success": sum(1 for r in ordered if r["status"] == "success"),
            "needs_review": sum(1 for r in ordered if r["status"] == "needs_review"),
            "failed": sum(1 for r in ordered if r["status"] == "failed"),
            "blocked": sum(1 for r in ordered if r["status"] == "blocked"),
        }
        exits = 0
        if status_counts["failed"] or status_counts["blocked"]:
            exits = 2
        elif status_counts["needs_review"]:
            exits = 3
        cloud_attempts = [a for r in ordered for a in r["attempts"] if a["route"] == "cloud"]
        local_attempts = [a for r in ordered for a in r["attempts"] if a["route"] == "local"]
        cloud_usage = _sum_usage(cloud_attempts)
        local_usage = _sum_usage(local_attempts)
        timeline = [
            {
                "task_id": r["task_id"],
                "route": r["final_route"],
                "started_at": r["attempts"][0]["started_at"] if r["attempts"] else None,
                "ended_at": r["attempts"][-1]["ended_at"] if r["attempts"] else None,
                "queue_seconds": r["queue_seconds"],
                "exec_seconds": r["exec_seconds"],
            }
            for r in ordered
        ]
        overlaps = _pairwise_overlaps(ordered)
        return {
            "schema_version": "0.1",
            "batch_id": self.manifest.batch_id,
            "batch_title": self.manifest.title,
            "mode": self.plan.get("mode"),
            "started_at": run_started_at,
            "ended_at": run_ended_at,
            "wall_seconds": round(wall, 3),
            "exit_code": exits,
            "tasks": ordered,
            "timeline": timeline,
            "overlaps": overlaps,
            "totals": {
                "tasks": len(ordered),
                "status_counts": status_counts,
                "cloud_calls": len(cloud_attempts),
                "local_calls": len(local_attempts),
                "cloud_usage": cloud_usage,
                "local_usage": local_usage,
                "rework": {
                    "tasks_retried": sum(1 for r in ordered if r["rework"]["attempts"] > 1),
                    "escalations": sum(r["rework"]["escalations"] for r in ordered),
                    "format_cleaned": sum(r["rework"]["format_cleaned"] for r in ordered),
                    "extra_cloud_calls": sum(max(0, r["cloud_calls"] - (1 if r["planned_route"] == "cloud" else 0)) for r in ordered),
                },
                "queue_seconds": round(sum(r["queue_seconds"] for r in ordered), 3),
                "exec_seconds": round(sum(r["exec_seconds"] for r in ordered), 3),
                "max_overlap_seconds": overlaps["max_overlap_seconds"],
                "cash_amount": self.config["cost"].get("cash_amount", "unknown"),
                "cash_note": self.config["cost"].get("note", "unknown"),
            },
            "plan": self.plan,
            "planning_cloud_calls": 0,
            "actual_vs_planned": {
                "wall_seconds_planned": self.plan.get("estimated", {}).get("wall_seconds"),
                "wall_seconds_actual": round(wall, 3),
                "wall_seconds_delta": (
                    round(wall - self.plan["estimated"]["wall_seconds"], 3)
                    if self.plan.get("estimated", {}).get("wall_seconds") is not None else None
                ),
                "cloud_calls_planned": self.plan.get("estimated", {}).get("cloud_calls"),
                "cloud_calls_actual": len(cloud_attempts),
            },
        }

    def _run_after_dependencies(self, task: Task) -> dict:
        # Wait for all dependencies, then execute.  The future graph is a DAG
        # because load_manifest() rejects cycles.
        wait_started = time.perf_counter()
        for dep in task.dependencies:
            # The dep may not be in records yet if the future is still running;
            # spin is avoided by a small condition variable.
            while True:
                with self._lock:
                    rec = self.records.get(dep)
                if rec is not None:
                    break
                time.sleep(0.01)
        waited = time.perf_counter() - wait_started
        try:
            return self._run_task(task, waited)
        except Exception as exc:  # noqa: BLE001 - keep the batch result machine-readable
            task_dir = self.outdir / "tasks" / task.id
            record = {
                "task_id": task.id,
                "type": task.type,
                "title": task.title,
                "planned_route": (self.plan.get("selection") or {}).get(task.id),
                "final_route": None,
                "status": "failed",
                "attempts": [],
                "final_output": "",
                "final_validation": None,
                "quality": {},
                "rework": {"attempts": 0, "escalations": 0, "format_cleaned": 0},
                "queue_seconds": 0.0,
                "exec_seconds": 0.0,
                "load_seconds": None,
                "dependency_wait_seconds": 0.0,
                "cloud_calls": 0,
                "local_calls": 0,
                "cloud_usage": {"new_input": None, "output": None, "cache_read": None, "usage_complete": False},
                "local_usage": {"new_input": None, "output": None, "cache_read": None, "usage_complete": False},
                "error": f"{type(exc).__name__}: {exc}",
                "artifact_dir": str(task_dir),
                "final_output_path": None,
            }
            _write_json(task_dir / "task.json", record)
            return record


def _pairwise_overlaps(records: list[dict]) -> dict:
    from datetime import datetime
    pairs = []
    for i, a in enumerate(records):
        for b in records[i + 1:]:
            if not a["attempts"] or not b["attempts"]:
                continue
            a_start = datetime.fromisoformat(a["attempts"][0]["started_at"]).timestamp()
            a_end = datetime.fromisoformat(a["attempts"][-1]["ended_at"]).timestamp()
            b_start = datetime.fromisoformat(b["attempts"][0]["started_at"]).timestamp()
            b_end = datetime.fromisoformat(b["attempts"][-1]["ended_at"]).timestamp()
            overlap = max(0.0, min(a_end, b_end) - max(a_start, b_start))
            if overlap > 0:
                pairs.append({
                    "a": a["task_id"],
                    "b": b["task_id"],
                    "overlap_seconds": round(overlap, 3),
                })
    return {
        "pairs": pairs,
        "overlap_pairs": len(pairs),
        "max_overlap_seconds": round(max((p["overlap_seconds"] for p in pairs), default=0.0), 3),
        "any_overlap": bool(pairs),
    }
