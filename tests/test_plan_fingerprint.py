from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr import agent_api
from lcr.config import load_config
from lcr.manifest import load_manifest
from lcr.planner import build_plan_bundle


class PlanFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lcr-fingerprint-")
        self.root = Path(self.tmp.name)
        self.old_state = os.environ.get("LCR_STATE_DIR")
        os.environ["LCR_STATE_DIR"] = str(self.root / "state")

    def tearDown(self):
        if self.old_state is None:
            os.environ.pop("LCR_STATE_DIR", None)
        else:
            os.environ["LCR_STATE_DIR"] = self.old_state
        self.tmp.cleanup()

    def _script_fixture(self) -> Path:
        shutil.copytree(ROOT / "fixtures" / "script_demo", self.root / "script_demo")
        (self.root / "batch_c").mkdir()
        shutil.copy2(ROOT / "fixtures" / "batch_c" / "logs.txt", self.root / "batch_c" / "logs.txt")
        return self.root / "script_demo" / "manifest.json"

    def test_script_argument_file_change_stales_plan(self):
        manifest_path = self._script_fixture()
        planned = agent_api.plan({"manifest": str(manifest_path), "local_only": True})
        plan_id = planned["plans"][2]["plan_id"]
        logs = self.root / "batch_c" / "logs.txt"
        logs.write_text(logs.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        result = agent_api.run({"plan_id": plan_id})
        self.assertEqual(result["status"], "material_changed")

    def test_host_binary_paths_do_not_change_plan_id(self):
        import copy
        from lcr.plan_store import persist_bundle
        manifest = load_manifest(ROOT / "fixtures" / "local_only" / "manifest.json")
        config = load_config()
        config["cloud"]["provider"] = "openai"
        config["cloud"]["openai"].update({"base_url": "https://example.invalid/v1", "model": "fake", "api_key": "test"})
        first_bundle = build_plan_bundle(manifest, config)
        persist_bundle(first_bundle, manifest, config, None, local_only=False, extra_wait=30)
        second_config = copy.deepcopy(config)
        second_config["cloud"]["exe"] = "C:/different/host.exe"
        second_config["cloud"]["dsh_bin"] = "C:/different/bin.js"
        second_config["cloud"]["overlay"] = "C:/different/cloud_overlay.yml"
        second_config["cloud"]["workspace"] = "C:/different/_cloud_workspace"
        second_bundle = build_plan_bundle(manifest, second_config)
        persist_bundle(second_bundle, manifest, second_config, None, local_only=False, extra_wait=30)
        self.assertEqual(first_bundle["modes"]["balanced"]["plan_id"], second_bundle["modes"]["balanced"]["plan_id"])

    def test_acceptance_change_stales_plan_and_changes_id(self):
        manifest_path = self._script_fixture()
        planned = agent_api.plan({"manifest": str(manifest_path), "local_only": True})
        old_id = planned["plans"][2]["plan_id"]
        first = agent_api.run({"plan_id": old_id})
        self.assertEqual(first["status"], "ok")

        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        data["tasks"][0]["acceptance"]["stdout_contains"] = ["DOES-NOT-EXIST"]
        manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        stale = agent_api.run({"plan_id": old_id})
        self.assertEqual(stale["status"], "material_changed")

        replanned = agent_api.plan({"manifest": str(manifest_path), "local_only": True})
        new_id = replanned["plans"][2]["plan_id"]
        self.assertNotEqual(old_id, new_id)
        failed = agent_api.run({"plan_id": new_id})
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["exit_code"], 2)

    def test_structure_only_switch_changes_plan_id(self):
        manifest = load_manifest(ROOT / "fixtures" / "batch_c" / "foreground.json")
        config = load_config()
        config["cloud"]["provider"] = "openai"
        config["cloud"]["openai"].update({"base_url": "https://example.invalid/v1", "model": "fake", "api_key": "test"})
        before_bundle = build_plan_bundle(manifest, config)
        from lcr.plan_store import persist_bundle
        persist_bundle(before_bundle, manifest, config, None, local_only=False, extra_wait=30)
        before = before_bundle["modes"]["balanced"]["plan_id"]
        manifest.by_id["dev-task"].acceptance["structure_only"] = True
        after_bundle = build_plan_bundle(manifest, config)
        persist_bundle(after_bundle, manifest, config, None, local_only=False, extra_wait=30)
        after = after_bundle["modes"]["balanced"]["plan_id"]
        self.assertNotEqual(before, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
