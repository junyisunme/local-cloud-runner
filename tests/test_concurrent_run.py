from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr import agent_api
from lcr.config import load_config


class FakeOpenAIHandler(http.server.BaseHTTPRequestHandler):
    state = {}
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):  # noqa: A003
        return None

    def do_GET(self):
        if self.path.endswith("/models"):
            type(self).state["get_auth"] = self.headers.get("Authorization", "")
            payload = json.dumps({"data": [{"id": "fake-local"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).state["count"] += 1
        type(self).state["last_body"] = body.decode("utf-8", "replace")
        if type(self).state.get("drop"):
            self.connection.close()
            return
        if type(self).state.get("mode") == "http_504":
            body = b"upstream gateway timeout after receiving the full request"
            self.send_response(504)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if type(self).state.get("mode") == "no_choices":
            body = json.dumps({
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
                          "prompt_tokens_details": {"cached_tokens": 2}},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if type(self).state.get("mode") == "invalid_json":
            body = b"not valid json"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if type(self).state.get("mode") == "truncate":
            body = b'{"choices":[{"message":{"content":"partial'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body) + 100))
            self.end_headers()
            self.wfile.write(body)
            self.connection.close()
            return
        time.sleep(float(type(self).state.get("delay", 0)))
        payload = json.dumps({
            "choices": [{"message": {"content": '[{"id":"X1","label":"提取"}]'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
                      "prompt_tokens_details": {"cached_tokens": 2}},
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class ConcurrentRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lcr-concurrent-")
        self.root = Path(self.tmp.name)
        self.old_state = os.environ.get("LCR_STATE_DIR")
        os.environ["LCR_STATE_DIR"] = str(self.root / "state")
        FakeOpenAIHandler.state = {"count": 0, "delay": 0.0, "drop": False}
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeOpenAIHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_address[1]
        self.config = self.root / "config.json"
        config = load_config()
        config["local"]["provider"] = "ollama"
        config["local"]["endpoint"] = "http://127.0.0.1:1/api/chat"
        config["cloud"]["provider"] = "openai"
        config["cloud"]["model"] = "deepseek-flash"
        config["cloud"]["openai"].update({
            "base_url": f"http://127.0.0.1:{port}/v1", "model": "fake-cloud",
            "api_key": "test-key", "api_key_env": "LCR_TEST_CLOUD_KEY",
        })
        config["scheduler"]["max_attempts"] = 2
        config["scheduler"]["max_escalations"] = 1
        config["isolation"] = {"backend": "none"}
        self.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({
            "batch_id": "fake-cloud",
            "tasks": [{
                "id": "x", "type": "classification", "title": "x",
                "instruction": "return the item", "material": {"text": "x"},
                "delivery": {"required_ids": ["X1"], "labels": ["提取"]},
                "acceptance": {"kind": "classification"},
                "local_allowed": False,
            }],
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self.old_state is None:
            os.environ.pop("LCR_STATE_DIR", None)
        else:
            os.environ["LCR_STATE_DIR"] = self.old_state
        self.tmp.cleanup()

    def _plan(self):
        planned = agent_api.plan({"manifest": str(self.manifest), "config": str(self.config)})
        self.assertEqual(planned["status"], "ok", planned)
        for plan in planned["plans"]:
            if plan["mode"] == "balanced":
                return plan["plan_id"]
        raise AssertionError("no balanced plan")

    def test_http_504_is_remote_unknown_and_not_resent(self):
        plan_id = self._plan()
        FakeOpenAIHandler.state["mode"] = "http_504"
        first = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(first["status"], "needs_review", first)
        self.assertTrue(first["remote_state_unknown"])
        task = first["tasks"][0]
        self.assertEqual(task["http_status"], 504)
        self.assertIn("504", task["error"])
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)
        second = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertTrue(second["cached"], second)
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)

    def test_truncated_response_is_remote_unknown_and_not_resent(self):
        plan_id = self._plan()
        FakeOpenAIHandler.state["mode"] = "truncate"
        first = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(first["status"], "needs_review", first)
        self.assertTrue(first["remote_state_unknown"])
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)
        second = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertTrue(second["cached"], second)
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)

    def test_invalid_json_response_is_remote_unknown_and_not_resent(self):
        plan_id = self._plan()
        FakeOpenAIHandler.state["mode"] = "invalid_json"
        first = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(first["status"], "needs_review", first)
        self.assertTrue(first["remote_state_unknown"])
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)
        second = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertTrue(second["cached"], second)
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)

    def test_no_choices_response_keeps_known_usage_but_needs_review(self):
        plan_id = self._plan()
        FakeOpenAIHandler.state["mode"] = "no_choices"
        first = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(first["status"], "needs_review", first)
        self.assertTrue(first["remote_state_unknown"])
        self.assertEqual(first["cloud_usage"]["new_input"], 8)
        self.assertEqual(first["cloud_usage"]["cache_read"], 2)
        self.assertEqual(first["cloud_usage"]["output"], 5)
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)

    def test_openai_usage_is_normalised(self):
        plan_id = self._plan()
        result = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["cloud_usage"]["new_input"], 8)
        self.assertEqual(result["cloud_usage"]["cache_read"], 2)
        self.assertEqual(result["cloud_usage"]["output"], 5)
        self.assertEqual(result["tasks"][0]["cloud_usage"]["new_input"], 8)

    def test_health_check_uses_api_key_env_without_leaking(self):
        from lcr.config import load_config
        from lcr.services import local_endpoint_health
        port = self.server.server_address[1]
        config = load_config()
        config["local"]["provider"] = "openai"
        config["local"]["openai"].update({
            "base_url": f"http://127.0.0.1:{port}/v1",
            "model": "fake-local",
            "api_key": "",
            "api_key_env": "LCR_TEST_LOCAL_KEY",
        })
        os.environ["LCR_TEST_LOCAL_KEY"] = "local-secret"
        ok, detail = local_endpoint_health(config)
        self.assertTrue(ok, detail)
        self.assertNotIn("local-secret", detail)
        self.assertEqual(FakeOpenAIHandler.state.get("get_auth"), "Bearer local-secret")

    def test_two_independent_processes_submit_cloud_once(self):
        plan_id = self._plan()
        FakeOpenAIHandler.state["delay"] = 1.0
        code = (
            "import json, sys; from lcr import agent_api; "
            "r=agent_api.run({'plan_id': sys.argv[1], 'config': sys.argv[2]}); "
            "print(json.dumps(r, ensure_ascii=False))"
        )
        env = {**os.environ, "PYTHONUTF8": "1", "LCR_STATE_DIR": str(self.root / "state")}
        procs = [
            subprocess.Popen([sys.executable, "-X", "utf8", "-c", code, plan_id, str(self.config)],
                             cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            for _ in range(2)
        ]
        outputs = []
        for proc in procs:
            out, err = proc.communicate(timeout=60)
            outputs.append((out, err, proc.returncode))
        self.assertEqual(FakeOpenAIHandler.state["count"], 1, outputs)
        statuses = []
        for out, err, code in outputs:
            if out.strip():
                statuses.append(json.loads(out.strip().splitlines()[-1]).get("status"))
        self.assertTrue(any(s in ("needs_review", "ok") for s in statuses), outputs)
        self.assertTrue(any(s in ("remote_state_unknown", "runner_busy", "needs_review", "ok") for s in statuses), outputs)

    def test_dropped_response_is_remote_unknown_and_not_resent(self):
        plan_id = self._plan()
        FakeOpenAIHandler.state["drop"] = True
        first = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertEqual(first["status"], "needs_review", first)
        self.assertTrue(first["remote_state_unknown"])
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)
        second = agent_api.run({"plan_id": plan_id, "config": str(self.config)})
        self.assertTrue(second["cached"], second)
        self.assertEqual(FakeOpenAIHandler.state["count"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
