"""Investigator medicine tiles (build plan Phase 2).

GET /investigator/medicines/{facility_id}?period=YYYY-MM

One tile per medicine that is invoiced or ordered that month. Every number comes from:
  residents on drug / needed   care.db med_orders (synthetic, entered in the Facility dashboard)
  invoiced / price paid        care.db invoices + invoice_lines (synthetic demo invoices)
  NADAC fair price             nadac.py (real, live, same NDC + same month, with links)
  related party                data/cms-cache/<ccn>.json cost_report (real, FY2024 Worksheet A-8-1)
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException

import care_db
import nadac
import review

router = APIRouter()
CMS_CACHE = care_db.REPO_ROOT / "data" / "cms-cache"
AZ_COST = care_db.REPO_ROOT / "data" / "cost-reports" / "az-2024.json"


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9 ]", "", (s or "").upper()).replace("  ", " ").strip()


def _cms(ccn: str) -> dict | None:
    p = CMS_CACHE / f"{ccn}.json"
    return json.loads(p.read_text()) if p.exists() else None


def _az_drug_median() -> float | None:
    if not AZ_COST.exists():
        return None
    vals = sorted(f["drugs_per_resident_day"] for f in json.loads(AZ_COST.read_text())["facilities"]
                  if f.get("drugs_per_resident_day"))
    return vals[len(vals) // 2] if vals else None


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().rstrip(".")


def _related_party(supplier_label: str, cms: dict | None) -> dict:
    """Is the supplier named in the facility's cost-report related-party list?"""
    cr = (cms or {}).get("cost_report") or {}
    label = _norm(supplier_label)
    for p in cr.get("related_parties", []):
        org = _norm(p.get("related_org", ""))
        if org and org in label:
            pharmacy_line = next((l for l in cr.get("related_party_lines", [])
                                  if "DRUG" in (l.get("cost_centre", "") + l.get("item", ""))), None)
            p = {k: _clean(v) if isinstance(v, str) else v for k, v in p.items()}
            out = {"is_related": True, "related_org": p.get("related_org"), "owner": p.get("owner"),
                   "business_type": p.get("business_type"),
                   "evidence": f"Listed in the facility's FY{cr.get('fy_end', '')[-4:]} cost report "
                               f"(Worksheet A-8-1) as a related party: {p.get('related_org')} "
                               f"({p.get('business_type', '').lower()}), linked owner {p.get('owner')}.",
                   "source_url": (f"/investigator/cost-report/{(cms or {}).get('ccn')}" if (cms or {}).get("ccn") else None)}
            if pharmacy_line:
                rec, cost = pharmacy_line.get("facility_recorded"), pharmacy_line.get("related_org_cost")
                out["reported_drug_costs"] = {"recorded": rec, "related_org_cost": cost,
                                              "markup_pct": round((rec / cost - 1) * 100, 1) if cost else None}
            return out
    return {"is_related": False}


