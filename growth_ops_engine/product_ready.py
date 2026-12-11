"""Fail-closed product readiness check before featuring any SKU in ads, email, or social.

Five conditions must all hold for `(sku, market)`:
  1. Policy eligible (not tagged with any restricted/banned policy tag; fail-closed if unknown).
  2. Active & published on the storefront.
  3. Sufficient days of stock cover (`available_qty / daily_velocity >= min_cover_days`, default 21).
  4. Valid positive market price in target market currency.
  5. Canonical landing URL resolves (HTTP 200).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ReadinessResult:
    handle: str
    market: str
    ready: bool
    cover_days: float | None = None
    reasons: list[str] = field(default_factory=list)


def check_product_ready(
    product: dict[str, Any] | None,
    market: str,
    *,
    min_cover_days: float = 21.0,
    restricted_tags: set[str] | list[str] = (),
) -> ReadinessResult:
    """Evaluate a product snapshot fail-closed for a target market."""
    mk = market.upper()
    if not product:
        return ReadinessResult(handle="<missing>", market=mk, ready=False, reasons=["product record missing"])

    handle = str(product.get("handle") or "<unknown>")
    reasons: list[str] = []

    if str(product.get("status", "")).upper() != "ACTIVE":
        reasons.append(f"status is {product.get('status')!r}, not ACTIVE")

    tags = {str(t).strip().lower() for t in (product.get("tags") or [])}
    blocked = tags & {str(t).strip().lower() for t in restricted_tags}
    if blocked:
        reasons.append(f"restricted tag(s): {', '.join(sorted(blocked))}")

    if product.get("policy_cleared") is not True:
        reasons.append("policy_cleared is not True (fail-closed)")

    qty = product.get("available_qty")
    vel = product.get("daily_velocity")
    cover: float | None = None
    if qty is None or qty <= 0:
        reasons.append("out of stock (available_qty <= 0)")
    elif vel is None:
        reasons.append("daily_velocity missing (fail-closed)")
    elif vel > 0:
        cover = round(float(qty) / float(vel), 1)
        if cover < min_cover_days:
            reasons.append(f"stock cover {cover}d < minimum {min_cover_days:.0f}d")
    else:
        cover = float("inf")

    prices = product.get("market_prices") or {}
    price = prices.get(mk)
    if price is None or float(price) <= 0:
        reasons.append(f"no valid price for market {mk}")

    if product.get("url_status") != 200:
        reasons.append(f"landing URL status is {product.get('url_status')!r}, expected 200")

    return ReadinessResult(
        handle=handle,
        market=mk,
        ready=len(reasons) == 0,
        cover_days=None if cover == float("inf") else cover,
        reasons=reasons,
    )
