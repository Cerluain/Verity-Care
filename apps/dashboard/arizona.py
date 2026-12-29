"""Arizona overview + ownership (build plan Phase 5). All REAL public data, no scores.

  GET /investigator/az                 every Arizona nursing home: CMS profile facts + FY2024 cost report
  GET /investigator/ownership/{ccn}    CMS owners + cost-report related parties + related-party costs

Data: one state-level cache, data/cms-cache/az-state.json, built from three CMS Provider Data
Catalog datasets (Provider Information, Ownership, Penalties) filtered to state = AZ, joined by CCN
to data/cost-reports/az-2024.json (CMS HCRIS SNF cost reports, FY2024, Worksheet A-8-1).

The cache is served immediately; if it is older than 24 h it refreshes in the background. A refresh
writes to a temp file and renames it only when every dataset came back complete, so a failed pull
never replaces a good cache. CMS publishes these datasets monthly: the UI shows CMS's processing
date as the data date, separately from when we fetched it.
"""
from __future__ import annotations

import calendar
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException

import care_db

router = APIRouter()
REPO = care_db.REPO_ROOT
CACHE = REPO / "data" / "cms-cache" / "az-state.json"
AZ_COST = REPO / "data" / "cost-reports" / "az-2024.json"
FACILITIES_JSON = REPO / "data" / "facilities.json"
BASE = "https://data.cms.gov/provider-data/api/1/datastore/query/{id}/0"
DATASETS = {"providers": ("4pq5-n9py", "Provider Information"),
            "owners": ("y2hd-n93e", "Ownership"),
            "penalties": ("g6vv-u9sr", "Penalties")}
HCRIS_URL = "https://downloads.cms.gov/FILES/HCRIS/SNF10FY2024.zip"
MAX_AGE_S = 24 * 3600

_state = {"refreshing": False, "live_at": None, "error": None}


def facility_links(ccn: str) -> dict:
    """Source links for one facility that open readable in a browser (no downloads):
    Care Compare, and each CMS dataset queried for just this CCN (JSON)."""
    def q(did):
        return BASE.format(id=did) + "?" + urlencode({
            "conditions[0][property]": "cms_certification_number_ccn", "conditions[0][value]": ccn,
            "conditions[0][operator]": "="})
    return {"care_compare": f"https://www.medicare.gov/care-compare/details/nursing-home/{ccn}",
            "provider_records": q(DATASETS["providers"][0]),
            "owner_records": q(DATASETS["owners"][0]),
            "penalty_records": q(DATASETS["penalties"][0]),
            "cost_report_extract": f"/investigator/cost-report/{ccn}",
            "hcris_raw_zip": HCRIS_URL}


# --------------------------------------------------------------------------- fetch + cache
def _query_url(did: str, offset: int = 0, limit: int = 1500) -> str:
    return BASE.format(id=did) + "?" + urlencode({
        "conditions[0][property]": "state", "conditions[0][value]": "AZ", "conditions[0][operator]": "=",
        "limit": limit, "offset": offset})


def _fetch_all(did: str) -> list[dict]:
    rows, offset, total = [], 0, None
    while True:
        r = httpx.get(_query_url(did, offset), timeout=120)
        r.raise_for_status()
        j = r.json()
        total = j.get("count", total)
        page = j.get("results", [])
        rows += page
        offset += len(page)
        if not page or (total is not None and offset >= total):
            break
    if total is not None and len(rows) != total:
        raise RuntimeError(f"{did}: got {len(rows)} of {total} rows")
    return rows