@router.get("/investigator/medicines/{facility_id}")
def medicines(facility_id: str, period: str | None = None):
    db = care_db.get()
    fac = db.execute("SELECT * FROM az_facilities WHERE id=?", (facility_id,)).fetchone()
    if not fac:
        raise HTTPException(404, f"no medicine data for {facility_id}")
    fac = dict(fac)
    periods = [r[0] for r in db.execute(
        "SELECT DISTINCT period FROM az_invoices WHERE facility_id=? ORDER BY period", (facility_id,))]
    if not period:
        period = periods[-1] if periods else None
    cms = _cms(fac["ccn"])

    residents = {r["id"]: dict(r) for r in db.execute(
        "SELECT id, name, room, profile_json FROM az_residents WHERE facility_id=?", (facility_id,))}
    orders: dict[str, list[dict]] = {}
    for o in db.execute("""SELECT o.* FROM az_med_orders o JOIN az_residents r ON r.id=o.resident_id
                           WHERE r.facility_id=? AND o.active=1 ORDER BY o.created_at, o.id""", (facility_id,)):
        orders.setdefault(o["medicine_id"], []).append(dict(o))

    # Every invoice for the month counts: lines are combined per medicine (qty and paid added up,
    # unit price = paid / qty). A manual invoice never hides the demo one.
    invs = [dict(r) for r in db.execute(
        "SELECT * FROM az_invoices WHERE facility_id=? AND period=? ORDER BY date, created_at",
        (facility_id, period))] if period else []
    rel_by_inv = {}
    lines: dict[str, dict] = {}
    for iv in invs:
        rel_by_inv[iv["id"]] = _related_party(iv["supplier_label"], cms)
        iv["total"] = 0.0
        for li in db.execute("SELECT * FROM az_invoice_lines WHERE invoice_id=? ORDER BY length(id), id", (iv["id"],)):
            amt = round(li["qty_packs"] * li["unit_price"], 2)
            iv["total"] = round(iv["total"] + amt, 2)
            m = lines.setdefault(li["medicine_id"], {"qty_packs": 0.0, "paid": 0.0, "sources": []})
            m["qty_packs"] = round(m["qty_packs"] + li["qty_packs"], 3)
            m["paid"] = round(m["paid"] + amt, 2)
            m["sources"].append({"line_id": li["id"], "invoice_id": iv["id"], "invoice_no": iv["invoice_no"],
                                 "supplier": iv["supplier_label"], "date": iv["date"], "demo": bool(iv["demo"]),
                                 "source": iv["source"], "qty": li["qty_packs"], "unit_price": li["unit_price"],
                                 "total": amt, "related": rel_by_inv[iv["id"]]["is_related"]})
    for m in lines.values():
        m["unit_price"] = round(m["paid"] / m["qty_packs"], 4) if m["qty_packs"] else 0.0
    inv = None
    if invs:
        inv = {**invs[0], "count": len(invs), "invoices": invs,
               "invoice_no": ", ".join(i["invoice_no"] for i in invs),
               "supplier_label": "; ".join(dict.fromkeys(i["supplier_label"] for i in invs)),
               "date": invs[-1]["date"], "demo": int(all(i["demo"] for i in invs)),
               "total": round(sum(i["total"] for i in invs), 2)}
    related = next((r for r in rel_by_inv.values() if r["is_related"]), {"is_related": False})

    tiles = []
    for mid in nadac.MEDICINES:
        if mid not in lines and mid not in orders:
            continue
        med = nadac.MEDICINES[mid]
        ords = orders.get(mid, [])
        need = nadac.needed_packs(mid, ords)
        line = lines.get(mid)
        price = nadac.price_for(mid, period) if period else None
        qty = line["qty_packs"] if line else 0.0
        unit = line["unit_price"] if line else None
        paid = line["paid"] if line else 0.0
        fair = round(qty * price["nadac_per_pack"], 2) if price else None
        diff = round(paid - fair, 2) if line and fair is not None else None
        price_ratio = (unit / price["nadac_per_pack"]) if line and price and price.get("nadac_per_pack") else None
        vol_level, vol_ratio = review.volume_level(qty, need["packs"]) if line else ("ok", None)
        line_related = bool(line) and any(s["related"] for s in line["sources"])
        levels = {"price": review.price_level(price_ratio), "volume": vol_level,
                  "related": "high" if line_related else "ok"}

        reasons = []
        if line and price_ratio is None:
            reasons.append({"check": "price", "level": "ok",
                            "text": f"No NADAC price found for {period}; price not compared"})
        elif line:
            pct = round((price_ratio - 1) * 100, 1)
            reasons.append({"check": "price", "level": levels["price"],
                            "text": f"Paid ${unit:,.2f} per {med['pack_unit']} vs NADAC ${price['nadac_per_pack']:,.2f} "
                                    f"({price_ratio:.2f}×, {abs(pct)}% {'above' if pct >= 0 else 'below'})"
                                    + ("; within range" if levels["price"] == "ok" else "")})
            extra = round(qty - need["packs"], 1)
            reasons.append({"check": "volume", "level": vol_level,
                            "text": (f"Invoiced {qty:g} {med['pack_unit']}s vs {need['packs']:g} needed "
                                     f"({vol_ratio:.2f}×, {abs(extra):g} {'more' if extra >= 0 else 'fewer'})")
                            if vol_ratio is not None else f"Invoiced {qty:g} with no resident on this medicine"})
            if line_related:
                reasons.append({"check": "related", "level": "high",
                                "text": f"Supplier is a related party: {related['related_org']} (FY2024 cost report)"})
        else:
            reasons.append({"check": "volume", "level": "ok",
                            "text": f"Ordered for {len(ords)} residents but not on this month's invoice"})

        res_list = []
        for o in ords:
            r = residents.get(o["resident_id"], {})
            prof = json.loads(r.get("profile_json") or "{}")
            res_list.append({"id": o["resident_id"], "display_id": prof.get("display_id"),
                             "name": care_db.STORY_NAMES.get(prof.get("display_id") or ""),
                             "room": r.get("room"), "dose": o["dose"], "doses_per_day": o["doses_per_day"],
                             "dose_text": f"{o['dose']:g} {med['dose_unit']} × {o['doses_per_day']}/day",
                             "guardian_story": bool(prof.get("story"))})

        tiles.append({
            "medicine_id": mid, "name": med["name"], "strength": med["strength"], "pack": med["pack"],
            "pack_unit": med["pack_unit"], "ndc": med["ndc"], "ndc_display": nadac.ndc_display(med["ndc"]),
            "residents": res_list, "residents_count": len(res_list),
            "needed": need,
            "invoiced": ({"qty": qty, "unit_price": round(unit, 2), "total": paid, "sources": line["sources"],
                          "line_id": line["sources"][0]["line_id"],
                          "invoice_no": ", ".join(dict.fromkeys(x["invoice_no"] for x in line["sources"])),
                          "supplier": "; ".join(dict.fromkeys(x["supplier"] for x in line["sources"])),
                          "date": line["sources"][-1]["date"], "demo": all(x["demo"] for x in line["sources"])}
                         if line else None),
            "nadac": price,
            "should_have_cost": fair, "paid": paid, "difference": diff,
            "difference_pct": round((price_ratio - 1) * 100, 1) if price_ratio else None,
            "price_ratio": round(price_ratio, 3) if price_ratio else None,
            "volume_ratio": round(vol_ratio, 2) if vol_ratio else None,
            "checks": levels, "review": review.priority(levels) if line else "Low", "reasons": reasons,
        })

    tiles.sort(key=lambda t: (-{"Elevated": 2, "Medium": 1, "Low": 0}[t["review"]], -(t["difference"] or 0)))
    fac_levels = {k: review.worst([t["checks"][k] for t in tiles]) for k in ("price", "volume", "related")}
    invoiced_tiles = [t for t in tiles if t["invoiced"]]
    total_paid = round(sum(t["paid"] for t in invoiced_tiles), 2)
    total_fair = round(sum(t["should_have_cost"] or 0 for t in invoiced_tiles), 2)
    prof = (cms or {}).get("profile") or {}
    cr = (cms or {}).get("cost_report") or {}
    roll_reasons = []
    for k in ("related", "volume", "price"):
        lv = fac_levels[k]
        if k == "related" and related["is_related"]:
            roll_reasons.append({"check": k, "level": lv, "text": related["evidence"]})
        elif k == "volume":
            hi = [t for t in tiles if t["checks"]["volume"] in ("notable", "high")]
            roll_reasons.append({"check": k, "level": lv, "text": (
                "Invoiced above resident need: " + ", ".join(f"{t['name']} {t['volume_ratio']}×" for t in hi))
                if hi else "Invoiced quantities match resident need"})
        elif k == "price":
            roll_reasons.append({"check": k, "level": lv, "text": (
                f"Paid ${total_paid:,.2f} vs ${total_fair:,.2f} at NADAC "
                f"({(total_paid / total_fair - 1) * 100 if total_fair else 0:.1f}% above)"
                + ("; within the 1.5× range" if lv == "ok" else ""))})

    return {
        "facility": {**fac, "demo_residents": len(residents),
                     "cms": {"avg_residents_per_day": prof.get("average_number_of_residents_per_day"),
                             "beds": prof.get("number_of_certified_beds"), "overall_rating": prof.get("overall_rating"),
                             "chain_name": prof.get("chain_name"), "fetched_at": (cms or {}).get("fetched_at"),
                             "source_url": f"https://www.medicare.gov/care-compare/details/nursing-home/{fac['ccn']}"}},
        "period": period, "periods": periods,
        "invoice": inv,
        "related_party": related,
        "tiles": tiles,
        "roll_up": {
            "review": review.priority(fac_levels), "checks": fac_levels, "reasons": roll_reasons,
            "total_paid": total_paid, "total_at_nadac": total_fair, "difference": round(total_paid - total_fair, 2),
            "medicines_invoiced": len(invoiced_tiles),
            "context": {"drugs_fy2024": cr.get("drugs_net_expense"), "drugs_per_resident_day": cr.get("drugs_per_resident_day"),
                        "az_median_per_resident_day": _az_drug_median(),
                        "source": "CMS HCRIS SNF cost report FY2024, Worksheet A line 49",
                        "source_url": (f"/investigator/cost-report/{(cms or {}).get('ccn')}" if (cms or {}).get("ccn") else None)},
        },
        "thresholds": review.THRESHOLDS_TEXT,
    }
