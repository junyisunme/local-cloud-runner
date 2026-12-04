from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr.acceptance import acceptance_preflight, validate
from lcr.config import load_config
from lcr.executors import MockExecutor
from lcr.manifest import load_manifest
from lcr.planner import build_plan_bundle
from lcr.scheduler import Scheduler


def _task(manifest, task_id):
    return manifest.by_id[task_id]


class NoAnswerKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = load_manifest(ROOT / "fixtures" / "batch_a" / "manifest.json")
        cls.config = load_config()
        cls.config["cloud"]["provider"] = "openai"
        cls.config["cloud"]["openai"].update({"base_url": "https://example.invalid/v1", "model": "fake", "api_key": "test"})

    def test_classification_without_key_is_structural_review(self):
        task = _task(self.manifest, "classify-a")
        task.acceptance.pop("key_path", None)
        key = json.loads((ROOT / "fixtures" / "batch_a" / "keys" / "classify_key.json").read_text(encoding="utf-8"))
        output = json.dumps([{"id": k, "label": v} for k, v in key["answers"].items()], ensure_ascii=False)
        result = validate(task, output)
        self.assertTrue(result["passed"])
        self.assertTrue(result["requires_review"])
        self.assertIsNone(result["metrics"]["accuracy"])
        self.assertIsNone(result["metrics"]["correct"])
        self.assertFalse(result["metrics"]["semantic_verified"])
        self.assertTrue(result["metrics"]["id_complete"])
        self.assertTrue(result["metrics"]["labels_legal"])

    def test_classification_without_key_missing_id_is_a_concrete_error(self):
        task = _task(self.manifest, "classify-a")
        task.acceptance.pop("key_path", None)
        output = json.dumps([{"id": "A01", "label": "提取"}], ensure_ascii=False)
        result = validate(task, output)
        self.assertFalse(result["passed"])
        self.assertFalse(result["requires_review"])
        self.assertIsNone(result["metrics"]["accuracy"])
        self.assertTrue(result["metrics"]["missing_ids"])

    def test_qa_without_key_is_structural_review(self):
        task = _task(self.manifest, "qa-a")
        task.acceptance.pop("key_path", None)
        output = json.dumps({"answers": [
            {"id": "Q1", "answer": "12月14日，王主任尚未批准"},
            {"id": "Q2", "answer": "12,000 和 4,500"},
            {"id": "Q3", "answer": "60 人，消防上限"},
            {"id": "Q4", "answer": "只退 500"},
        ]}, ensure_ascii=False)
        result = validate(task, output)
        self.assertTrue(result["passed"])
        self.assertTrue(result["requires_review"])
        self.assertIsNone(result["metrics"]["accuracy"])
        self.assertFalse(result["metrics"]["semantic_verified"])

    def test_log_without_key_is_structural_review(self):
        import copy
        task = copy.deepcopy(_task(self.manifest, "qa-a"))
        task.type = "log_localization"
        task.acceptance = {"kind": "log_localization"}
        result = validate(task, '{"culprit":"E-204"}')
        self.assertTrue(result["passed"])
        self.assertTrue(result["requires_review"])
        self.assertIsNone(result["metrics"]["accuracy"])

    def test_explicit_missing_key_is_config_error_before_executor(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "missing-key",
                "tasks": [{
                    "id": "x", "type": "classification", "title": "x",
                    "instruction": "x", "material": {"text": "x"},
                    "delivery": {"required_ids": ["X1"], "labels": ["提取"]},
                    "acceptance": {"kind": "classification", "key_path": "missing.json"},
                    "mock_output": '[{"id":"X1","label":"提取"}]',
                }],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            task = manifest.tasks[0]
            pre = acceptance_preflight(task)
            self.assertFalse(pre["ok"])
            self.assertIn("not found", pre["error"])
            config = load_config()
            config["scheduler"]["max_attempts"] = 2
            config["scheduler"]["max_escalations"] = 1
            plan = build_plan_bundle(manifest, config, allow_cloud=True)["modes"]["economy"]
            with tempfile.TemporaryDirectory() as out:
                scheduler = Scheduler(
                    manifest, plan, config,
                    MockExecutor(config, {"speed": 0.01}, "local"),
                    MockExecutor(config, {"speed": 0.01}, "cloud"),
                    Path(out),
                )
                result = scheduler.run()
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(result["tasks"][0]["status"], "failed")
        self.assertTrue(result["tasks"][0]["config_error"])
        self.assertEqual(result["tasks"][0]["attempts"], [])

    def test_missing_semantic_key_does_not_retry_or_escalate(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "manifest.json"
            output = json.dumps([{"id": "X1", "label": "提取"}], ensure_ascii=False)
            manifest_path.write_text(json.dumps({
                "batch_id": "no-key",
                "tasks": [{
                    "id": "x", "type": "classification", "title": "x",
                    "instruction": "x", "material": {"text": "x"},
                    "delivery": {"required_ids": ["X1"], "labels": ["提取"]},
                    "acceptance": {"kind": "classification"},
                    "mock_output": output,
                }],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            config = self.config
            config["scheduler"]["max_attempts"] = 3
            config["scheduler"]["max_escalations"] = 2
            plan = build_plan_bundle(manifest, config, allow_cloud=True)["modes"]["economy"]
            with tempfile.TemporaryDirectory() as out:
                scheduler = Scheduler(
                    manifest, plan, config,
                    MockExecutor(config, {"speed": 0.01}, "local"),
                    MockExecutor(config, {"speed": 0.01}, "cloud"),
                    Path(out),
                )
                result = scheduler.run()
        task = result["tasks"][0]
        self.assertEqual(result["exit_code"], 3)
        self.assertEqual(task["status"], "needs_review")
        self.assertEqual(len(task["attempts"]), 1)
        self.assertEqual(task["cloud_calls"], 0)
        self.assertIsNone(task["final_validation"]["metrics"]["accuracy"])
        from lcr.reporting import render_run_console, render_run_markdown
        self.assertIn("structural pass; semantic unverified", render_run_markdown(result))
        self.assertIn("structural pass; semantic unverified", render_run_console(result))


if __name__ == "__main__":
    unittest.main(verbosity=2)
