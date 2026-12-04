import unittest

from stats import summarize_counts


class TestSummarizeCounts(unittest.TestCase):
    def test_counts(self):
        rows = [{"label": "a"}, {"label": "b"}, {"label": "a"}]
        self.assertEqual(summarize_counts(rows), {"a": 2, "b": 1})

    def test_skips_empty_labels(self):
        rows = [{"label": "a"}, {"label": ""}, {"label": None}, {}]
        self.assertEqual(summarize_counts(rows), {"a": 1})

    def test_empty(self):
        self.assertEqual(summarize_counts([]), {})


if __name__ == "__main__":
    unittest.main()