def refresh() -> dict:
    """Pull all three datasets for AZ; replace the cache only if every pull is complete."""
    out = {"fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "sources": {}}
    for key, (did, title) in DATASETS.items():
        out[key] = _fetch_all(did)
        out["sources"][key] = {"dataset": f"CMS Provider Data Catalog: {title}",
                               "dataset_url": f"https://data.cms.gov/provider-data/dataset/{did}",
                               "query_url": _query_url(did), "rows": len(out[key])}
    if not out["providers"]:
        raise RuntimeError("no providers returned")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    tmp.replace(CACHE)
    _state.update(live_at=out["fetched_at"], error=None)
    return out


def _refresh_bg() -> None:
    if _state["refreshing"]:
        return
    _state["refreshing"] = True

    def run():
        try:
            refresh()
        except Exception as e:  # keep the good cache
            _state["error"] = str(e)[:200]
        finally:
            _state["refreshing"] = False
    threading.Thread(target=run, daemon=True).start()


def _load(force: bool = False) -> dict:
    data = json.loads(CACHE.read_text()) if CACHE.exists() else None
    if data is None:
        try:
            return refresh()  # first run: must fetch
        except Exception as e:
            raise HTTPException(503, f"CMS not reachable and no cache yet: {e}")
    age = time.time() - calendar.timegm(time.strptime(data["fetched_at"], "%Y-%m-%dT%H:%M:%SZ"))
    if force or age > MAX_AGE_S:
        _refresh_bg()
    return data


# --------------------------------------------------------------------------- helpers
def _num(v, f=float):
    try:
        return f(float(v))
    except (TypeError, ValueError):
        return None


def norm_org(s: str) -> str:
    s = re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper())
    s = re.sub(r"\b(INC|LLC|L L C|CO|CORP|CORPORATION|COMPANY|LTD|LP|THE)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().rstrip(".")


def _cost_reports() -> dict[str, dict]:
    if not AZ_COST.exists():
        return {}
    return {f["ccn"]: f for f in json.loads(AZ_COST.read_text())["facilities"]}


def _known_ids() -> dict[str, str]:
    """CCN -> facility id for facilities we already know (facilities.json)."""
    try:
        return {f["ccn"]: f["id"] for f in json.loads(FACILITIES_JSON.read_text()) if f.get("ccn")}
    except Exception:
        return {}


def _direct_owner(owners: list[dict]) -> str | None:
    for o in owners:
        if o.get("owner_type") == "Organization" and "DIRECT" in (o.get("role_played_by_owner_or_manager_in_facility") or ""):
            return o.get("owner_name")
    return None


# --------------------------------------------------------------------------- endpoints
# In-process memo for /investigator/az. Rebuilding the 140-row payload parses a
# 2.1 MB cache + the cost report + hits Postgres for the demo-facility lookup, so on
# shared-cpu-1x the uncached call is 1-3 s. We key the memo on the mtimes of every
# input file plus the refresh-state fields that affect the response ("mode" flips
# when a background refresh lands). The DB lookup is tiny and pinned to the same
# memo, so a warm Neon doesn't get poked on every badge request.
_az_memo: dict = {"key": None, "payload": None}


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except FileNotFoundError:
        return 0.0


@router.get("/investigator/az")
def arizona(refresh_now: bool = False):
    data = _load(force=refresh_now)
    key = (_mtime(CACHE), _mtime(AZ_COST), _mtime(FACILITIES_JSON),
           _state["live_at"], _state["refreshing"], _state["error"])
    if not refresh_now and _az_memo["key"] == key and _az_memo["payload"] is not None:
        return _az_memo["payload"]
    cost = _cost_reports()
    known = _known_ids()
    demo = {r["ccn"]: r["id"] for r in care_db.get().execute("SELECT id, ccn FROM az_facilities")}
    owners_by: dict[str, list] = {}
    for o in data["owners"]:
        owners_by.setdefault(o["cms_certification_number_ccn"], []).append(o)
    fines_by: dict[str, list] = {}
    for p in data["penalties"]:
        fines_by.setdefault(p["cms_certification_number_ccn"], []).append(p)
    chains: dict[str, int] = {}
    for p in data["providers"]:
        if p.get("chain_name"):
            chains[p["chain_name"]] = chains.get(p["chain_name"], 0) + 1
    drug_vals = sorted(c["drugs_per_resident_day"] for c in cost.values() if c.get("drugs_per_resident_day"))
    median = drug_vals[len(drug_vals) // 2] if drug_vals else None

    rows = []
    for p in data["providers"]:
        ccn = p["cms_certification_number_ccn"]
        c = cost.get(ccn) or {}
        rpt = c.get("related_party_total") or {}
        rec, rc = rpt.get("facility_recorded"), rpt.get("related_org_cost")
        pens = fines_by.get(ccn, [])
        rows.append({
            "ccn": ccn, "id": known.get(ccn) or demo.get(ccn) or f"az-{ccn}",
            "name": p["provider_name"].title(), "city": (p.get("citytown") or "").title(),
            "county": p.get("countyparish"), "beds": _num(p.get("number_of_certified_beds"), int),
            "avg_residents": _num(p.get("average_number_of_residents_per_day")),
            "ownership_type": p.get("ownership_type"),
            "overall_rating": _num(p.get("overall_rating"), int),
            "health_rating": _num(p.get("health_inspection_rating"), int),
            "deficiencies": _num(p.get("rating_cycle_1_total_number_of_health_deficiencies"), int),
            "last_survey": p.get("rating_cycle_1_standard_survey_health_date") or None,
            "fines": len([x for x in pens if x.get("penalty_type") == "Fine"]) or _num(p.get("number_of_fines"), int) or 0,
            "fines_total": round(sum(_num(x.get("fine_amount")) or 0 for x in pens), 2)
                           or _num(p.get("total_amount_of_fines_in_dollars")) or 0,
            "abuse_icon": p.get("abuse_icon") == "Y", "special_focus": p.get("special_focus_status") or None,
            "owner": (_direct_owner(owners_by.get(ccn, [])) or "").title() or None,
            "chain": (p.get("chain_name") or "").title() or None,
            "chain_az": chains.get(p.get("chain_name")) if p.get("chain_name") else None,
            "owners_listed": len(owners_by.get(ccn, [])),
            "cost_report": bool(c),
            "drugs_per_resident_day": c.get("drugs_per_resident_day"),
            "related_party_recorded": rec, "related_party_cost": rc,
            "related_party_above_cost": round(rec - rc, 2) if rec is not None and rc is not None else None,
            "related_orgs": len(c.get("related_parties") or []),
            "has_demo_data": ccn in demo,
            "processing_date": p.get("processing_date"),
        })
    rows.sort(key=lambda r: r["name"])
    payload = {
        "mode": "live" if _state["live_at"] == data["fetched_at"] else "cached",
        "fetched_at": data["fetched_at"], "refreshing": _state["refreshing"], "refresh_error": _state["error"],
        "processing_date": max((r["processing_date"] or "" for r in rows), default=None),
        "count": len(rows), "with_cost_report": sum(r["cost_report"] for r in rows),
        "az_median_drugs_per_resident_day": median,
        "sources": {**data["sources"], "cost_report": {"dataset": "CMS HCRIS SNF cost reports, FY2024 (Worksheet A-8-1, Worksheet A line 49)",
                                                       "dataset_url": HCRIS_URL}},
        "note": "Facts only. No score: a fine, a low rating or a related-party cost is public information, not a finding.",
        "rows": rows,
    }
    _az_memo["key"], _az_memo["payload"] = key, payload
    return payload


@router.get("/investigator/az/summary")
def arizona_summary():
    """Tiny payload for the home-page badge: mode + count + processing date only.

    Avoids the full 140-row join and the Postgres lookup, and happily serves the memoized
    full response if that has already been built in this process."""
    if _az_memo["payload"] is not None:
        p = _az_memo["payload"]
        return {"mode": p["mode"], "count": p["count"],
                "processing_date": p["processing_date"], "fetched_at": p["fetched_at"]}
    data = _load()
    processing = max((p.get("processing_date") or "" for p in data["providers"]), default=None)
    return {"mode": "live" if _state["live_at"] == data["fetched_at"] else "cached",
            "count": len(data["providers"]), "processing_date": processing,
            "fetched_at": data["fetched_at"]}


@router.get("/investigator/ownership/{ccn}")
def ownership(ccn: str):
    data = _load()
    prov = next((p for p in data["providers"] if p["cms_certification_number_ccn"] == ccn), None)
    if not prov:
        raise HTTPException(404, f"{ccn} is not an Arizona facility in the CMS data")
    owners = [{"name": o.get("owner_name"), "type": o.get("owner_type"),
               "role": (o.get("role_played_by_owner_or_manager_in_facility") or "").capitalize(),
               "percentage": o.get("ownership_percentage"), "since": o.get("association_date")}
              for o in data["owners"] if o["cms_certification_number_ccn"] == ccn]
    cms_names = {norm_org(o["name"]) for o in owners if o["name"]}
    c = _cost_reports().get(ccn) or {}
    parties = []
    for p in c.get("related_parties") or []:
        org, own = _clean(p.get("related_org")), _clean(p.get("owner"))
        parties.append({"related_org": org, "business_type": (p.get("business_type") or "").capitalize(),
                        "linked_owner": own, "pct_owner_in_related_org": p.get("pct_owner_in_related_org"),
                        "org_in_cms_ownership": norm_org(org) in cms_names,
                        "owner_in_cms_ownership": norm_org(own) in cms_names})
    lines = []
    for l in c.get("related_party_lines") or []:
        rec, cost = l.get("facility_recorded"), l.get("related_org_cost")
        lines.append({"item": (l.get("item") or "").capitalize(), "cost_centre": (l.get("cost_centre") or "").capitalize(),
                      "line": l.get("line"), "adjustment": l.get("adjustment"),
                      "recorded": rec, "related_org_cost": cost,
                      "above_cost": round(rec - cost, 2) if rec is not None and cost is not None else None,
                      "markup_pct": round((rec / cost - 1) * 100, 1) if rec and cost else None})
    # Name a related org next to a cost line only when it is unambiguous: one pharmacy org and the drugs line.
    pharm = [p for p in parties if "PHARM" in (p["business_type"] + p["related_org"]).upper()]
    for l in lines:
        if "DRUG" in (l["item"] + l["cost_centre"]).upper() and len(pharm) == 1:
            l["related_org"] = pharm[0]["related_org"]
    lines.sort(key=lambda l: -(l["above_cost"] or 0))
    tot = c.get("related_party_total") or {}
    return {
        "ccn": ccn, "name": prov["provider_name"].title(), "chain": (prov.get("chain_name") or "").title() or None,
        "chain_facilities": _num(prov.get("number_of_facilities_in_chain"), int),
        "owners": owners,
        "cost_report": {"fy": f"{c.get('fy_begin')} – {c.get('fy_end')}" if c else None,
                        "related_parties": parties, "lines": lines,
                        "total_recorded": tot.get("facility_recorded"), "total_related_org_cost": tot.get("related_org_cost"),
                        "net_above_cost": round(tot["facility_recorded"] - tot["related_org_cost"], 2)
                                          if tot.get("facility_recorded") is not None and tot.get("related_org_cost") is not None else None,
                        "note": "The facility's own disclosure on Worksheet A-8-1: costs paid to organizations that share "
                                "ownership or control, next to those organizations' own cost. Medicare allows only the related "
                                "organization's cost, so the difference is adjusted out on the form. The net figure mixes lines "
                                "above and below cost.",
                        "source_url": f"/investigator/cost-report/{ccn}", "raw_zip_url": HCRIS_URL,
                        "report_number": c.get("rpt_rec_num"), "form": "form CMS-2540-10, the skilled nursing facility cost report",
                        "worksheet": "A-8-1"} if c else None,
        "links": facility_links(ccn),
        "fetched_at": data["fetched_at"], "processing_date": prov.get("processing_date"),
        "sources": {"owners": data["sources"]["owners"], "cost_report": {"dataset_url": HCRIS_URL}},
    }


@router.get("/investigator/cost-report/{ccn}")
def cost_report(ccn: str):
    """This facility's rows from our FY2024 HCRIS extract (data/cost-reports/az-2024.json), readable in a browser.
    The raw HCRIS file is a large ZIP download; this is the same figures for one facility."""
    c = _cost_reports().get(ccn)
    if not c:
        raise HTTPException(404, f"no FY2024 cost report for {ccn} in our Arizona extract")
    meta = json.loads(AZ_COST.read_text()).get("_meta", {})
    return {"ccn": ccn, "source": meta.get("dataset"), "raw_file": HCRIS_URL, "note": meta.get("note"),
            "how_to_read": {"facility_recorded": "what the home recorded paying the related organization",
                            "related_org_cost": "what the related organization itself spent",
                            "adjustment": "the difference, which Medicare does not allow (removed on Worksheet A-8-1)"},
            "report": c}
