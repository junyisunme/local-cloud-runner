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


class DshRemoteUnknownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lcr-dsh-")
        self.root = Path(self.tmp.name)
        self.old_state = os.environ.get("LCR_STATE_DIR")
        os.environ["LCR_STATE_DIR"] = str(self.root / "state")
        self.count = self.root / "launches.txt"
        self.fake = self.root / "fake_dsh.py"
        self.fake.write_text(
            "import os, sys\n"
            "from pathlib import Path\n"
            "sys.stdin.read()\n"
            "p = Path(os.environ['FAKE_DSH_COUNT'])\n"
            "n = int(p.read_text()) if p.exists() else 0\n"
            "p.write_text(str(n + 1))\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        os.environ["FAKE_DSH_COUNT"] = str(self.count)
        overlay = ROOT / "dsh" / "cloud_overlay.yml"
        config = load_config()
        config["cloud"].update({
            "provider": "dsh-headless",
            "exe": sys.executable,
            "dsh_bin": str(self.fake),
            "overlay": str(overlay),
            "workspace": str(self.root / "workspace"),
            "model": "deepseek-flash",
            "timeout_seconds": 10,
        })
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({
            "batch_id": "fake-dsh",
            "tasks": [{
                "id": "x", "type": "classification", "title": "x",
                "instruction": "return the item", "material": {"text": "x"},
                "delivery": {"required_ids": ["X1"], "labels": ["提取"]},
                "acceptance": {"kind": "classification"},
                "local_allowed": False,
            }],
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        os.environ.pop("FAKE_DSH_COUNT", None)
        if self.old_state is None:
            os.environ.pop("LCR_STATE_DIR", None)
        else:
            os.environ["LCR_STATE_DIR"] = self.old_state
        self.tmp.cleanup()

    def test_dsh_exit_zero_without_final_is_remote_unknown_and_not_resent(self):
        planned = agent_api.plan({"manifest": str(self.manifest), "config": str(self.config)})
        plan_id = planned["plans"][2]["plan_id"]
        first = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(first["status"], "needs_review", first)
        self.assertTrue(first["remote_state_unknown"])
        self.assertEqual(self.count.read_text(encoding="utf-8"), "1")
        second = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertTrue(second["cached"], second)
        self.assertEqual(self.count.read_text(encoding="utf-8"), "1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
