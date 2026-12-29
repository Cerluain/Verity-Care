"""The ONE review-priority rule (build plan A2). Used by medicine tiles and the facility roll-up.

Checks, each returning a level "ok" | "notable" | "high":
  price    invoice unit price ÷ NADAC per pack (same NDC, same month)   > 1.5 notable, > 2.5 high
  volume   packs invoiced ÷ packs residents need                       > 1.2 notable, > 1.5 high
  related  supplier is listed as a related party in the cost report     high

Review priority: Elevated (2+ checks high) · Medium (any notable/high) · Low.
Wording is neutral on purpose: a flag means "worth a look", never "fraud".
"""
from __future__ import annotations

PRICE = {"notable": 1.5, "high": 2.5}
VOLUME = {"notable": 1.2, "high": 1.5}
RANK = {"ok": 0, "notable": 1, "high": 2}


def _level(ratio: float | None, t: dict) -> str:
    if ratio is None:
        return "ok"
    if ratio > t["high"]:
        return "high"
    if ratio > t["notable"]:
        return "notable"
    return "ok"


def price_level(ratio: float | None) -> str:
    return _level(ratio, PRICE)


def volume_level(invoiced: float, needed: float) -> tuple[str, float | None]:
    """(level, ratio). Invoiced with nobody on the drug = high."""
    if needed <= 0:
        return ("high" if invoiced > 0 else "ok"), None
    r = invoiced / needed
    return _level(r, VOLUME), r


def priority(levels: dict[str, str]) -> str:
    highs = sum(1 for v in levels.values() if v == "high")
    if highs >= 2:
        return "Elevated"
    if any(v in ("notable", "high") for v in levels.values()):
        return "Medium"
    return "Low"


def worst(levels: list[str]) -> str:
    return max(levels, key=lambda v: RANK[v], default="ok")


THRESHOLDS_TEXT = {
    "price": "price above 1.5× NADAC is notable, above 2.5× is high",
    "volume": "more than 1.2× what residents need is notable, more than 1.5× is high",
    "related": "a supplier listed as a related party in the facility's cost report is high",
    "priority": "Elevated = 2 or more checks high · Medium = any check notable or high · Low = none",
}
