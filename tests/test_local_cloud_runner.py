from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr.acceptance import validate
from lcr.config import load_config
from lcr.manifest import load_manifest
from lcr.planner import build_plan_bundle


def fixture_manifest(name: str):
    return load_manifest(ROOT / "fixtures" / name / "manifest.json")


def planner_config():
    c = load_config()
    c["cloud"]["provider"] = "openai"
    c["cloud"]["openai"].update({
        "base_url": "https://example.invalid/v1",
        "model": "fake-cloud",
        "api_key": "test-only-key",
        "api_key_env": "LCR_TEST_CLOUD_KEY",
    })
    return c


class AcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest_a = fixture_manifest("batch_a")
        cls.manifest_b = fixture_manifest("batch_b")

    def test_classification_exact_output_passes(self):
        task = self.manifest_a.by_id["classify-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        output = json.dumps([{"id": k, "label": v} for k, v in key["answers"].items()], ensure_ascii=False)
        result = validate(task, output)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["metrics"]["accuracy"], 1.0)
        self.assertTrue(result["metrics"]["id_complete"])
        self.assertTrue(result["metrics"]["labels_legal"])

    def test_classification_missing_id_fails(self):
        task = self.manifest_a.by_id["classify-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        rows = [{"id": k, "label": v} for k, v in key["answers"].items()][:-1]
        result = validate(task, json.dumps(rows, ensure_ascii=False))
        self.assertFalse(result["passed"])
        self.assertFalse(result["metrics"]["id_complete"])
        self.assertEqual(len(result["metrics"]["missing_ids"]), 1)

    def test_classification_illegal_label_fails(self):
        task = self.manifest_a.by_id["classify-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        rows = [{"id": k, "label": v} for k, v in key["answers"].items()]
        rows[0]["label"] = "其他"
        result = validate(task, json.dumps(rows, ensure_ascii=False))
        self.assertFalse(result["passed"])
        self.assertFalse(result["metrics"]["labels_legal"])

    def test_classification_fenced_json_is_cleaned_locally(self):
        task = self.manifest_a.by_id["classify-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        rows = [{"id": k, "label": v} for k, v in key["answers"].items()]
        output = "结果如下：\n```json\n" + json.dumps(rows, ensure_ascii=False) + "\n```\n"
        result = validate(task, output)
        self.assertTrue(result["passed"])
        self.assertTrue(result["used_cleanup"])
        self.assertIn("markdown", result["cleanup_note"])

    def test_qa_critical_failure_even_with_correct_date(self):
        task = self.manifest_a.by_id["qa-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        answer = json.loads(key["mock_answer"])
        answer["answers"][0]["answer"] = "活动12月14日，批准人是王主任，已经批准。"
        result = validate(task, json.dumps(answer, ensure_ascii=False))
        self.assertFalse(result["passed"])
        self.assertIn("Q1", result["metrics"]["critical_failures"])
        self.assertEqual(result["score"], 3.0)

    def test_qa_wrong_deposit_conclusion_fails(self):
        task = self.manifest_a.by_id["qa-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        answer = json.loads(key["mock_answer"])
        answer["answers"][3]["answer"] = "提前2天取消可以退1000元押金。"
        result = validate(task, json.dumps(answer, ensure_ascii=False))
        self.assertFalse(result["passed"])
        self.assertIn("Q4", result["metrics"]["critical_failures"])

    def test_qa_number_present_but_wrong_conclusion_scores_low(self):
        task = self.manifest_a.by_id["qa-a"]
        key = json.loads(Path(task.acceptance["key_path"]).read_text(encoding="utf-8"))
        answer = json.loads(key["mock_answer"])
        answer["answers"][2]["answer"] = "预计80人，所以按80人准备。"
        result = validate(task, json.dumps(answer, ensure_ascii=False))
        self.assertFalse(result["passed"])
        self.assertEqual(result["score"], 3.0)


class PlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = planner_config()
        cls.a = fixture_manifest("batch_a")
        cls.b = fixture_manifest("batch_b")

    def test_batch_a_modes_are_not_forced_to_differ(self):
        bundle = build_plan_bundle(self.a, self.config)
        eco = bundle["modes"]["economy"]
        fast = bundle["modes"]["fast"]
        balanced = bundle["modes"]["balanced"]
        self.assertEqual(eco["selection"]["classify-a"], "local")
        self.assertEqual(eco["selection"]["qa-a"], "cloud")
        self.assertEqual(fast["selection"], {"classify-a": "cloud", "qa-a": "cloud"})
        self.assertEqual(balanced["selection"]["classify-a"], "local")
        self.assertEqual(bundle["meta"]["planning_cloud_calls"], 0)
        self.assertLess(eco["estimated"]["quota_proxy"], fast["estimated"]["quota_proxy"])

    def test_batch_b_economy_queues_local(self):
        bundle = build_plan_bundle(self.b, self.config)
        eco = bundle["modes"]["economy"]
        self.assertEqual(eco["selection"]["classify-b1"], "local")
        self.assertEqual(eco["selection"]["classify-b2"], "local")
        self.assertEqual(eco["selection"]["classify-b3"], "local")
        self.assertEqual(eco["selection"]["qa-b"], "cloud")
        self.assertGreater(eco["estimated"]["wall_seconds"], bundle["modes"]["fast"]["estimated"]["wall_seconds"])
        self.assertLess(eco["estimated"]["quota_proxy"], bundle["modes"]["fast"]["estimated"]["quota_proxy"])

    def test_balanced_tolerance_changes_plan(self):
        tight = build_plan_bundle(self.b, self.config, extra_wait=5)
        loose = build_plan_bundle(self.b, self.config, extra_wait=30)
        self.assertEqual(tight["modes"]["balanced"]["selection"]["classify-b1"], "cloud")
        self.assertEqual(loose["modes"]["balanced"]["selection"]["classify-b1"], "local")
        self.assertLess(tight["modes"]["balanced"]["estimated"]["quota_proxy"],
                        tight["modes"]["fast"]["estimated"]["quota_proxy"])
        self.assertLessEqual(tight["modes"]["balanced"]["estimated"]["wall_seconds"],
                             tight["comparisons"]["fastest_wall_seconds"] + 5.0)
        self.assertLessEqual(loose["modes"]["balanced"]["estimated"]["wall_seconds"],
                             loose["comparisons"]["fastest_wall_seconds"] + 30.0)

    def test_all_cloud_baseline_has_known_usage(self):
        bundle = build_plan_bundle(self.a, self.config)
        usage = bundle["all_cloud_baseline"]["estimated"]["cloud_usage"]
        self.assertEqual(usage["new_input"], 2570.0)
        self.assertEqual(usage["output"], 2206.0)
        self.assertEqual(usage["cache_read"], 11776.0)
        self.assertEqual(bundle["all_cloud_baseline"]["estimated"]["cash_amount"], "unknown")

    def test_no_feasible_plan_is_reported_as_review(self):
        # A tiny local-only task with an impossible local quality gate and a
        # cloud route quality below the gate must not silently pass.
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "key.json").write_text(json.dumps({"labels": ["提取"], "answers": {"X1": "提取"}}), encoding="utf-8")
            manifest_path = tmp / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "impossible",
                "tasks": [{
                    "id": "x",
                    "type": "qa",
                    "title": "x",
                    "instruction": "x",
                    "material": {"text": "x"},
                    "delivery": {"answers": ["Q1"], "min_score": 1},
                    "acceptance": {"kind": "qa", "key_path": "key.json"},
                    "min_quality": 1.1,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            bundle = build_plan_bundle(manifest, self.config)
            # qa key is intentionally classification-shaped -> no QA checks;
            # the fallback must be flagged for review, not reported as clean.
            self.assertTrue(bundle["modes"]["economy"]["requires_review"])

    def test_unknown_type_defaults_to_cloud_and_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            manifest_path = tmp / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "unknown",
                "tasks": [{
                    "id": "u",
                    "type": "mystery",
                    "title": "unknown",
                    "instruction": "do it",
                    "material": {"text": "x"},
                    "acceptance": {"kind": "unknown"},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            bundle = build_plan_bundle(manifest, self.config)
            mode = bundle["modes"]["economy"]
            self.assertEqual(mode["selection"]["u"], "cloud")
            self.assertTrue(mode["requires_review"])


class SchedulerTests(unittest.TestCase):
    def _run(self, manifest_name: str, mode: str, extra_wait=None):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler

        manifest = fixture_manifest(manifest_name)
        config = planner_config()
        config["scheduler"]["max_attempts"] = 1
        config["scheduler"]["max_escalations"] = 0
        bundle = build_plan_bundle(manifest, config, extra_wait=extra_wait)
        plan = bundle["modes"][mode]
        timings = json.loads((ROOT / "fixtures" / "mock" / "timings.json").read_text(encoding="utf-8"))
        timings["speed"] = 0.01
        out = Path(tempfile.mkdtemp(prefix="lcr-test-"))
        scheduler = Scheduler(
            manifest, plan, config,
            MockExecutor(config, timings, "local"),
            MockExecutor(config, timings, "cloud"),
            out,
        )
        result = scheduler.run()
        return result, out

    def test_local_queue_has_no_overlapping_local_execution(self):
        result, _ = self._run("batch_b", "economy")
        self.assertEqual(result["exit_code"], 0)
        local = [t for t in result["tasks"] if t["final_route"] == "local"]
        self.assertEqual(len(local), 3)
        # Check local task execution intervals do not overlap.
        intervals = []
        for task in local:
            start = task["attempts"][0]["started_at"]
            end = task["attempts"][-1]["ended_at"]
            intervals.append((start, end))
        from datetime import datetime
        for i in range(len(intervals)):
            for j in range(i + 1, len(intervals)):
                a0, a1 = map(datetime.fromisoformat, intervals[i])
                b0, b1 = map(datetime.fromisoformat, intervals[j])
                overlap = max(0, (min(a1, b1) - max(a0, b0)).total_seconds())
                self.assertLessEqual(overlap, 0.05)

    def test_fast_cloud_tasks_overlap(self):
        result, _ = self._run("batch_b", "fast")
        self.assertEqual(result["totals"]["cloud_calls"], 4)
        self.assertTrue(result["overlaps"]["any_overlap"], result["overlaps"])
        self.assertGreater(result["overlaps"]["max_overlap_seconds"], 0.0)

    def test_dependency_waits_for_predecessor_artifact(self):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            key_path = tmp / "key.json"
            key_path.write_text(json.dumps({"labels": ["提取"], "answers": {"X1": "提取"}}), encoding="utf-8")
            manifest_path = tmp / "manifest.json"
            base = {
                "type": "classification",
                "instruction": "给材料分类",
                "material": {"text": '[{"id":"X1","text":"从合同里抄出金额。"}]'},
                "delivery": {"required_ids": ["X1"], "labels": ["提取"], "min_accuracy": 1.0},
                "acceptance": {"kind": "classification", "key_path": str(key_path)},
                "size": {"items": 1},
            }
            manifest_path.write_text(json.dumps({
                "batch_id": "dep",
                "tasks": [
                    dict(base, id="first", title="first"),
                    dict(base, id="second", title="second", dependencies=["first"]),
                ],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            config = planner_config()
            bundle = build_plan_bundle(manifest, config)
            plan = bundle["modes"]["economy"]
            timings = {"speed": 0.01, "types": {"classification": {"local": 1.0, "cloud": 1.0}},
                       "cloud_usage": {"classification": [10, 5, 0]}}
            out = tmp / "out"
            scheduler = Scheduler(manifest, plan, config,
                                  MockExecutor(config, timings, "local"),
                                  MockExecutor(config, timings, "cloud"), out)
            result = scheduler.run()
            self.assertEqual(result["exit_code"], 0)
            first = next(t for t in result["tasks"] if t["task_id"] == "first")
            second = next(t for t in result["tasks"] if t["task_id"] == "second")
            from datetime import datetime
            self.assertGreaterEqual(
                datetime.fromisoformat(second["attempts"][0]["started_at"]),
                datetime.fromisoformat(first["attempts"][-1]["ended_at"]),
            )
            self.assertGreater(second["dependency_wait_seconds"], 0.0)

    def test_first_failure_preserved_and_retry_succeeds(self):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler
        manifest = load_manifest(ROOT / "fixtures" / "batch_a" / "manifest.json")
        config = planner_config()
        config["scheduler"]["max_attempts"] = 2
        config["scheduler"]["max_escalations"] = 0
        bundle = build_plan_bundle(manifest, config)
        plan = bundle["modes"]["economy"]
        timings = {"speed": 0.01, "types": {"classification": {"local": 1.0, "cloud": 1.0}},
                   "cloud_usage": {"classification": [10, 5, 0], "qa": [10, 5, 0]},
                   "fail_first_by_route": {"classify-a": {"local": 1}}}
        out = Path(tempfile.mkdtemp(prefix="lcr-retry-"))
        scheduler = Scheduler(manifest, plan, config,
                              MockExecutor(config, timings, "local"),
                              MockExecutor(config, timings, "cloud"), out)
        result = scheduler.run()
        task = next(t for t in result["tasks"] if t["task_id"] == "classify-a")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(task["status"], "success")
        self.assertEqual(len(task["attempts"]), 2)
        self.assertIsNotNone(task["first_failure"])
        self.assertEqual(task["first_failure"]["route"], "local")
        self.assertFalse(task["first_failure"]["passed"])

    def test_local_failure_escalates_to_cloud(self):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler
        manifest = load_manifest(ROOT / "fixtures" / "batch_a" / "manifest.json")
        config = planner_config()
        config["scheduler"]["max_attempts"] = 1
        config["scheduler"]["max_escalations"] = 1
        bundle = build_plan_bundle(manifest, config)
        plan = bundle["modes"]["economy"]
        timings = {"speed": 0.01, "types": {"classification": {"local": 1.0, "cloud": 1.0}},
                   "cloud_usage": {"classification": [10, 5, 0], "qa": [10, 5, 0]},
                   "fail_first_by_route": {"classify-a": {"local": 1}}}
        out = Path(tempfile.mkdtemp(prefix="lcr-escalate-"))
        scheduler = Scheduler(manifest, plan, config,
                              MockExecutor(config, timings, "local"),
                              MockExecutor(config, timings, "cloud"), out)
        result = scheduler.run()
        task = next(t for t in result["tasks"] if t["task_id"] == "classify-a")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(task["status"], "success")
        self.assertEqual(task["final_route"], "cloud")
        self.assertEqual(task["rework"]["escalations"], 1)
        self.assertEqual(task["cloud_calls"], 1)

    def test_local_only_never_escalates_even_with_cloud_available(self):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler
        manifest = load_manifest(ROOT / "fixtures" / "local_only" / "manifest.json")
        config = planner_config()
        config["scheduler"]["max_attempts"] = 1
        config["scheduler"]["max_escalations"] = 2
        plan = build_plan_bundle(manifest, config, allow_cloud=False)["modes"]["balanced"]
        timings = {
            "speed": 0.01,
            "types": {"classification": {"local": 1.0, "cloud": 1.0}},
            "fail_first_by_route": {"classify-local": {"local": 1}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            scheduler = Scheduler(
                manifest, plan, config,
                MockExecutor(config, timings, "local"),
                MockExecutor(config, timings, "cloud"), Path(tmp),
            )
            result = scheduler.run()
        task = result["tasks"][0]
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["cloud_calls"], 0)
        self.assertEqual(task["rework"]["escalations"], 0)

    def test_terminal_failure_exit_code_two(self):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler
        manifest = load_manifest(ROOT / "fixtures" / "batch_a" / "manifest.json")
        config = planner_config()
        config["scheduler"]["max_attempts"] = 1
        config["scheduler"]["max_escalations"] = 0
        bundle = build_plan_bundle(manifest, config)
        plan = bundle["modes"]["economy"]
        timings = {"speed": 0.01, "types": {"classification": {"local": 1.0, "cloud": 1.0}},
                   "cloud_usage": {"classification": [10, 5, 0], "qa": [10, 5, 0]},
                   "fail_first_by_route": {"classify-a": {"local": 1}}}
        out = Path(tempfile.mkdtemp(prefix="lcr-fail-"))
        scheduler = Scheduler(manifest, plan, config,
                              MockExecutor(config, timings, "local"),
                              MockExecutor(config, timings, "cloud"), out)
        result = scheduler.run()
        task = next(t for t in result["tasks"] if t["task_id"] == "classify-a")
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(len(task["attempts"]), 1)

    def test_unknown_type_run_needs_review_exit_three(self):
        from lcr.executors import MockExecutor
        from lcr.scheduler import Scheduler
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            manifest_path = tmp / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "unknown",
                "tasks": [{
                    "id": "u", "type": "mystery", "title": "unknown",
                    "instruction": "produce something",
                    "material": {"text": "x"},
                    "acceptance": {"kind": "unknown"},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            config = planner_config()
            bundle = build_plan_bundle(manifest, config)
            plan = bundle["modes"]["economy"]
            timings = {"speed": 0.01, "types": {"mystery": {"local": 1.0, "cloud": 1.0}}}
            out = tmp / "out"
            scheduler = Scheduler(manifest, plan, config,
                                  MockExecutor(config, timings, "local"),
                                  MockExecutor(config, timings, "cloud"), out)
            result = scheduler.run()
            self.assertEqual(result["exit_code"], 3)
            self.assertEqual(result["tasks"][0]["status"], "needs_review")


class TimeTests(unittest.TestCase):
    def test_parse_duration(self):
        from lcr.timeutil import parse_duration
        self.assertEqual(parse_duration("30s"), 30.0)
        self.assertEqual(parse_duration("2m"), 120.0)
        self.assertEqual(parse_duration("1h30m"), 5400.0)
        self.assertEqual(parse_duration("45"), 45.0)
        self.assertEqual(parse_duration("0s"), 0.0)
        self.assertIsNone(parse_duration(None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
