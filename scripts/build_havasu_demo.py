"""Build the SYNTHETIC demo data for Havasu Nursing Center (CCN 035100).

Writes (deterministic; re-running gives the same files):
  data/demo/havasu/residents.json          52 demo residents + medication orders
  data/demo/havasu/invoices-2026-09.json   one demo pharmacy invoice per month
  data/demo/havasu/invoices-2026-10.json
  data/demo/havasu/invoices-2026-11.json

What is real vs synthetic:
  real       facility (CMS), resident count (CMS avg 52.3/day), NADAC prices (live),
             the 28.4% related-party pharmacy markup (Havasu's own FY2024 cost report,
             Worksheet A-8-1: $37,884 recorded vs $29,500 pharmacy cost)
  synthetic  every resident, every medication order, every invoice line

Invoice quantities = packs needed from the orders × a factor. Most factors are ~1.0;
insulin lispro and quetiapine are set above need in Oct/Nov so the volume check has
something to find. Unit price = NADAC per pack (that month) × 1.284.

    apps/dashboard/.venv/bin/python scripts/build_havasu_demo.py
"""
from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "apps" / "dashboard"))
import nadac  # noqa: E402

OUT = REPO / "data" / "demo" / "havasu"
FACILITY = {"id": "havasu-nursing-center-az", "ccn": "035100", "name": "Havasu Nursing Center",
            "city": "Lake Havasu City", "state": "AZ"}
RESIDENT_COUNT = 52  # CMS Provider Information: average_number_of_residents_per_day = 52.3
MARKUP = 1.284       # FY2024 cost report A-8-1: 37,884 / 29,500
SUPPLIER = "Related-party pharmacy (named in 2024 cost report: Sterling Pharmacy)"

# Share of residents on each medicine, and the order shape. SYNTHETIC assumptions.
PREVALENCE = {
    "atorvastatin": 0.38, "lisinopril": 0.27, "donepezil": 0.21, "levothyroxine": 0.19,
    "metformin": 0.15, "eliquis": 0.15, "insulin_lispro": 0.13, "quetiapine": 0.12,
}
ORDER = {  # medicine -> (dose, doses_per_day, times)
    "atorvastatin": (1, 1, ["20:00"]), "lisinopril": (1, 1, ["08:00"]), "donepezil": (1, 1, ["08:00"]),
    "levothyroxine": (1, 1, ["06:30"]), "metformin": (1, 2, ["08:00", "17:30"]),
    "eliquis": (1, 2, ["08:00", "20:00"]), "quetiapine": (1, 1, ["20:00"]),
}
INSULIN_TIMES = ["07:45", "12:15", "17:15"]

# Two residents carry the detailed Guardian story (Phase 4).
STORY = {
    "H-104": {"age": 82, "room": "14B", "admitted": "2025-03-14",
              "orders": [("insulin_lispro", 6, 3, INSULIN_TIMES), ("donepezil", 1, 1, ["08:00"]),
                         ("lisinopril", 1, 1, ["08:00"]), ("atorvastatin", 1, 1, ["20:00"])],
              "therapy": ["pt", "ot"]},
    "H-117": {"age": 79, "room": "21A", "admitted": "2026-09-21",
              "orders": [("eliquis", 1, 2, ["08:00", "20:00"]), ("atorvastatin", 1, 1, ["20:00"])],
              "therapy": ["pt", "ot"]},
}

# Invoice quantity factor vs packs needed: (period, medicine) -> factor. Default ~1.0.
FACTOR = {
    ("2026-09", "insulin_lispro"): 1.05,
    ("2026-10", "insulin_lispro"): 1.60, ("2026-10", "quetiapine"): 1.30,
    ("2026-11", "insulin_lispro"): 1.70, ("2026-11", "quetiapine"): 1.35,
}


