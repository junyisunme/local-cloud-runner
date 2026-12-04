import unittest

from calc import apply_discount


class TestApplyDiscount(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(apply_discount(200, 25), 150)

    def test_zero(self):
        self.assertEqual(apply_discount(80, 0), 80)

    def test_full_discount(self):
        self.assertEqual(apply_discount(80, 100), 0)

    def test_invalid_percent(self):
        with self.assertRaises(ValueError):
            apply_discount(100, 120)
        with self.assertRaises(ValueError):
            apply_discount(100, -1)

    def test_invalid_price(self):
        with self.assertRaises(ValueError):
            apply_discount(-1, 10)


if __name__ == "__main__":
    unittest.main()
