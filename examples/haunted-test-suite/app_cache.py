"""Sample checkout cache helper with shared mutable state for Flake News demos."""

from __future__ import annotations

_GLOBAL_DISCOUNT_CACHE: dict[str, float] = {}


def set_promo_discount(tier: str, rate: float) -> None:
    """Mutate the shared module-level discount cache (polluter trap when uncleaned)."""
    _GLOBAL_DISCOUNT_CACHE[tier] = rate


def compute_checkout_total(subtotal: float, tier: str = "guest") -> float:
    """Compute final total using any cached promo discount for the given tier."""
    discount = _GLOBAL_DISCOUNT_CACHE.get(tier, 0.0)
    return round(subtotal * (1.0 - discount), 2)


def compute_tax(amount: float, rate: float = 0.08) -> float:
    """Pure deterministic tax calculation with zero shared state."""
    return round(amount * rate, 2)


def reset_cache() -> None:
    """Clear shared discount state cleanly between isolated tests."""
    _GLOBAL_DISCOUNT_CACHE.clear()