def build_residents(rng: random.Random) -> list[dict]:
    residents = []
    for i in range(RESIDENT_COUNT):
        did = f"H-{101 + i}"
        if did in STORY:
            s = STORY[did]
            orders = [{"medicine_id": m, "dose": d, "doses_per_day": n, "times": t} for m, d, n, t in s["orders"]]
            residents.append({"id": f"hav-{did.lower()}", "display_id": did, "name": f"Demo Resident {did}",
                              "age": s["age"], "room": s["room"], "admitted": s["admitted"], "story": True,
                              "therapy": s["therapy"], "orders": orders})
            continue
        orders = []
        for med, share in PREVALENCE.items():
            if rng.random() >= share:
                continue
            if med == "insulin_lispro":
                orders.append({"medicine_id": med, "dose": rng.choice([4, 6, 8, 10, 12]), "doses_per_day": 3,
                               "times": INSULIN_TIMES})
            else:
                d, n, t = ORDER[med]
                if med == "quetiapine" and rng.random() < 0.4:
                    n, t = 2, ["08:00", "20:00"]
                orders.append({"medicine_id": med, "dose": d, "doses_per_day": n, "times": t})
        residents.append({"id": f"hav-{did.lower()}", "display_id": did, "name": f"Demo Resident {did}",
                          "age": rng.randint(68, 97), "room": f"{rng.randint(1, 30)}{rng.choice('AB')}",
                          "admitted": f"20{rng.randint(22, 26)}-{rng.randint(1, 9):02d}-{rng.randint(1, 28):02d}",
                          "story": False, "therapy": [], "orders": orders})
    return residents


def build_invoice(period: str, residents: list[dict], rng: random.Random) -> dict:
    lines = []
    for med in nadac.MEDICINES:
        orders = [o for r in residents for o in r["orders"] if o["medicine_id"] == med]
        if not orders:
            continue
        need = nadac.needed_packs(med, orders)["packs"]
        factor = FACTOR.get((period, med), rng.uniform(0.97, 1.06))
        qty = max(1, math.ceil(need * factor))
        price = nadac.price_for(med, period)
        unit_price = round(price["nadac_per_pack"] * MARKUP, 2)
        lines.append({"medicine_id": med, "ndc": price["ndc"], "description": f"{nadac.MEDICINES[med]['name']} "
                      f"{nadac.MEDICINES[med]['strength']}, {nadac.MEDICINES[med]['pack']}",
                      "qty_packs": qty, "unit_price": unit_price, "total": round(qty * unit_price, 2)})
    y, m = period.split("-")
    return {
        "demo": True,
        "label": "Demo invoice: illustrative",
        "facility_id": FACILITY["id"], "facility_name": FACILITY["name"],
        "period": period, "invoice_no": f"DEMO-HV-{y}{m}", "date": f"{period}-28",
        "supplier_label": SUPPLIER,
        "pricing_note": "Unit prices = NADAC per pack for this month × 1.284 (Havasu's own reported "
                        "related-party pharmacy markup, FY2024 cost report).",
        "lines": lines,
        "total": round(sum(li["total"] for li in lines), 2),
    }


def main() -> None:
    rng = random.Random(35100)
    residents = build_residents(rng)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "residents.json").write_text(json.dumps(
        {"_meta": {"synthetic": True, "facility": FACILITY,
                   "note": "All residents and orders are synthetic. Resident count matches CMS average (52.3/day)."},
         "residents": residents}, indent=1) + "\n")
    print(f"{len(residents)} residents")
    for med in nadac.MEDICINES:
        orders = [o for r in residents for o in r["orders"] if o["medicine_id"] == med]
        print(f"  {med:15} on drug {len(orders):2}  needed {nadac.needed_packs(med, orders)['packs']}")
    for period in ("2026-09", "2026-10", "2026-11"):
        inv = build_invoice(period, residents, rng)
        (OUT / f"invoices-{period}.json").write_text(json.dumps(inv, indent=1) + "\n")
        print(period, inv["invoice_no"], f"${inv['total']:,.2f}",
              [(li["medicine_id"], li["qty_packs"], li["unit_price"]) for li in inv["lines"]])


if __name__ == "__main__":
    main()
