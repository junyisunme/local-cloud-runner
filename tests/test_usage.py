from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr.executors import AttemptResult


class UsageShapeTests(unittest.TestCase):
    def test_dsh_usage_is_not_openai_normalised(self):
        result = AttemptResult(
            output="ok",
            engine="dsh-headless",
            route="cloud",
            model="deepseek-flash",
            started_at="t0",
            ended_at="t1",
            wall_seconds=1.0,
            usage={"inputTokens": 682, "outputTokens": 390, "cacheReadTokens": 6400},
        )
        view = result.usage_view()
        self.assertEqual(view["new_input"], 682)
        self.assertEqual(view["output"], 390)
        self.assertEqual(view["cache_read"], 6400)

    def test_openai_total_prompt_is_split(self):
        result = AttemptResult(
            output="ok",
            engine="openai-compatible",
            route="cloud",
            model="m",
            started_at="t0",
            ended_at="t1",
            wall_seconds=1.0,
            usage={"inputTokens": 200, "outputTokens": 50, "cacheReadTokens": 800,
                   "promptTokens": 1000, "totalTokens": 1050},
        )
        view = result.usage_view()
        self.assertEqual((view["new_input"], view["cache_read"], view["output"]), (200, 800, 50))


if __name__ == "__main__":
    unittest.main(verbosity=2)
