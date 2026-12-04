from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr.capability import add_simulated_profile, capabilities_for_planner, update_test
from lcr.capability_report import render_capability_markdown
from lcr.config import load_config
from lcr.executors import MockExecutor, ScriptExecutor
from lcr.manifest import load_manifest
from lcr.planner import build_plan_bundle
from lcr.probes import (
    load_json,
    make_context_text,
    score_classification,
    score_context,
    score_log,
    score_rewrite,
)
from lcr.scheduler import Scheduler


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


class CapabilityMathTests(unittest.TestCase):
    def test_classification_scoring(self):
        bank = load_json(ROOT / "capability" / "bank" / "classification.json")
        rows = [{"id": key, "label": value} for key, value in bank["answers"].items()]
        result = score_classification(json.dumps(rows, ensure_ascii=False), bank)
        self.assertEqual(result["accuracy"], 1.0)
        self.assertTrue(result["id_complete"])
        self.assertTrue(result["labels_legal"])

    def test_rewrite_scoring(self):
        bank = load_json(ROOT / "capability" / "bank" / "rewrite.json")
        text = (
            "社区义诊定于3月18日上午9点至11点举行，由李医生负责。"
            "现场只接待前80名居民，消防核定上限为60人，因此按60人发号。"
            "血糖检测需空腹，糖尿病患者可优先。若3月16日前未完成场地消毒，活动顺延至3月25日。"
            "预算12,000元，其中耗材4,500元。请居民提前到场并遵守现场秩序。"
            "活动当天请携带身份证件，听从工作人员引导，保持通道畅通；如有行动不便的家人，可提前联系社区工作人员安排协助。"
            "请勿携带宠物进入活动区域，并看管好随身物品，照看好老人和儿童。"
            "本说明只用于本次活动，后续安排以社区最新通知为准。"
        )
        result = score_rewrite(text, bank)
        self.assertTrue(result["within_length"])
        self.assertEqual(result["score"], 1.0)
        self.assertTrue(result["passed"])

    def test_log_and_context_scoring(self):
        log_bank = load_json(ROOT / "capability" / "bank" / "dev_log.json")
        self.assertTrue(score_log('{"culprit":"E-204"}', log_bank)["correct"])
        self.assertFalse(score_log('{"culprit":"E-198"}', log_bank)["correct"])
        context_bank = load_json(ROOT / "capability" / "context" / "template.json")
        self.assertTrue(score_context('{"answer":"R-204"}', context_bank["target_answer"])["correct"])
        self.assertFalse(score_context('{"answer":"R-198"}', context_bank["target_answer"])["correct"])

    def test_context_places_target_at_all_positions(self):
        bank = load_json(ROOT / "capability" / "context" / "template.json")
        for position in ("start", "mid", "end"):
            material = make_context_text(bank, 3000, position)
            self.assertIn(bank["target_line"], material["prompt"])
            self.assertGreaterEqual(material["target_char_index"], 0)
            self.assertTrue(material["stale_included"])
            self.assertTrue(material["cascade_included"])


