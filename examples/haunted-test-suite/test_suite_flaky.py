"""Haunted test suite with an order-dependent polluter/victim pair, clean test, and seed-sensitive test."""

from __future__ import annotations

import unittest

import app_cache


class TestHauntedCheckoutSuite(unittest.TestCase):
    def test_01_warm_promo_cache_leak(self) -> None:
        """Polluter: warms global promo cache for 'guest' and never cleans up."""
        app_cache.set_promo_discount("guest", 0.50)
        self.assertEqual(app_cache.compute_checkout_total(100.0, "guest"), 50.0)

    def test_02_tax_rounding_deterministic(self) -> None:
        """Clean deterministic unit test unaffected by cache or hash seed."""
        self.assertEqual(app_cache.compute_tax(100.0, 0.08), 8.0)

    def test_03_guest_checkout_expects_clean_cache(self) -> None:
        """Victim: assumes default guest tier has zero discount (fails after test_01)."""
        self.assertEqual(app_cache.compute_checkout_total(100.0, "guest"), 100.0)

    def test_04_set_iteration_shard_order(self) -> None:
        """Seed-sensitive: depends on unordered set iteration order under PYTHONHASHSEED."""
        first_shard = list({"alpha", "amber", "lotus", "nexus"})[0]
        self.assertEqual(first_shard, "alpha")


if __name__ == "__main__":
    unittest.main()
