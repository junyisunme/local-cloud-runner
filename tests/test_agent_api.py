from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr import agent_api
from lcr.config import load_config
from lcr.plan_store import material_fingerprint, state_dir
from lcr.manifest import load_manifest


class AgentApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lcr-agent-")
        self.old_state = os.environ.get("LCR_STATE_DIR")
        os.environ["LCR_STATE_DIR"] = str(Path(self.tmp.name) / "state")
        self.manifest = str(ROOT / "fixtures" / "script_demo" / "manifest.json")

    def tearDown(self):
        if self.old_state is None:
            os.environ.pop("LCR_STATE_DIR", None)
        else:
            os.environ["LCR_STATE_DIR"] = self.old_state
        self.tmp.cleanup()

    def test_plan_then_run_then_duplicate_reuses_result(self):
        planned = agent_api.plan({"manifest": self.manifest, "local_only": True})
        self.assertEqual(planned["status"], "ok")
        plan_id = planned["plans"][2]["plan_id"]
        first = agent_api.run({"plan_id": plan_id})
        self.assertEqual(first["status"], "ok")
        self.assertFalse(first["cached"])
        self.assertEqual(first["cloud_calls"], 0)
        second = agent_api.run({"plan_id": plan_id})
        self.assertTrue(second["cached"])
        self.assertEqual(second["cloud_calls"], 0)

    def test_plan_ids_are_stable_for_same_inputs(self):
        first = agent_api.plan({"manifest": self.manifest, "local_only": True})
        second = agent_api.plan({"manifest": self.manifest, "local_only": True})
        self.assertEqual(
            [p["plan_id"] for p in first["plans"]],
            [p["plan_id"] for p in second["plans"]],
        )

    def test_material_change_blocks_execution(self):
        planned = agent_api.plan({"manifest": self.manifest, "local_only": True})
        plan_id = planned["plans"][2]["plan_id"]
        script = ROOT / "fixtures" / "script_demo" / "check.py"
        original = script.read_text(encoding="utf-8")
        try:
            script.write_text(original + "\n# changed\n", encoding="utf-8")
            result = agent_api.run({"plan_id": plan_id})
        finally:
            script.write_text(original, encoding="utf-8")
        self.assertEqual(result["status"], "material_changed")

    def test_endpoint_unavailable_is_reported_without_cloud_fallback(self):
        config = load_config()
        config["local"]["endpoint"] = "http://127.0.0.1:1/api/chat"
        config_path = Path(self.tmp.name) / "bad-endpoint.json"
        config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        planned = agent_api.plan({"manifest": str(ROOT / "fixtures" / "local_only" / "manifest.json"), "local_only": True, "config": str(config_path)})
        plan_id = planned["plans"][2]["plan_id"]
        result = agent_api.run({"plan_id": plan_id, "config": str(config_path)})
        self.assertEqual(result["status"], "local_endpoint_unavailable")

    def test_unknown_plan_id_is_reported(self):
        result = agent_api.run({"plan_id": "plan-does-not-exist"})
        self.assertEqual(result["status"], "plan_not_found")

    def test_started_but_unpersisted_run_is_remote_state_unknown(self):
        planned = agent_api.plan({"manifest": self.manifest, "local_only": True, "extra_wait": "1s"})
        plan_id = planned["plans"][2]["plan_id"]
        from lcr.plan_store import write_intent
        write_intent(plan_id, {"status": "running", "plan_id": plan_id})
        result = agent_api.run({"plan_id": plan_id})
        self.assertEqual(result["status"], "remote_state_unknown")
        self.assertIn("refusing automatic resend", result["error"])

    def test_material_fingerprint_changes(self):
        manifest = load_manifest(ROOT / "fixtures" / "script_demo" / "manifest.json")
        before = material_fingerprint(manifest)
        script = ROOT / "fixtures" / "script_demo" / "check.py"
        original = script.read_text(encoding="utf-8")
        try:
            script.write_text(original + "\n# probe\n", encoding="utf-8")
            after = material_fingerprint(manifest)
            self.assertNotEqual(before, after)
        finally:
            script.write_text(original, encoding="utf-8")

    def test_script_nonzero_exit_fails_and_blocks_dependency(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "fail.py").write_text(
                "import sys\nprint('E-204')\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
                encoding="utf-8",
            )
            (root / "dependent.py").write_text(
                "from pathlib import Path\nPath('dependent-ran.marker').write_text('ran', encoding='utf-8')\nprint('DEP')\n",
                encoding="utf-8",
            )
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "script-nonzero",
                "tasks": [
                    {
                        "id": "fail-script", "type": "script", "title": "fail",
                        "instruction": "run fail", "script": {"path": "fail.py"},
                        "acceptance": {"kind": "script", "stdout_contains": ["E-204"]},
                        "delivery": {},
                    },
                    {
                        "id": "dependent", "type": "script", "title": "dependent",
                        "instruction": "should not run", "script": {"path": "dependent.py"},
                        "acceptance": {"kind": "script", "stdout_contains": ["DEP"]},
                        "delivery": {}, "dependencies": ["fail-script"],
                    },
                ],
            }, ensure_ascii=False), encoding="utf-8")
            planned = agent_api.plan({"manifest": str(manifest_path), "local_only": True})
            result = agent_api.run({"plan_id": planned["plans"][2]["plan_id"]})
            self.assertFalse((root / "dependent-ran.marker").exists())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["exit_code"], 2)
        tasks = {t["id"]: t for t in result["tasks"]}
        failed = tasks["fail-script"]
        blocked = tasks["dependent"]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["exit_code"], 1)
        self.assertEqual(Path(failed["stdout_path"]).read_text(encoding="utf-8").strip(), "E-204")
        self.assertIn("boom", Path(failed["stderr_path"]).read_text(encoding="utf-8"))
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["cloud_calls"], 0)
        self.assertEqual(blocked["attempts"], 0)
        self.assertEqual(blocked["output_path"], None)

    def test_script_exit_zero_still_succeeds(self):
        planned = agent_api.plan({"manifest": self.manifest, "local_only": True})
        result = agent_api.run({"plan_id": planned["plans"][2]["plan_id"]})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["exit_code"], 0)

    def test_configured_missing_key_is_reported_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(json.dumps({
                "batch_id": "missing-key",
                "tasks": [{
                    "id": "x", "type": "classification", "title": "x",
                    "instruction": "x", "material": {"text": "x"},
                    "delivery": {"required_ids": ["X1"], "labels": ["提取"]},
                    "acceptance": {"kind": "classification", "key_path": "does-not-exist.json"},
                }],
            }, ensure_ascii=False), encoding="utf-8")
            planned = agent_api.plan({"manifest": str(manifest_path), "local_only": True})
            result = agent_api.run({"plan_id": planned["plans"][2]["plan_id"]})
        self.assertEqual(result["status"], "acceptance_config_error")
        self.assertFalse(result["executor_called"])

    def test_corrupt_result_is_preserved_and_not_resent(self):
        planned = agent_api.plan({"manifest": self.manifest, "local_only": True})
        plan_id = planned["plans"][2]["plan_id"]
        from lcr.plan_store import run_paths
        _, _, result_path = run_paths(plan_id)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text('{"broken":', encoding="utf-8")
        result = agent_api.run({"plan_id": plan_id})
        self.assertEqual(result["status"], "result_corrupt")
        self.assertTrue(result_path.exists())

    def test_corrupt_intent_is_preserved_and_not_resent(self):
        planned = agent_api.plan({"manifest": self.manifest, "local_only": True})
        plan_id = planned["plans"][2]["plan_id"]
        from lcr.plan_store import run_paths
        _, intent_path, _ = run_paths(plan_id)
        intent_path.parent.mkdir(parents=True, exist_ok=True)
        intent_path.write_text('{"broken":', encoding="utf-8")
        result = agent_api.run({"plan_id": plan_id})
        self.assertEqual(result["status"], "intent_corrupt")
        self.assertTrue(intent_path.exists())

    def test_capability_show_does_not_run_tests(self):
        # It only reads state; no model probe is involved.
        result = agent_api.capabilities({"action": "show"})
        self.assertIn(result["status"], ("ok", "no_record"))
        if result["status"] == "ok":
            for model in result["summary"]["models"]:
                self.assertNotIn("rows", model)


if __name__ == "__main__":
    unittest.main(verbosity=2)