class CapabilityPlannerTests(unittest.TestCase):
    def test_run_default_mode_is_balanced(self):
        from lcr.cli import build_parser
        args = build_parser().parse_args(["run", "--manifest", "x.json"])
        self.assertEqual(args.mode, "balanced")

    def test_simulated_high_capability_local_profile_changes_plan(self):
        config = planner_config()
        store = {}
        add_simulated_profile(store, "sim-32b")
        manifest = load_manifest(ROOT / "fixtures" / "batch_c" / "hybrid.json")
        bundle = build_plan_bundle(manifest, config, local_model="sim-32b", capability_store=store)
        economy = bundle["modes"]["economy"]
        fast = bundle["modes"]["fast"]
        self.assertEqual(economy["selection"], {"dev-task": "local", "log-task": "local"})
        self.assertEqual(fast["selection"]["dev-task"], "local")
        self.assertTrue(any("SIMULATED" in note for note in economy["evidence_notes"]))
        self.assertTrue(bundle["meta"]["capability_models"]["sim-32b"]["simulated"])
        caps = capabilities_for_planner(store, "sim-32b")
        self.assertTrue(caps["simulated"])
        self.assertTrue(caps["qualifications"]["dev_edit_semantic"])

    def test_local_4b_dev_edit_stays_cloud_when_capability_says_failed(self):
        config = planner_config()
        store = {
            "models": {
                "qwen3.5:4b": {
                    "tests": {
                        "dev_edit": {"structural_pass": False, "semantic_pass": None, "semantic_pass_rate": 0.5, "seconds": 5.8, "samples": 2},
                        "log_localization": {"correct": True, "seconds": 0.3, "samples": 1},
                    },
                    "qualifications": {},
                }
            }
        }
        manifest = load_manifest(ROOT / "fixtures" / "batch_c" / "hybrid.json")
        bundle = build_plan_bundle(manifest, config, capability_store=store)
        self.assertEqual(bundle["modes"]["balanced"]["selection"]["dev-task"], "cloud")
        self.assertEqual(bundle["modes"]["balanced"]["selection"]["log-task"], "local")

    def test_cloud_dependency_on_local_artifact_has_overhead(self):
        from lcr.estimation import build_options
        from lcr.planner import schedule_assignment
        config = planner_config()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            manifest_path = tmp / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "dep",
                "tasks": [
                    {"id": "local-first", "type": "classification", "title": "first",
                     "instruction": "x", "material": {"text": "x"},
                     "delivery": {"required_ids": ["X1"], "labels": ["提取"]},
                     "acceptance": {"kind": "classification"}},
                    {"id": "cloud-second", "type": "log_localization", "title": "second",
                     "instruction": "x", "material": {"text": "x"},
                     "acceptance": {"kind": "log_localization"},
                     "dependencies": ["local-first"]},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            manifest = load_manifest(manifest_path)
            options = {task.id: build_options(task, config) for task in manifest.tasks}
            rows, _ = schedule_assignment(manifest, {"local-first": "local", "cloud-second": "cloud"}, options, config)
        cloud = next(row for row in rows if row["task_id"] == "cloud-second")
        self.assertEqual(cloud["dependency_artifact_tokens"], 400)
        self.assertEqual(cloud["dependency_artifact_seconds"], 0.5)


class CapabilityAcceptanceTests(unittest.TestCase):
    def test_dev_edit_structure_only_does_not_claim_semantic_pass(self):
        from lcr.acceptance import validate
        manifest = load_manifest(ROOT / "fixtures" / "batch_c" / "foreground.json")
        task = manifest.by_id["dev-task"]
        task.acceptance["structure_only"] = True
        source = (ROOT / "fixtures" / "dev_task" / "stats.py").read_text(encoding="utf-8")
        output = json.dumps({"files": {"stats.py": source}}, ensure_ascii=False)
        result = validate(task, output)
        self.assertTrue(result["passed"])
        self.assertTrue(result["requires_review"])
        self.assertIsNone(result["metrics"]["semantic_pass"])

    def test_dev_edit_default_is_static_only(self):
        from lcr.acceptance import validate
        manifest = load_manifest(ROOT / "fixtures" / "batch_c" / "foreground.json")
        task = manifest.by_id["dev-task"]
        source = (
            "def summarize_counts(rows):\n"
            "    counts = {}\n"
            "    for row in rows:\n"
            "        label = row.get('label')\n"
            "        if not label:\n"
            "            continue\n"
            "        counts[label] = counts.get(label, 0) + 1\n"
            "    return dict(sorted(counts.items()))\n"
        )
        output = json.dumps({"files": {"stats.py": source}}, ensure_ascii=False)
        result = validate(task, output, planner_config())
        self.assertTrue(result["passed"], result)
        self.assertTrue(result["requires_review"])
        self.assertIsNone(result["metrics"]["semantic_pass"])
        self.assertFalse(result["metrics"]["semantic_verified"])

    def test_dev_edit_rejects_path_escape_and_protected_test_file(self):
        from lcr.acceptance import validate
        manifest = load_manifest(ROOT / "fixtures" / "batch_c" / "foreground.json")
        task = manifest.by_id["dev-task"]
        source = "def summarize_counts(rows):\n    return {}\n"
        task.delivery["files"] = ["../evil.py"]
        escaped = validate(task, json.dumps({"files": {"../evil.py": source}}), planner_config())
        self.assertFalse(escaped["passed"])
        self.assertTrue(any("escapes" in e or "protected" in e for e in escaped["errors"]))
        task.delivery["files"] = ["test_stats.py"]
        protected = validate(task, json.dumps({"files": {"test_stats.py": source}}), planner_config())
        self.assertFalse(protected["passed"])
        self.assertTrue(any("protected" in e for e in protected["errors"]))

    def test_script_task_uses_script_route(self):
        config = planner_config()
        manifest = load_manifest(ROOT / "fixtures" / "script_demo" / "manifest.json")
        bundle = build_plan_bundle(manifest, config)
        plan = bundle["modes"]["balanced"]
        self.assertEqual(plan["selection"], {"script-check": "script"})
        timings = {"speed": 0.01, "types": {}}
        with tempfile.TemporaryDirectory() as tmp:
            scheduler = Scheduler(
                manifest, plan, config,
                MockExecutor(config, timings, "local"),
                MockExecutor(config, timings, "cloud"), Path(tmp),
                script_executor=ScriptExecutor(config),
            )
            result = scheduler.run()
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["tasks"][0]["final_route"], "script")
        self.assertEqual(result["tasks"][0]["status"], "success")


class CapabilityReportTests(unittest.TestCase):
    def test_report_ends_with_three_answers(self):
        store = {}
        store["models"] = {"real-4b": {"name": "real-4b", "tests": {}, "qualifications": {}}}
        update_test(store, "real-4b", "classification", {"accuracy": 1.0, "samples": 12, "warm_seconds": 2.0})
        update_test(store, "real-4b", "log_localization", {"correct": True, "seconds": 0.3, "samples": 1})
        add_simulated_profile(store, "sim-32b")
        store["machine"] = {"hostname": "test", "os": {"platform": "test"}, "cpu": {"name": "cpu"}, "gpu": {"devices": []}, "ollama": {"version": "test"}}
        report = render_capability_markdown(store)
        self.assertIn("最后三句话", report)
        self.assertIn("最值得接", report)
        self.assertIn("应交给云端", report)
        self.assertIn("如果以后换成更强的本地模型", report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
