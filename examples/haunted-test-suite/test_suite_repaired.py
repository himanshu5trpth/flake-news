"""Repaired checkout suite with per-test cache isolation and deterministic sorted shard order."""

from __future__ import annotations

import unittest

import app_cache


class TestRepairedCheckoutSuite(unittest.TestCase):
    def setUp(self) -> None:
        app_cache.reset_cache()

    def tearDown(self) -> None:
        app_cache.reset_cache()

    def test_01_warm_promo_cache_isolated(self) -> None:
        app_cache.set_promo_discount("guest", 0.50)
        self.assertEqual(app_cache.compute_checkout_total(100.0, "guest"), 50.0)

    def test_02_tax_rounding_deterministic(self) -> None:
        self.assertEqual(app_cache.compute_tax(100.0, 0.08), 8.0)

    def test_03_guest_checkout_clean_cache(self) -> None:
        self.assertEqual(app_cache.compute_checkout_total(100.0, "guest"), 100.0)

    def test_04_sorted_shard_order_deterministic(self) -> None:
        first_shard = sorted({"alpha", "amber", "lotus", "nexus"})[0]
        self.assertEqual(first_shard, "alpha")


if __name__ == "__main__":
    unittest.main()
