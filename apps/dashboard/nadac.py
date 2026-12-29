"""Medicines catalog + live NADAC reference prices (real public data, no key).

One source for every medicine tile: what the medicine is (name, strength, pack, NDC)
and what NADAC says a pharmacy pays for it in a given month, with links to the
dataset and to the exact NADAC record.

Rule: for an invoice month YYYY-MM we use the NADAC row with the latest
effective_date on or before the last day of that month.

Cache: data/nadac/cache/<ndc>.json, refreshed after CACHE_HOURS. If CMS is
unreachable the cache is served and the result says so (cached=True).
"""
from __future__ import annotations

import calendar
import json
import threading
import os
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "data" / "nadac" / "cache"
CACHE_HOURS = 24

NADAC_DATASET_ID = "fbb83258-11c7-47f5-8b18-5f8e79f7e704"  # "NADAC 2026" on data.medicaid.gov
DATASET_URL = f"https://data.medicaid.gov/dataset/{NADAC_DATASET_ID}"
API_URL = f"https://data.medicaid.gov/api/1/datastore/query/{NADAC_DATASET_ID}/0"

# id -> catalog entry. units_per_pack is in NADAC pricing units (ML or EA).
# NDCs verified against NADAC on Dec 9, 2026 (see contexts/12-change-log.md).
MEDICINES: dict[str, dict] = {
    "insulin_lispro": {
        "name": "Insulin lispro", "strength": "100 units/mL", "pack": "10 mL vial",
        "pack_unit": "vial", "units_per_pack": 10, "pricing_unit": "ML",
        "ndc": "00002773701", "nadac_description": "INSULIN LISPRO 100 UNIT/ML VL",
        "dose_unit": "units", "kind": "insulin_vial", "units_per_vial": 1000, "discard_days": 28,
    },
    "metformin": {
        "name": "Metformin", "strength": "500 mg tablet", "pack": "30-tablet card",
        "pack_unit": "card", "units_per_pack": 30, "pricing_unit": "EA",
        "ndc": "00378718505", "nadac_description": "METFORMIN HCL 500 MG TABLET",
        "dose_unit": "tablet", "kind": "tablet",
    },
    "atorvastatin": {
        "name": "Atorvastatin", "strength": "40 mg tablet", "pack": "30-tablet card",
        "pack_unit": "card", "units_per_pack": 30, "pricing_unit": "EA",
        "ndc": "00093505810", "nadac_description": "ATORVASTATIN 40 MG TABLET",
        "dose_unit": "tablet", "kind": "tablet",
    },
    "lisinopril": {
        "name": "Lisinopril", "strength": "10 mg tablet", "pack": "30-tablet card",
        "pack_unit": "card", "units_per_pack": 30, "pricing_unit": "EA",
        "ndc": "00591040701", "nadac_description": "LISINOPRIL 10 MG TABLET",
        "dose_unit": "tablet", "kind": "tablet",
    },
    "donepezil": {
        "name": "Donepezil", "strength": "10 mg tablet", "pack": "30-tablet card",
        "pack_unit": "card", "units_per_pack": 30, "pricing_unit": "EA",
        "ndc": "00904647861", "nadac_description": "DONEPEZIL HCL 10 MG TABLET",
        "dose_unit": "tablet", "kind": "tablet",
    },
    "levothyroxine": {
        "name": "Levothyroxine", "strength": "50 mcg tablet", "pack": "30-tablet card",
        "pack_unit": "card", "units_per_pack": 30, "pricing_unit": "EA",
        "ndc": "00378180310", "nadac_description": "LEVOTHYROXINE 50 MCG TABLET",
        "dose_unit": "tablet", "kind": "tablet",
    },
    "eliquis": {
        "name": "Eliquis (apixaban)", "strength": "5 mg tablet", "pack": "60-tablet bottle",
        "pack_unit": "bottle", "units_per_pack": 60, "pricing_unit": "EA",
        "ndc": "00003089421", "nadac_description": "ELIQUIS 5 MG TABLET",
        "dose_unit": "tablet", "kind": "tablet",
    },
    "quetiapine": {
        "name": "Quetiapine", "strength": "25 mg tablet", "pack": "30-tablet card",
        "pack_unit": "card", "units_per_pack": 30, "pricing_unit": "EA",
        "ndc": "00093206301", "nadac_description": "QUETIAPINE FUMARATE 25 MG TAB",
        "dose_unit": "tablet", "kind": "tablet",
    },
}


def ndc_display(ndc: str) -> str:
    """11-digit NADAC NDC -> 5-4-2 display form (00002773701 -> 00002-7737-01)."""
    return f"{ndc[:5]}-{ndc[5:9]}-{ndc[9:]}" if len(ndc) == 11 else ndc


