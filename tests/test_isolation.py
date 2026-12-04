from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lcr.isolation import isolated_available, run_tests


class IsolationPolicyTests(unittest.TestCase):
    def test_default_and_temp_are_not_isolation(self):
        self.assertFalse(isolated_available(None)[0])
        self.assertFalse(isolated_available({})[0])
        self.assertFalse(isolated_available({"isolation": {"backend": "none"}})[0])
        self.assertFalse(isolated_available({"isolation": {"backend": "tempdir"}})[0])

    def test_no_backend_does_not_execute_generated_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            semantic, code, stdout, stderr = run_tests(None, Path(tmp))
        self.assertIsNone(semantic)
        self.assertEqual(code, "not-run")
        self.assertIn("static-only", stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