def _query_url(ndc: str, effective_date: str | None = None) -> str:
    params = {
        "conditions[0][property]": "ndc", "conditions[0][value]": ndc, "conditions[0][operator]": "=",
        "sorts[0][property]": "effective_date", "sorts[0][order]": "desc",
    }
    if effective_date:
        params.update({"conditions[1][property]": "effective_date",
                       "conditions[1][value]": effective_date, "conditions[1][operator]": "=",
                       "limit": 1})
    else:
        params["limit"] = 500
    return API_URL + "?" + urlencode(params)


def _rows(ndc: str) -> tuple[list[dict], bool, float]:
    """All NADAC rows for one NDC: (rows, served_from_cache, fetched_at_epoch)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{ndc}.json"
    cached = json.loads(path.read_text()) if path.exists() else None
    if cached and time.time() - cached["fetched_at"] < CACHE_HOURS * 3600:
        return cached["rows"], True, cached["fetched_at"]
    try:
        r = httpx.get(_query_url(ndc), timeout=60)
        r.raise_for_status()
        rows = r.json().get("results", [])
        if rows:
            fetched = time.time()
            # Write-then-rename so two requests refreshing at once can't leave a half-merged file.
            tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps({"fetched_at": fetched, "rows": rows}))
            os.replace(tmp, path)
            return rows, False, fetched
    except httpx.HTTPError:
        pass
    if cached:
        return cached["rows"], True, cached["fetched_at"]
    raise RuntimeError(f"NADAC unavailable and no cache for NDC {ndc}")


def price_for(medicine_id: str, period: str) -> dict:
    """NADAC price for a medicine in invoice month `period` (YYYY-MM)."""
    med = MEDICINES[medicine_id]
    y, m = (int(x) for x in period.split("-"))
    month_end = f"{period}-{calendar.monthrange(y, m)[1]:02d}"
    rows, from_cache, fetched_at = _rows(med["ndc"])
    eligible = [r for r in rows if r["effective_date"] <= month_end]
    if not eligible:
        raise RuntimeError(f"no NADAC row for {med['ndc']} on or before {month_end}")
    eff = max(r["effective_date"] for r in eligible)
    row = max((r for r in eligible if r["effective_date"] == eff), key=lambda r: r.get("as_of_date", ""))
    per_unit = float(row["nadac_per_unit"])
    return {
        "medicine_id": medicine_id,
        "ndc": med["ndc"],
        "ndc_display": ndc_display(med["ndc"]),
        "nadac_description": row["ndc_description"],
        "nadac_per_unit": per_unit,
        "pricing_unit": row["pricing_unit"],
        "units_per_pack": med["units_per_pack"],
        "nadac_per_pack": round(per_unit * med["units_per_pack"], 4),
        "effective_date": eff,
        "as_of_date": row.get("as_of_date"),
        "formula": f"${per_unit:g} per {row['pricing_unit']} × {med['units_per_pack']} = "
                   f"${per_unit * med['units_per_pack']:.2f} per {med['pack_unit']}",
        "dataset_url": DATASET_URL,
        "record_url": _query_url(med["ndc"], eff),
        "source": "CMS NADAC (National Average Drug Acquisition Cost), data.medicaid.gov",
        "cached": from_cache,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(fetched_at)),
    }


def needed_packs(medicine_id: str, orders: list[dict], days: int = 30) -> dict:
    """Packs needed for `days` from resident orders, with the formula spelled out.

    orders: [{"resident_id", "dose", "doses_per_day"}]; dose is in the medicine's dose_unit.
    """
    med = MEDICINES[medicine_id]
    if med["kind"] == "insulin_vial":
        per_res = []
        for o in orders:
            units = o["dose"] * o["doses_per_day"] * days
            per_res.append(max(units / med["units_per_vial"], days / med["discard_days"]))
        total = sum(per_res)
        how = (f"each resident: the larger of (units/day × {days} ÷ {med['units_per_vial']} units per vial) "
               f"or ({days} ÷ {med['discard_days']}, opened vials are discarded after {med['discard_days']} days)")
    else:
        tabs = sum(o["dose"] * o["doses_per_day"] * days for o in orders)
        total = tabs / med["units_per_pack"]
        how = f"{tabs:g} tablets ({days} days of every resident's doses) ÷ {med['units_per_pack']} per {med['pack_unit']}"
    return {"packs": round(total, 1), "pack_unit": med["pack_unit"], "how": how, "residents": len(orders)}
